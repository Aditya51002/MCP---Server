import json
import sys
from pathlib import Path

import httpx2
import pytest
from mcp import Client, StdioServerParameters

import core
from connectors import github
from server import mcp

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def apps(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_FAKE")
    core.register("github", github.ACTIONS, github.status, github.FIX)


def body(r):
    return json.loads(r.content[0].text)


async def test_exactly_five_tools_with_right_annotations():
    async with Client(mcp) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == {"find_actions", "run_read_action", "run_write_action", "list_connections", "find_setup"}
    for name, t in tools.items():
        assert t.annotations.read_only_hint is (name != "run_write_action")
        assert t.description
    assert "WITHOUT names" in tools["find_setup"].description and "at most 3" in tools["find_setup"].description


async def test_good_calls(monkeypatch):
    def h(req):
        return httpx2.Response(200, json=[{"number": 1, "title": "t", "state": "open", "html_url": "u", "user": {"login": "b"},
                                           "labels": [], "created_at": "c", "updated_at": "u"}])
    monkeypatch.setattr(github, "_transport", httpx2.MockTransport(h))
    async with Client(mcp) as c:
        r = await c.call_tool("find_actions", {"query": "list issues"})
        assert not r.is_error and body(r)["actions"][0]["id"] == "github.list_issues"
        r = await c.call_tool("run_read_action", {"action_id": "github.list_issues", "input": {"owner": "o", "repo": "r"}})
        assert not r.is_error and body(r)["data"][0]["number"] == 1 and body(r)["truncated"] is False
        assert r.structured_content == body(r)
        r = await c.call_tool("list_connections", {})
        assert body(r) == {"connections": [{"app": "github", "status": "connected"}]}
        r = await c.call_tool("find_setup", {})
        assert len(body(r)["items"]) == 10
        r = await c.call_tool("find_setup", {"names": ["Slack"]})
        assert body(r)["items"][0]["steps"]


@pytest.mark.parametrize("tool,args,code", [
    ("run_read_action", {"action_id": "nope", "input": {}}, "UNKNOWN_ACTION"),
    ("run_read_action", {"action_id": "github.list_issues", "input": {"owner": "..", "repo": "r"}}, "INVALID_INPUT"),
    ("run_write_action", {"action_id": "github.list_issues", "input": {}}, "WRONG_TOOL"),
    ("find_actions", {"query": ""}, "INVALID_INPUT"),
    ("find_setup", {"names": ["Notion"]}, "UNKNOWN_SETUP_NAME"),
])
async def test_errors_are_tool_errors_with_json(tool, args, code):
    async with Client(mcp) as c:
        r = await c.call_tool(tool, args)
    assert r.is_error
    err = body(r)["error"]
    assert err["code"] == code and err["message"] and isinstance(err["retryable"], bool)


async def test_runs_over_stdio(tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["server.py"], cwd=str(ROOT),
                                   env={"ONE_MCP_DB": str(tmp_path / "log.db"), "ONE_MCP_HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"})
    async with Client(params) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        r = await c.call_tool("list_connections", {})
    assert names == {"find_actions", "run_read_action", "run_write_action", "list_connections", "find_setup"}
    assert [(x["app"], x["status"]) for x in body(r)["connections"]] == [("github", "not_connected"), ("calendar", "not_connected")]
