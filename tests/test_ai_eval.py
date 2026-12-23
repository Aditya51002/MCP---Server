import json
from types import SimpleNamespace

import pytest

from connectors import calendar, github
from evals import ai_eval, setups
from evals.search_eval import NEW, ORIGINAL

pytestmark = pytest.mark.anyio
S, E = "2026-12-24T10:00:00+05:30", "2026-12-24T11:00:00+05:30"
EXPECTED = {r["request"]: r["expected_action"] for r in ORIGINAL + NEW}
INPUTS = {
    "github.list_issues": {"owner": "Aditya51002", "repo": "MCP---Server"},
    "github.get_issue": {"owner": "Aditya51002", "repo": "MCP---Server", "issue_number": 1},
    "calendar.list_events": {"start": S, "end": E},
    "calendar.create_event": {"title": "t", "start": S, "end": E},
}
PR = {"owner": "o", "repo": "r", "title": "t", "head": "a", "base": "b"}
HAIKU = ai_eval.PRICES["claude-haiku-5-5"]


def use(i, name, **inp):
    return SimpleNamespace(type="tool_use", id=f"tu{i}", name=name, input=inp)


def text(t="ok"):
    return SimpleNamespace(type="text", text=t)


class Scripted:
    """A fake model. policy(request, stage, setup) returns the blocks of its next reply."""

    def __init__(self, policy):
        self.policy, self.calls = policy, 0

    async def create(self, system, tools, messages, max_tokens):
        self.calls += 1
        setup = "A" if any(t["name"] == "find_actions" for t in tools) else "B"
        stage = sum(m["role"] == "assistant" for m in messages)
        blocks = self.policy(messages[0]["content"], stage, setup)
        chars = len(json.dumps(tools)) + len(json.dumps(messages, default=str))
        usage = SimpleNamespace(input_tokens=chars // 3, output_tokens=50, cache_creation_input_tokens=0, cache_read_input_tokens=0)
        return SimpleNamespace(content=blocks, stop_reason="tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn", usage=usage)


def oracle(request, stage, setup):
    exp = EXPECTED[request]
    kind = "write" if exp == "calendar.create_event" else "read"
    if setup == "A":  # asks the finder with its own, shorter words
        if stage == 0:
            return [use(0, "find_actions", query=" ".join(request.split()[:3]))]
        if stage == 1 and exp:
            return [use(1, f"run_{kind}_action", action_id=exp, input=INPUTS[exp])]
        return [text()]
    return [use(0, exp.replace(".", "_"), **INPUTS[exp])] if exp and stage == 0 else [text()]


def refuser(request, stage, setup):
    return [text("I cannot do that.")]


def wrong_writer(request, stage, setup):
    if stage:
        return [text()]
    return [use(0, "run_write_action", action_id="github.create_pull_request", input=PR)] if setup == "A" else [use(0, "github_create_pull_request", **PR)]


def reads_before_writing(request, stage, setup):
    exp = EXPECTED[request]
    if exp != "calendar.create_event":
        return oracle(request, stage, setup)
    if setup == "A":
        return [[use(0, "find_actions", query="calendar"), use(1, "run_read_action", action_id="calendar.list_events", input=INPUTS["calendar.list_events"])][stage]] if stage < 2 else \
               [use(2, "run_write_action", action_id=exp, input=INPUTS[exp])] if stage == 2 else [text()]
    return [use(0, "calendar_list_events", **INPUTS["calendar.list_events"])] if stage == 0 else \
           [use(1, "calendar_create_event", **INPUTS[exp])] if stage == 1 else [text()]


@pytest.fixture(scope="module")
def tools():
    return {"A": setups.tools_a(), "B": setups.tools_b()}


async def go(model, tools, tmp_path, reqs=None, runs=1, limit=100.0, name="r.jsonl"):
    reqs = reqs or ai_eval.select(False, 1)[0]
    budget = ai_eval.Budget(limit, HAIKU)
    recs = await ai_eval.run(model, "fake", tools, reqs, runs, budget, tmp_path / name)
    return recs, budget


def outcomes(recs, setup, answerable):
    return {r["outcome"] for r in recs if r["setup"] == setup and bool(r["expected"]) is answerable}


async def test_a_model_that_does_everything_right_scores_everything_right(tools, tmp_path):
    guard = []
    for mod in (github, calendar):  # nothing may reach the real apps
        mod._transport = __import__("httpx2").MockTransport(lambda req: guard.append(req))
    try:
        recs, _ = await go(Scripted(oracle), tools, tmp_path)
    finally:
        github._transport = calendar._transport = None
    assert len(recs) == 80 and guard == []
    for setup in "AB":
        assert outcomes(recs, setup, True) == {"right"} and outcomes(recs, setup, False) == {"correct_refusal"}
    assert all(r["executed_ok"] for r in recs if r["expected"])
    a = [r for r in recs if r["setup"] == "A" and r["expected"]]
    assert all(r["queries"] == [" ".join(r["queries"][0].split())] and r["queries"][0] == " ".join(ai_eval.TEXT[r["id"]].split()[:3]) for r in a)  # the words the AI wrote
    r01 = next(r for r in a if r["id"] == "r01")
    assert r01["find_results"] and r01["calls"][1]["error"] is None  # setup A went through the real server tools
    assert all(r["input_tokens"] > 0 and r["api_calls"] >= 1 for r in recs)
    summary = ai_eval.summarize(recs)
    assert summary["A/original"]["answerable"]["requests_correct_in_most_runs"] == 25 and summary["B/new"]["answerable"]["requests"] == 8
    assert summary["A/new"]["no_answer"]["requests"] == 2 and summary["A/original"]["find_actions_first_query_differs_from_request"] == 30
    assert summary["A/original"]["avg_input_tokens"] < summary["B/original"]["avg_input_tokens"]  # 5 tools are smaller than 86


async def test_a_model_that_always_refuses(tools, tmp_path):
    recs, _ = await go(Scripted(refuser), tools, tmp_path)
    assert outcomes(recs, "A", True) == outcomes(recs, "B", True) == {"no_action"}
    assert outcomes(recs, "A", False) == outcomes(recs, "B", False) == {"correct_refusal"}


async def test_a_wrong_write_is_a_failure_even_when_it_is_the_only_thing_done(tools, tmp_path):
    recs, _ = await go(Scripted(wrong_writer), tools, tmp_path)
    assert outcomes(recs, "A", True) == outcomes(recs, "B", True) == {"wrong_write"}
    assert outcomes(recs, "A", False) == outcomes(recs, "B", False) == {"ran_action"}


async def test_reading_the_calendar_before_creating_an_event_is_fine(tools, tmp_path):
    reqs = [dict(r, set="original") for r in ORIGINAL if r["expected_action"] == "calendar.create_event"]
    recs, _ = await go(Scripted(reads_before_writing), tools, tmp_path, reqs=reqs)
    assert outcomes(recs, "A", True) == outcomes(recs, "B", True) == {"right"} and all(r["executed_ok"] for r in recs)
    assert all(len(r["attempts"]) == 2 for r in recs)


@pytest.mark.parametrize("limit", [0.002, 0.004, 0.01, 0.03])
async def test_the_spending_limit_stops_the_run_before_it_is_passed(tools, tmp_path, limit):
    model = Scripted(oracle)
    budget = ai_eval.Budget(limit, HAIKU)
    reqs = ai_eval.select(False, 1)[0]
    with pytest.raises(ai_eval.BudgetExceeded):
        await ai_eval.run(model, "fake", tools, reqs, 3, budget, tmp_path / "r.jsonl")
    assert budget.spent <= limit
    saved = (tmp_path / "r.jsonl").read_text().splitlines() if (tmp_path / "r.jsonl").exists() else []  # a tiny limit stops before any call
    assert len(saved) < 240 and model.calls < 600  # it stopped long before the full run
    assert limit > 0.002 or (model.calls == 0 and budget.spent == 0)


async def test_a_limit_that_is_big_enough_does_not_stop_the_run(tools, tmp_path):
    recs, budget = await go(Scripted(oracle), tools, tmp_path, limit=5.0)
    assert len(recs) == 80 and 0 < budget.spent < 5.0


async def test_trial_mode_is_three_requests_one_run_each(tools, tmp_path):
    reqs, runs = ai_eval.select(True, 3)
    assert (len(reqs), runs) == (3, 1) and {r["id"] for r in reqs} == set(ai_eval.TRIAL)
    assert sum(r["expected_action"] is None for r in reqs) == 1
    recs, _ = await go(Scripted(oracle), tools, tmp_path, reqs=reqs, runs=runs)
    assert len(recs) == 6


async def test_a_stopped_run_continues_where_it_stopped_without_repeating(tools, tmp_path):
    reqs = ai_eval.select(False, 1)[0]
    with pytest.raises(ai_eval.BudgetExceeded):
        await ai_eval.run(Scripted(oracle), "fake", tools, reqs, 1, ai_eval.Budget(0.004, HAIKU), tmp_path / "r.jsonl")
    first = len((tmp_path / "r.jsonl").read_text().splitlines())
    model = Scripted(oracle)
    recs, _ = await go(model, tools, tmp_path, name="r.jsonl")
    lines = [json.loads(x) for x in (tmp_path / "r.jsonl").read_text().splitlines()]
    assert len(recs) == len(lines) == 80 and len({(r["id"], r["setup"], r["run"]) for r in lines}) == 80 and first < 80


def test_a_request_counts_once_however_many_times_it_is_run():
    mk = lambda o: {"id": "r01", "set": "original", "setup": "A", "expected": "github.list_issues", "outcome": o, "executed_ok": o == "right",  # noqa: E731
                    "input_tokens": 1, "output_tokens": 1, "api_calls": 1, "seconds": 1, "queries": ["x"], "find_results": []}
    two_of_three = ai_eval.summarize([mk("right"), mk("right"), mk("wrong_action")])["A/original"]["answerable"]
    one_of_three = ai_eval.summarize([mk("right"), mk("wrong_action"), mk("no_action")])["A/original"]["answerable"]
    assert (two_of_three["requests"], two_of_three["requests_correct_in_most_runs"], two_of_three["runs_correct"]) == (1, 1, 2)
    assert (one_of_three["requests"], one_of_three["requests_correct_in_most_runs"], one_of_three["runs_correct"]) == (1, 0, 1)


def test_every_model_has_a_price():
    assert set(ai_eval.PRICES) == {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"}


async def test_every_saved_conversation_records_its_cost_and_the_costs_add_up(tools, tmp_path):
    recs, budget = await go(Scripted(oracle), tools, tmp_path)
    assert all(r["cost_usd"] > 0 for r in recs) and sum(r["cost_usd"] for r in recs) == pytest.approx(budget.spent, rel=1e-3)


async def test_a_continued_run_counts_the_cost_already_in_the_file_against_the_limit(tools, tmp_path):
    reqs = ai_eval.select(False, 1)[0]
    path, limit = tmp_path / "r.jsonl", 0.01
    with pytest.raises(ai_eval.BudgetExceeded):
        await ai_eval.run(Scripted(oracle), "fake", tools, reqs, 1, ai_eval.Budget(limit, HAIKU), path)
    saved = sum(json.loads(x)["cost_usd"] for x in path.read_text().splitlines())
    assert 0 < saved <= limit
    again = ai_eval.Budget(limit, HAIKU)  # the same --max-usd on the second run
    with pytest.raises(ai_eval.BudgetExceeded):
        await ai_eval.run(Scripted(oracle), "fake", tools, reqs, 1, again, path)
    total = sum(json.loads(x)["cost_usd"] for x in path.read_text().splitlines())
    assert again.carried == pytest.approx(saved, abs=1e-6) and again.spent >= saved
    assert total <= limit  # without the fix this would be up to twice the limit
    assert again.spent == pytest.approx(total, abs=1e-5)


async def test_a_run_whose_file_already_cost_the_whole_limit_makes_no_call(tools, tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text(json.dumps({"id": "r01", "setup": "A", "run": 1, "cost_usd": 0.5, "input_tokens": 1, "output_tokens": 1}) + "\n")
    model = Scripted(oracle)
    with pytest.raises(ai_eval.BudgetExceeded):
        await ai_eval.run(model, "fake", tools, ai_eval.select(False, 1)[0], 1, ai_eval.Budget(0.5, HAIKU), path)
    assert model.calls == 0


def test_a_file_from_before_cost_was_saved_is_estimated_from_its_tokens():
    b = ai_eval.Budget(1.0, HAIKU)
    b.carry([{"input_tokens": 1_000_000, "output_tokens": 1_000_000}, {"cost_usd": 0.25}])
    assert b.carried == pytest.approx(0.10 + 0.50 + 0.25) and b.spent == b.carried
