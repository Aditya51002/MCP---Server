import json
import re
from pathlib import Path

from connectors import calendar, github
from evals.fake_actions import FAKE, fake_actions

REQUESTS = json.loads((Path(__file__).parent.parent / "evals" / "requests.json").read_text())
REAL = {a.id for a in github.ACTIONS + calendar.ACTIONS}


def test_fakes_are_well_formed_and_do_not_collide_with_real_actions():
    ids = [f[0] for f in FAKE]
    assert 75 <= len(ids) <= 90 and len(set(ids)) == len(ids) and not set(ids) & REAL
    for a in fake_actions():
        assert a.kind in ("read", "write") and a.description and a.input_model.model_json_schema()["type"] == "object"


def test_no_fake_action_can_answer_a_request():
    # the owner's rules: no email sending, chat posting, issue creating, event deleting, pull request
    # merging, other issue trackers, other calendars, free/busy or quick-add
    banned_words = re.compile(r"send|post|delete|remove|merge|create_issue|free_busy|freebusy|quick|invite", re.I)
    banned_apps = {"jira", "linear", "asana", "trello", "outlook", "ical", "zoom", "notion", "todo", "tasks", "reminders"}
    for id_, kind, desc, _ in FAKE:
        assert not banned_words.search(id_), id_
        assert id_.split(".")[0] not in banned_apps, id_
        assert not (kind == "write" and id_.startswith(("gmail.send", "slack.post"))), id_
        assert "issue" not in id_ or id_ in REAL, id_  # no other action may list, get or create issues
    assert {r["expected_action"] for r in REQUESTS} - {None} <= REAL
    assert sum(r["expected_action"] is None for r in REQUESTS) == 5 and len(REQUESTS) == 30
