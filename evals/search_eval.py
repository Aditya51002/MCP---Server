"""Free search test: does core.search put the right action first? No AI model, no network.

Run:  python -m evals.search_eval        (prints a table, saves evals/results/search_<date>.json)
"""
import json
import random
import sys
from datetime import date
from pathlib import Path

import core
from connectors import calendar, github
from evals.fake_actions import fake_actions

HERE = Path(__file__).parent
REQUESTS = json.loads((HERE / "requests.json").read_text())


def score(actions: list) -> dict:
    """Run every request through core.search with exactly these actions registered."""
    saved, core.ACTIONS = core.ACTIONS, {a.id: a for a in actions}
    try:
        rows = [{"id": r["id"], "request": r["request"], "expected": r["expected_action"],
                 "returned": [h["id"] for h in core.search(r["request"])]} for r in REQUESTS]
    finally:
        core.ACTIONS = saved
    ans = [r for r in rows if r["expected"]]
    none = [r for r in rows if not r["expected"]]
    return {
        "answerable": {
            "requests": len(ans),
            "right_action_first": sum(r["returned"][:1] == [r["expected"]] for r in ans),
            "right_action_in_top5": sum(r["expected"] in r["returned"] for r in ans),
            "search_returned_nothing": sum(not r["returned"] for r in ans),
        },
        "no_answer": {
            "requests": len(none),
            "search_returned_nothing": sum(not r["returned"] for r in none),
            "search_returned_something": sum(bool(r["returned"]) for r in none),
        },
        "per_request": rows,
    }


def evaluate() -> dict:
    real = github.ACTIONS + calendar.ACTIONS
    mixed = real + fake_actions()
    random.Random(0).shuffle(mixed)  # fixed seed: ties are not always won by the real actions
    return {"real_only_4_actions": score(real), f"real_plus_{len(mixed) - len(real)}_fake": score(mixed)}


def show(res: dict) -> None:
    for name, s in res.items():
        a, n = s["answerable"], s["no_answer"]
        print(f"\n{name}")
        print(f"  25 answerable : right action first {a['right_action_first']}/{a['requests']}, "
              f"in top 5 {a['right_action_in_top5']}/{a['requests']}, search returned nothing {a['search_returned_nothing']}/{a['requests']}")
        print(f"   5 no-answer  : search returned nothing {n['search_returned_nothing']}/{n['requests']} "
              f"(returned something: {n['search_returned_something']})")


if __name__ == "__main__":
    res = evaluate()
    show(res)
    out = HERE / "results" / f"search_{date.today()}.json"
    if out.exists() and "--overwrite" not in sys.argv:
        sys.exit(f"\n{out.name} already exists: first scores are kept. Use another name or --overwrite.")
    out.write_text(json.dumps({"date": str(date.today()), "model": "none (word matching in core.search, no AI model)",
                               "results": res}, indent=1) + "\n")
    print(f"\nsaved {out}")
