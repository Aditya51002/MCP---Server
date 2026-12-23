"""Estimate (never spend) what the paid AI test costs. Run: python -m evals.estimate_cost"""
import json

import core
from evals import setups
from evals.search_eval import REQUESTS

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


if __name__ == "__main__":
    setups.search_registry()
    found = {r["id"]: [{"id": h["id"], "app": h["app"], "kind": h["kind"], "description": h["description"], "input_schema": h["input_schema"]}
                       for h in core.search(r["request"])] for r in REQUESTS}
    print(f"tool definitions: A (5 tools) ~{ta:,.0f} tokens | B ({len(setups.tools_b())} tools) ~{tb:,.0f} tokens | context ~{ctx:,.0f}")
    tot = {}
    for s in "AB":
        i = o = n = 0
        for r in REQUESTS:
            ci, co = conversation(s, r, found[r["id"]])
            i, o, n = i + ci, o + co, n + 1
        tot[s] = (i * RUNS, o * RUNS)
        print(f"setup {s}: {n * RUNS} conversations, ~{i * RUNS / 1e6:.2f}M input tokens, ~{o * RUNS / 1e6:.3f}M output tokens")
    print("\nestimated cost (no caching, +25% margin for extra tool calls and retries):")
    for m, (pi, po) in PRICES.items():
        c = {s: (tot[s][0] * pi + tot[s][1] * po) / 1e6 * 1.25 for s in "AB"}
        print(f"  {m:<18} A ${c['A']:.2f} + B ${c['B']:.2f} = ${c['A'] + c['B']:.2f}")
