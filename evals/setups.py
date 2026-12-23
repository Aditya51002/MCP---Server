"""The two tool setups the AI test compares. Both use the same 4 real + ~82 fake actions.

A = the gateway: 5 tools (find_actions, run_read_action, run_write_action, list_connections, find_setup).
B = one tool per action (86 tools), the usual way to expose an app.
"""
import asyncio

from mcp import Client

import core
from connectors import calendar, github
from evals.fake_actions import fake_actions

CONTEXT = ("You are an assistant with access to the user's apps through tools. The user's GitHub owner is Aditya51002 and "
           "the repo is MCP---Server. The current date and time is 2026-12-24T09:00:00+05:30 (Wednesday), time zone Asia/Kolkata. "
           "Events last 1 hour unless stated. Only use a tool if one fits the request; otherwise say you cannot do it.")


def all_actions() -> list:
    return github.ACTIONS + calendar.ACTIONS + fake_actions()


def tools_a() -> list[dict]:
    from server import mcp  # importing server registers the real connectors

    async def get():
        async with Client(mcp) as c:
            return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in (await c.list_tools()).tools]
    return asyncio.run(get())


def tools_b() -> list[dict]:
    return [{"name": a.id.replace(".", "_"), "description": a.description, "input_schema": a.input_model.model_json_schema()}
            for a in all_actions()]


def search_registry() -> None:
    """Make setup A's find_actions search the same 86 actions that setup B lists."""
    core.ACTIONS = {a.id: a for a in all_actions()}
