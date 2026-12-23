"""Estimate (never spend) what the paid AI test costs. Run: python -m evals.estimate_cost"""
import json

import core
from evals import setups
from evals.ai_eval import TRIAL
from evals.search_eval import NEW, ORIGINAL

REQUESTS = ORIGINAL + NEW

TOK = lambda obj: len(json.dumps(obj)) / 3.0  # noqa: E731  ~3 characters per token for JSON: errs on the high side
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}  # $/1M in, out; cached 2026-11-03: re-check
RUNS, OUT_PER_CALL, FINAL_OUT, RUN_RESULT = 3, 400, 120, 250
ctx, ta, tb = TOK(setups.CONTEXT), TOK(setups.tools_a()), TOK(setups.tools_b())


def conversation(setup: str, request: dict, found: list) -> tuple[float, float]:
    """(input tokens, output tokens) of one conversation, counting every call's whole prompt again."""
    base = (ta if setup == "A" else tb) + ctx + len(request["request"]) / 4
    answerable = request["expected_action"] is not None
    if setup == "B":
        calls = [0.0] + ([base + OUT_PER_CALL + RUN_RESULT] if answerable else [])
        return base + sum(calls), OUT_PER_CALL * len(calls) + FINAL_OUT
    fa = TOK({"actions": found})  # the real find_actions answer for this request
    calls = [base, base + OUT_PER_CALL + fa]
    if answerable:
        calls.append(base + 2 * OUT_PER_CALL + fa + RUN_RESULT)
    return sum(calls), OUT_PER_CALL * len(calls) + FINAL_OUT


def total(requests: list, runs: int, found: dict) -> dict:
    tot = {}
    for s in "AB":
        i = o = 0
        for r in requests:
            ci, co = conversation(s, r, found[r["id"]])
            i, o = i + ci * runs, o + co * runs
        tot[s] = (i, o)
    return tot


if __name__ == "__main__":
    setups.search_registry()
    found = {r["id"]: [{"id": h["id"], "app": h["app"], "kind": h["kind"], "description": h["description"], "input_schema": h["input_schema"]}
                       for h in core.search(r["request"])] for r in REQUESTS}
    print(f"tool definitions: A (5 tools) ~{ta:,.0f} tokens | B ({len(setups.tools_b())} tools) ~{tb:,.0f} tokens | context ~{ctx:,.0f}")
    for label, reqs, runs in (("TRIAL: 3 requests x 1 run x 2 setups", [r for r in REQUESTS if r["id"] in TRIAL], 1),
                              (f"FULL: {len(REQUESTS)} requests x {RUNS} runs x 2 setups", REQUESTS, RUNS)):
        tot = total(reqs, runs, found)
        n = len(reqs) * runs * 2
        print(f"\n{label} = {n} conversations: A ~{tot['A'][0] / 1e6:.2f}M in / {tot['A'][1] / 1e6:.3f}M out, B ~{tot['B'][0] / 1e6:.2f}M in / {tot['B'][1] / 1e6:.3f}M out")
        for m, (pi, po) in PRICES.items():
            c = {k: (tot[k][0] * pi + tot[k][1] * po) / 1e6 * 1.25 for k in "AB"}
            print(f"  {m:<18} A ${c['A']:.3f} + B ${c['B']:.3f} = ${c['A'] + c['B']:.3f}   (incl. +25% margin)")
