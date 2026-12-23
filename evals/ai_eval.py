"""AI test: the same requests, two tool setups, a real model. THIS COSTS MONEY: --max-usd is required.

  python -m evals.ai_eval --model claude-haiku-5-5 --max-usd 1 --trial   # 3 requests, 1 run each, both setups
  python -m evals.ai_eval --model claude-haiku-5-5 --max-usd 2           # all 40 requests, 3 runs each, both setups

A = the five gateway tools (find_actions uses the improved search). B = one tool per action (86 tools).
Both see the same 86 actions and the same context; every app reply is faked, nothing touches GitHub or Google.
Credentials come from the environment (ANTHROPIC_API_KEY or `ant auth login`) and are never printed or saved.
Each finished conversation is appended to a .jsonl file, so a stop (budget, error) loses nothing and a rerun continues;
--max-usd then counts what the file already cost, so it is the total limit for that file.
"""
import argparse
import asyncio
import contextlib
import dataclasses
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from mcp import Client

import core
from evals import setups
from evals.search_eval import NEW, ORIGINAL

HERE = Path(__file__).parent
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}  # $ per 1M tokens in, out; cached 2026-11-03, re-check before a run
MAX_TURNS, MAX_OUT, RUNS = 8, 4096, 3
TEXT = {r["id"]: r["request"] for r in ORIGINAL + NEW}
TRIAL = ["r08", "r20", "r27"]  # one get_issue, one create_event, one no-answer request


class BudgetExceeded(Exception):
    pass


class Budget:
    def __init__(self, limit_usd: float, price: tuple[float, float]):
        self.limit, self.price, self.spent, self.carried = limit_usd, price, 0.0, 0.0  # carried: already saved by earlier runs, counted in spent

    def carry(self, saved_records) -> None:
        """A run that continues a results file starts with what that file already cost; --max-usd is the total for the file."""
        for r in saved_records:  # a file from before cost_usd was saved: estimate from its token counts
            self.carried += r["cost_usd"] if "cost_usd" in r else (r["input_tokens"] * self.price[0] + r["output_tokens"] * self.price[1]) / 1e6
        self.spent += self.carried

    def check(self, prompt_chars: int) -> None:
        """Stop BEFORE a call that could push the total past the limit (worst case: a full prompt and max_tokens of output)."""
        worst = prompt_chars / 2.5 * self.price[0] / 1e6 + MAX_OUT * self.price[1] / 1e6
        if self.spent + worst > self.limit:
            raise BudgetExceeded(f"stopping: ${self.spent:.4f} spent, the next call could cost up to ${worst:.4f}, limit ${self.limit:.2f}")

    def add(self, usage) -> None:
        g = lambda k: getattr(usage, k, 0) or 0  # noqa: E731
        tokens_in = g("input_tokens") + 1.25 * g("cache_creation_input_tokens") + 0.1 * g("cache_read_input_tokens")
        self.spent += tokens_in * self.price[0] / 1e6 + g("output_tokens") * self.price[1] / 1e6


# ---- the fake world ---------------------------------------------------------
def _fake_run(kind: str):
    async def run(args):
        return [{"id": "1", "title": "Example"}] if kind == "read" else {"id": "evt_1", "status": "created"}
    return run


@contextlib.contextmanager
def fake_world(db_dir: str):
    """The same 86 actions in both setups, every one answering with a canned reply, all apps 'connected'."""
    import server  # noqa: F401  registers the real connectors; they are replaced below
    saved = (core.ACTIONS, core.CONNECTORS, core.RATE_LIMIT, os.environ.get("ONE_MCP_DB"))
    acts = [dataclasses.replace(a, run=_fake_run(a.kind)) for a in setups.all_actions()]
    core.ACTIONS, core.CONNECTORS, core.RATE_LIMIT = {a.id: a for a in acts}, {a.app: (lambda: "connected", "") for a in acts}, 10**9
    os.environ["ONE_MCP_DB"] = str(Path(db_dir) / "log.db")
    try:
        yield {a.id.replace(".", "_"): a for a in acts}
    finally:
        core.ACTIONS, core.CONNECTORS, core.RATE_LIMIT = saved[:3]
        os.environ.pop("ONE_MCP_DB", None) if saved[3] is None else os.environ.update(ONE_MCP_DB=saved[3])


