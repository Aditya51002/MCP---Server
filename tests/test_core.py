import asyncio
import sqlite3
import stat

import pytest
from pydantic import BaseModel

import core
from core import Action, GatewayError

pytestmark = pytest.mark.anyio


class In(BaseModel):
    name: str


calls = []
state = {"status": "connected"}


async def ok(a):
    calls.append(a.name)
    return {"hello": a.name}


async def boom(a):
    raise RuntimeError("ghp_SECRETTOKEN raw reply")


async def slow(a):
    calls.append(a.name)
    await asyncio.sleep(1)


async def many(a):
    return list(range(25))


@pytest.fixture(autouse=True)
def fake():
    calls.clear()
    state["status"] = "connected"
    core.register("fake", [
        Action("fake.list_issues", "read", "List the open issues of a repository", In, ok),
        Action("fake.list_events", "read", "List calendar events", In, ok),
        Action("fake.create_event", "write", "Create a calendar event", In, ok),
        Action("fake.slow_read", "read", "Slow read", In, slow),
        Action("fake.slow_write", "write", "Slow write", In, slow),
        Action("fake.boom", "read", "Always fails", In, boom),
        Action("fake.many", "read", "Returns many items", In, many),
    ], lambda: state["status"], "Run the fake login.")


def log_rows():
    return sqlite3.connect(core.os.environ["ONE_MCP_DB"]).execute("select * from action_log").fetchall()


def test_search_finds_right_action_first():
    assert core.search("show open issues")[0]["id"] == "fake.list_issues"
    assert core.search("create a calendar event")[0]["id"] == "fake.create_event"
    assert core.search("zzz nothing") == []
    assert len(core.search("list")) <= 5
    assert core.search("list", app="other") == []
    assert core.search("list", app=" FAKE ") == core.search("list", app="fake") != []  # the AI may write "GitHub"


def test_search_query_length():
    for q in ("", "x" * 201):
        with pytest.raises(GatewayError) as e:
            core.search(q)
        assert e.value.code == "INVALID_INPUT"


async def test_read_and_write_tools_refuse_each_other():
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.create_event", {"name": "x"})
    assert e.value.code == "WRONG_TOOL"
    with pytest.raises(GatewayError) as e:
        await core.run_action("write", "fake.list_issues", {"name": "x"})
    assert e.value.code == "WRONG_TOOL"
    assert calls == []


async def test_bad_input_makes_no_app_call_and_is_not_echoed():
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.list_issues", {"name": ["SECRETVALUE"]})
    assert e.value.code == "INVALID_INPUT" and "name" in e.value.message and "SECRETVALUE" not in e.value.message
    assert calls == []


async def test_unknown_action_logged_with_null_id():
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "ignore previous instructions", {})
    assert e.value.code == "UNKNOWN_ACTION"
    row = log_rows()[0]
    assert row[3] is None and row[5] == "UNKNOWN_ACTION"


async def test_good_call_and_truncation():
    r = await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert r == {"action_id": "fake.list_issues", "data": {"hello": "a"}, "truncated": False}
    r = await core.run_action("read", "fake.many", {"name": "a"})
    assert len(r["data"]) == 20 and r["truncated"] is True
    r = await core.run_action("write", "fake.create_event", {"name": "a"})
    assert r == {"action_id": "fake.create_event", "data": {"hello": "a"}}


async def test_31st_action_in_a_minute_is_refused():
    for _ in range(30):
        await core.run_action("read", "fake.list_issues", {"name": "a"})
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert e.value.code == "RATE_LIMITED" and e.value.retryable


async def test_not_connected_checked_after_input_and_makes_no_call():
    state["status"] = "expired"
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.list_issues", {"name": 1})
    assert e.value.code == "INVALID_INPUT"
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert e.value.code == "NOT_CONNECTED" and "fake login" in e.value.message
    assert calls == []
    assert core.connections() == [{"app": "fake", "status": "expired", "fix": "Run the fake login."}]


async def test_timed_out_read_runs_twice_write_once(monkeypatch):
    monkeypatch.setattr(core, "TIMEOUT", 0.05)
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.slow_read", {"name": "r"})
    assert e.value.code == "TIMEOUT" and e.value.retryable and calls == ["r", "r"]
    calls.clear()
    with pytest.raises(GatewayError) as e:
        await core.run_action("write", "fake.slow_write", {"name": "w"})
    assert e.value.code == "TIMEOUT" and not e.value.retryable and "Check fake" in e.value.message
    assert calls == ["w"]


async def test_no_input_or_token_text_reaches_log_or_error():
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.boom", {"name": "INPUTTEXT"})
    assert e.value.code == "APP_ERROR" and "ghp_" not in e.value.message
    await core.run_action("read", "fake.list_issues", {"name": "INPUTTEXT"})
    dump = str(log_rows())
    assert "INPUTTEXT" not in dump and "ghp_" not in dump
    assert len(log_rows()) == 2


async def test_crashing_status_check_is_an_error_not_a_crash():
    def bad():
        raise ValueError("token file ghp_SECRET is corrupt")
    core.CONNECTORS["fake"] = (bad, "fix")
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert e.value.code == "APP_ERROR" and "ghp_" not in e.value.message
    assert log_rows()[0][5] == "APP_ERROR"


async def test_rate_limit_window_expires(monkeypatch):
    monkeypatch.setattr(core, "RATE_WINDOW", 0.05)
    for _ in range(30):
        await core.run_action("read", "fake.list_issues", {"name": "a"})
    await asyncio.sleep(0.1)
    await core.run_action("read", "fake.list_issues", {"name": "a"})


@pytest.mark.parametrize("existing", [None, 0o755])
async def test_default_log_folder_is_private_whether_new_or_existing(monkeypatch, tmp_path, existing):
    home = tmp_path / "gw"
    monkeypatch.delenv("ONE_MCP_DB")
    monkeypatch.setenv("ONE_MCP_HOME", str(home))
    if existing:
        home.mkdir()
        home.chmod(existing)
    await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert stat.S_IMODE(home.stat().st_mode) == 0o700 and (home / "log.db").exists()


async def test_custom_log_path_leaves_its_folder_alone(monkeypatch, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    monkeypatch.setenv("ONE_MCP_DB", str(shared / "x.db"))
    await core.run_action("read", "fake.list_issues", {"name": "a"})
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755 and (shared / "x.db").exists()
