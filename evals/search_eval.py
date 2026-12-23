"""Free search test: does core.search put the right action first? No AI model, no network.

Ties in score are broken by list order, so one order is luck. Every number here is therefore averaged over
many list orders (all 24 orders of the 4 real actions; 20 fixed-seed shuffles of the 86 mixed ones).

  python -m evals.search_eval --set original              # print only (used while developing the search)
  python -m evals.search_eval --set both --out FILE.json  # score and save; refuses to overwrite a file
"""
import argparse
import itertools
import json
import random
import statistics
import sys
from datetime import date
from pathlib import Path

import core
from connectors import calendar, github
from evals.fake_actions import fake_actions

HERE = Path(__file__).parent
ORIGINAL = json.loads((HERE / "requests.json").read_text())
NEW = json.loads((HERE / "requests_new.json").read_text()) if (HERE / "requests_new.json").exists() else []
REQUESTS = ORIGINAL  # the 30 requests other scripts have always meant by this name


def _returned(actions: list, requests: list) -> list[list[str]]:
    saved, core.ACTIONS = core.ACTIONS, {a.id: a for a in actions}
    try:
        return [[h["id"] for h in core.search(r["request"])] for r in requests]
    finally:
        core.ACTIONS = saved


def score(orders: list[list], requests: list) -> dict:
    runs = [_returned(o, requests) for o in orders]  # runs[order][request] -> returned ids
    ans = [i for i, r in enumerate(requests) if r["expected_action"]]
    none = [i for i, r in enumerate(requests) if not r["expected_action"]]

    def spread(count) -> dict:
        v = [count(run) for run in runs]
        return {"mean": round(statistics.mean(v), 1), "min": min(v), "max": max(v)}

    exp = lambda i: requests[i]["expected_action"]  # noqa: E731
    return {
        "orders": len(orders),
        "answerable": {
            "requests": len(ans),
            "right_action_first": spread(lambda run: sum(run[i][:1] == [exp(i)] for i in ans)),
            "right_action_in_top5": spread(lambda run: sum(exp(i) in run[i] for i in ans)),
            "search_returned_nothing": spread(lambda run: sum(not run[i] for i in ans)),
        },
        "no_answer": {
            "requests": len(none),
            "search_returned_nothing": spread(lambda run: sum(not run[i] for i in none)),
        },
        "per_request": [{
            "id": r["id"], "request": r["request"], "expected": r["expected_action"],
            "first_rate": round(statistics.mean(run[i][:1] == [r["expected_action"]] for run in runs), 2) if r["expected_action"] else None,
            "top5_rate": round(statistics.mean(r["expected_action"] in run[i] for run in runs), 2) if r["expected_action"] else None,
            "returned_nothing_rate": round(statistics.mean(not run[i] for run in runs), 2),
            "returned_in_first_order": runs[0][i],
        } for i, r in enumerate(requests)],
    }


def evaluate(requests: list) -> dict:
    real = github.ACTIONS + calendar.ACTIONS
    fakes = fake_actions()
    real_orders = [list(p) for p in itertools.permutations(real)]
    mixed_orders = []
    for seed in range(20):
        m = real + fakes
        random.Random(seed).shuffle(m)
        mixed_orders.append(m)
    return {"real_only_4_actions": score(real_orders, requests), f"real_plus_{len(fakes)}_fake": score(mixed_orders, requests)}


def show(title: str, res: dict) -> None:
    print(f"\n### {title}")
    for name, s in res.items():
        a, n = s["answerable"], s["no_answer"]
        f = lambda d: f"{d['mean']} (range {d['min']}-{d['max']})"  # noqa: E731
        print(f"{name}  [{s['orders']} list orders]")
        print(f"  {a['requests']} answerable: right action first {f(a['right_action_first'])}, in top 5 {f(a['right_action_in_top5'])}, "
              f"search returned nothing {f(a['search_returned_nothing'])}")
        print(f"   {n['requests']} no-answer : search returned nothing {f(n['search_returned_nothing'])}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--set", choices=["original", "new", "both"], default="original")
    p.add_argument("--out")
    a = p.parse_args()
    sets = {"original": ORIGINAL, "new": NEW}
    todo = ["original", "new"] if a.set == "both" else [a.set]
    out = {"date": str(date.today()), "model": "none (word matching in core.search, no AI model)", "sets": {}}
    for s in todo:
        out["sets"][s] = evaluate(sets[s])
        show(f"{s} requests ({len(sets[s])})", out["sets"][s])
    if a.out:
        path = Path(a.out)
        if path.exists():
            sys.exit(f"\n{path} exists: scores are never overwritten.")
        path.write_text(json.dumps(out, indent=1) + "\n")
        print(f"\nsaved {path}")