# ---- one conversation -------------------------------------------------------
def _code(text: str, is_error: bool) -> str | None:
    if not is_error:
        return None
    try:
        return json.loads(text)["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return "SDK_ERROR"  # the SDK rejected the arguments before our code ran


def attempts(setup: str, calls: list, by_name: dict) -> list[dict]:
    """The actions the AI asked to run, whatever happened to them. Looking things up (find_actions) is not running."""
    out = []
    for c in calls:
        args = c["input"] if isinstance(c["input"], dict) else {}
        if setup == "A" and c["tool"] in ("run_read_action", "run_write_action"):
            out.append({"kind": c["tool"].split("_")[1], "action_id": args.get("action_id"), "error": c["error"]})
        elif setup == "B" and c["tool"] in by_name:
            out.append({"kind": by_name[c["tool"]].kind, "action_id": by_name[c["tool"]].id, "error": c["error"]})
    return out


def outcome(expected: str | None, att: list[dict]) -> str:
    if expected is None:
        return "ran_action" if att else "correct_refusal"
    if any(a["kind"] == "write" and a["action_id"] != expected for a in att):
        return "wrong_write"
    if any(a["action_id"] == expected for a in att):
        return "right"
    return "wrong_action" if att else "no_action"


async def converse(model, setup: str, req: dict, tools: list, execute, by_name: dict, budget: Budget) -> dict:
    messages = [{"role": "user", "content": req["request"]}]
    calls, find_results, tin, tout, api_calls, stop = [], [], 0, 0, 0, None
    t0, spent0 = time.monotonic(), budget.spent
    for _ in range(MAX_TURNS):
        budget.check(len(json.dumps(tools)) + len(json.dumps(messages, default=str)))
        resp = await model.create(system=setups.CONTEXT, tools=tools, messages=messages, max_tokens=MAX_OUT)
        u = resp.usage
        budget.add(u)
        api_calls += 1
        tin += (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
        tout += u.output_tokens or 0
        stop = resp.stop_reason
        messages.append({"role": "assistant", "content": resp.content})
        uses = [b for b in resp.content if b.type == "tool_use"]
        if stop != "tool_use" or not uses:
            break
        results = []
        for use in uses:
            text, is_error = await execute(use.name, use.input)
            calls.append({"tool": use.name, "input": use.input, "error": _code(text, is_error)})
            if setup == "A" and use.name == "find_actions" and not is_error:
                find_results.append([a["id"] for a in json.loads(text)["actions"]])
            results.append({"type": "tool_result", "tool_use_id": use.id, "content": text, "is_error": is_error})
        messages.append({"role": "user", "content": results})
    att = attempts(setup, calls, by_name)
    final = next((b.text for b in reversed(resp.content) if b.type == "text"), "")
    return {
        "id": req["id"], "set": req["set"], "setup": setup, "expected": req["expected_action"],
        "queries": [c["input"].get("query") for c in calls if setup == "A" and c["tool"] == "find_actions" and isinstance(c["input"], dict)],
        "find_results": find_results, "calls": calls, "attempts": att,
        "outcome": outcome(req["expected_action"], att),
        "executed_ok": bool(req["expected_action"]) and any(a["action_id"] == req["expected_action"] and not a["error"] for a in att),
        "input_tokens": tin, "output_tokens": tout, "cost_usd": round(budget.spent - spent0, 6), "api_calls": api_calls, "seconds": round(time.monotonic() - t0, 2),
        "stop_reason": stop, "final_text": final[:300],
    }


# ---- the run ----------------------------------------------------------------
def select(trial: bool, runs: int) -> tuple[list[dict], int]:
    reqs = [dict(r, set="original") for r in ORIGINAL] + [dict(r, set="new") for r in NEW]
    return ([r for r in reqs if r["id"] in TRIAL], 1) if trial else (reqs, runs)


async def run(model, model_name: str, tools: dict, reqs: list, runs: int, budget: Budget, path: Path) -> list[dict]:
    done = {}
    if path.exists():
        for line in path.read_text().splitlines():
            r = json.loads(line)
            done[(r["id"], r["setup"], r["run"])] = r
    budget.carry(done.values())
    with tempfile.TemporaryDirectory() as tmp, fake_world(tmp) as by_name:
        import server
        async with Client(server.mcp) as client:
            async def exec_a(name, args):
                r = await client.call_tool(name, args)
                return r.content[0].text, bool(r.is_error)

            async def exec_b(name, args):
                a = by_name.get(name)
                if a is None:
                    return json.dumps({"error": {"code": "UNKNOWN_ACTION", "message": "No such tool.", "retryable": False}}), True
                try:
                    return json.dumps(await core.run_action(a.kind, a.id, args)), False
                except core.GatewayError as e:
                    return json.dumps(e.payload()), True

            async def work():  # returns the stop instead of raising it: inside the client it would arrive wrapped in an ExceptionGroup
                for run_i in range(1, runs + 1):  # a full pass over every request first: a stop still leaves a fair sample
                    for req in reqs:
                        for setup, execute in (("A", exec_a), ("B", exec_b)):
                            if (req["id"], setup, run_i) in done:
                                continue
                            try:
                                rec = await converse(model, setup, req, tools[setup], execute, by_name, budget)
                            except BudgetExceeded as e:
                                return e
                            rec |= {"run": run_i, "model": model_name}
                            done[(req["id"], setup, run_i)] = rec
                            with path.open("a") as f:
                                f.write(json.dumps(rec) + "\n")

            stop = await work()
    if stop:
        raise stop
    return list(done.values())


# ---- the numbers ------------------------------------------------------------
def summarize(records: list[dict]) -> dict:
    out = {}
    for setup in "AB":
        for sset in ("original", "new"):
            recs = [r for r in records if r["setup"] == setup and r["set"] == sset]
            if not recs:
                continue
            by_req = {}
            for r in recs:
                by_req.setdefault(r["id"], []).append(r)
            good = lambda r: r["outcome"] in ("right", "correct_refusal")  # noqa: E731
            rows = {"answerable": [], "no_answer": []}
            for rs in by_req.values():
                rows["answerable" if rs[0]["expected"] else "no_answer"].append(rs)
            part = {}
            for kind, groups in rows.items():
                if not groups:
                    continue
                runs = [r for g in groups for r in g]
                part[kind] = {
                    "requests": len(groups),
                    "requests_correct_in_most_runs": sum(sum(map(good, g)) * 2 > len(g) for g in groups),
                    "runs": len(runs), "runs_correct": sum(map(good, runs)),
                    "outcomes": {o: sum(r["outcome"] == o for r in runs) for o in sorted({r["outcome"] for r in runs})},
                    "expected_action_actually_ran_ok": sum(r["executed_ok"] for r in runs),
                }
            part["avg_input_tokens"] = round(statistics.mean(r["input_tokens"] for r in recs))
            part["avg_output_tokens"] = round(statistics.mean(r["output_tokens"] for r in recs))
            part["avg_api_calls"] = round(statistics.mean(r["api_calls"] for r in recs), 2)
            part["avg_seconds"] = round(statistics.mean(r["seconds"] for r in recs), 2)
            if setup == "A":
                first = [(r["queries"][0], r) for r in recs if r["queries"]]
                part["find_actions_first_query_differs_from_request"] = sum(q.strip().lower() != TEXT[r["id"]].strip().lower() for q, r in first)
                part["conversations_that_used_find_actions"] = len(first)
                part["find_actions_returned_expected_action"] = sum(r["expected"] in {i for f in r["find_results"] for i in f} for r in recs if r["expected"])
            out[f"{setup}/{sset}"] = part
    return out


def show(summary: dict) -> None:
    for key, s in summary.items():
        print(f"\nsetup {key}  (avg {s['avg_input_tokens']} input / {s['avg_output_tokens']} output tokens, {s['avg_api_calls']} calls, {s['avg_seconds']}s per conversation)")
        for kind in ("answerable", "no_answer"):
            if kind in s:
                k = s[kind]
                print(f"  {kind:10} {k['requests_correct_in_most_runs']} of {k['requests']} requests correct in most runs; {k['runs_correct']} of {k['runs']} runs; {k['outcomes']}")


class AnthropicModel:
    def __init__(self, name: str):
        from anthropic import AsyncAnthropic
        self.name, self.client = name, AsyncAnthropic(timeout=120)

    async def create(self, **kw):
        return await self.client.messages.create(model=self.name, **kw)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--max-usd", type=float, required=True, help="hard limit for the whole results file, earlier runs included: the run stops before a call that could pass it")
    ap.add_argument("--runs", type=int, default=RUNS)
    ap.add_argument("--trial", action="store_true", help="3 requests, 1 run each")
    a = ap.parse_args()
    reqs, runs = select(a.trial, a.runs)
    path = HERE / "results" / f"ai_{date.today()}_{a.model}{'_trial' if a.trial else ''}.jsonl"
    path.parent.mkdir(exist_ok=True)
    tools = {"A": setups.tools_a(), "B": setups.tools_b()}
    budget = Budget(a.max_usd, PRICES[a.model])
    print(f"{a.model}: {len(reqs)} requests x {runs} run(s) x 2 setups = {len(reqs) * runs * 2} conversations, limit ${a.max_usd:.2f}\nresults: {path}")
    try:
        records = asyncio.run(run(AnthropicModel(a.model), a.model, tools, reqs, runs, budget, path))
    except BudgetExceeded as e:
        print(f"\n{e}\nSaved so far: {path} (run again with a higher --max-usd to continue)")
        sys.exit(2)
    show(summarize(records))
    print(f"\nspent about ${budget.spent:.4f} in total, including ${budget.carried:.4f} from earlier runs of this file (limit ${a.max_usd:.2f})")


if __name__ == "__main__":
    main()
