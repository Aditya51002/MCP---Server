import json

from evals import search_eval


def test_tie_aware_eval_runs_and_its_numbers_are_consistent():
    res = search_eval.evaluate(search_eval.ORIGINAL)
    first, second = res.values()
    assert (first["orders"], second["orders"]) == (24, 20)
    for s in res.values():
        a, n = s["answerable"], s["no_answer"]
        assert (a["requests"], n["requests"]) == (25, 5) and len(s["per_request"]) == 30
        for k in ("right_action_first", "right_action_in_top5", "search_returned_nothing"):
            assert 0 <= a[k]["min"] <= a[k]["mean"] <= a[k]["max"] <= 25
        assert a["right_action_first"]["mean"] <= a["right_action_in_top5"]["mean"]
        assert all(len(r["returned_in_first_order"]) <= 5 for r in s["per_request"])


def test_ties_depend_on_list_order_so_scores_are_averaged():
    # a single order is luck: the same request is right in some orders and wrong in others
    s = search_eval.evaluate(search_eval.ORIGINAL)["real_only_4_actions"]
    r08 = next(r for r in s["per_request"] if r["id"] == "r08")
    assert 0 < r08["first_rate"] < 1 or s["answerable"]["right_action_first"]["min"] < s["answerable"]["right_action_first"]["max"]


def test_saved_first_scores_are_kept_and_match_the_requests_file():
    first = json.loads((search_eval.HERE / "results" / "search_2026-12-23.json").read_text())
    assert first["model"].startswith("none") and len(first["results"]) == 2
    assert {r["id"] for r in first["results"]["real_only_4_actions"]["per_request"]} == {r["id"] for r in search_eval.ORIGINAL}
