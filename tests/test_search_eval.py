import json

from evals import search_eval


def test_search_eval_runs_and_its_counts_add_up():
    res = search_eval.evaluate()
    assert list(res)[0] == "real_only_4_actions" and list(res)[1].startswith("real_plus_")
    for s in res.values():
        a, n = s["answerable"], s["no_answer"]
        assert (a["requests"], n["requests"]) == (25, 5) and len(s["per_request"]) == 30
        assert 0 <= a["right_action_first"] <= a["right_action_in_top5"] <= 25
        assert a["right_action_in_top5"] + a["search_returned_nothing"] <= 25
        assert n["search_returned_nothing"] + n["search_returned_something"] == 5
        assert all(len(r["returned"]) <= 5 for r in s["per_request"])


def test_saved_first_scores_match_the_requests_file():
    saved = json.loads(next(search_eval.HERE.glob("results/search_*.json")).read_text())
    assert saved["model"].startswith("none") and len(saved["results"]) == 2
    ids = {r["id"] for r in search_eval.REQUESTS}
    for s in saved["results"].values():
        assert {r["id"] for r in s["per_request"]} == ids
