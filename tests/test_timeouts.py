"""Real sockets: a local server that is slow, silent or drops the connection. Mocks cannot show that httpx2's own 5s timeout is gone."""
import asyncio
import contextlib
import json
import time

import httpx2
import pytest

import core
from connectors import calendar, github
from core import Action, GatewayError

pytestmark = pytest.mark.anyio
START, END = "2026-12-24T10:00:00+05:30", "2026-12-24T11:00:00+05:30"
ISSUE = {"number": 1, "title": "t", "state": "open", "html_url": "u", "created_at": "c", "updated_at": "u", "labels": []}
LIST = {"owner": "o", "repo": "r"}
EVENTS = {"start": START, "end": END}
CREATE = {"title": "x", "start": START, "end": END}


def reply(body, status=b"200 OK"):
    data = json.dumps(body).encode()
    return b"HTTP/1.1 %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (status, len(data)) + data


@contextlib.asynccontextmanager
async def local(handler):
    """handler(method, path, reader, writer); `hits` lists every request that arrived as (method, path)."""
    hits = []

    async def on_connect(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0].decode().split()
            hits.append((head[0], head[1]))
            await handler(head[0], head[1], reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}", hits
    finally:
        server.close()
        await server.wait_closed()


def answer(method, path):
    return reply({"items": []} if "calendar" in path else [ISSUE]) if method == "GET" else reply({"id": "e1", "summary": "x"})


@pytest.fixture(autouse=True)
def apps(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_FAKE")
    calendar._save({"refresh_token": "rt", "client_id": "c", "client_secret": "s"})
    monkeypatch.setattr(calendar, "_cache", {"token": "at", "exp": time.time() + 3600})  # no token refresh: only the API call is under test
    core.register("github", github.ACTIONS, github.status, github.FIX)
    core.register("calendar", calendar.ACTIONS, calendar.status, calendar.FIX)


def point_at(monkeypatch, base):
    monkeypatch.setattr(github, "API", base)
    monkeypatch.setattr(calendar, "API", base + "/calendar/v3")


async def test_a_6_second_answer_is_not_cut_at_httpx2s_5_second_default(monkeypatch):
    async def slow(method, path, reader, writer):
        await asyncio.sleep(6)
        writer.write(answer(method, path))
        await writer.drain()
    async with local(slow) as (base, hits):
        point_at(monkeypatch, base)
        t = time.monotonic()
        gh, cal = await asyncio.gather(core.run_action("read", "github.list_issues", LIST), core.run_action("read", "calendar.list_events", EVENTS))
        assert 5.9 < time.monotonic() - t < 9
    assert gh["data"][0]["number"] == 1 and cal["data"] == [] and len(hits) == 2  # no retry was needed


async def silent(method, path, reader, writer):
    await reader.read()  # never answers; ends when the client gives up


async def test_silence_past_core_timeout_is_a_timeout_read_twice_write_once(monkeypatch):
    monkeypatch.setattr(core, "TIMEOUT", 0.3)
    async with local(silent) as (base, hits):
        point_at(monkeypatch, base)
        for action, inp in (("github.list_issues", LIST), ("calendar.list_events", EVENTS)):
            hits.clear()
            with pytest.raises(GatewayError) as e:
                await core.run_action("read", action, inp)
            assert e.value.code == "TIMEOUT" and e.value.retryable and len(hits) == 2
        hits.clear()
        with pytest.raises(GatewayError) as e:
            await core.run_action("write", "calendar.create_event", CREATE)
        assert e.value.code == "TIMEOUT" and e.value.retryable is False and "Check calendar" in e.value.message
        assert [h[0] for h in hits] == ["POST"]


async def test_a_lost_connection_is_an_error_and_a_write_says_to_check_the_app(monkeypatch):
    async def hang_up(method, path, reader, writer):
        pass  # closes without answering
    async with local(hang_up) as (base, hits):
        point_at(monkeypatch, base)
        with pytest.raises(GatewayError) as e:
            await core.run_action("read", "calendar.list_events", EVENTS)
        assert e.value.code == "APP_ERROR" and e.value.retryable and "connection" in e.value.message and len(hits) == 2
        hits.clear()
        with pytest.raises(GatewayError) as e:
            await core.run_action("write", "calendar.create_event", CREATE)
        assert e.value.code == "APP_ERROR" and e.value.retryable is False and "Check calendar to see if the change was made" in e.value.message
        assert len(hits) == 1


async def test_a_write_that_gets_a_5xx_says_to_check_the_app_but_a_clear_refusal_does_not(monkeypatch):
    status = [b"503 Service Unavailable"]

    async def fixed(method, path, reader, writer):
        writer.write(reply({"error": "x"}, status[0]))
        await writer.drain()
    async with local(fixed) as (base, hits):
        point_at(monkeypatch, base)
        with pytest.raises(GatewayError) as e:
            await core.run_action("write", "calendar.create_event", CREATE)
        assert e.value.retryable is False and "Check calendar to see if the change was made before trying again" in e.value.message and len(hits) == 1
        status[0] = b"403 Forbidden"  # Google said no: nothing was created, so no need to go and look
        with pytest.raises(GatewayError) as e:
            await core.run_action("write", "calendar.create_event", CREATE)
        assert e.value.code == "APP_ERROR" and "Check calendar to see" not in e.value.message and e.value.retryable is False


@pytest.mark.parametrize("error", [httpx2.ReadTimeout("slow"), httpx2.ConnectTimeout("slow"), httpx2.PoolTimeout("slow")])
async def test_a_timeout_raised_by_httpx2_itself_is_reported_as_timeout(error):
    async def boom(args):
        raise error
    for kind in ("read", "write"):
        core.ACTIONS["t." + kind] = Action("t." + kind, kind, "t", github.ListIssues, boom)
    core.CONNECTORS["t"] = (lambda: "connected", "")
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "t.read", LIST)
    assert e.value.code == "TIMEOUT" and e.value.retryable
    with pytest.raises(GatewayError) as e:
        await core.run_action("write", "t.write", LIST)
    assert e.value.code == "TIMEOUT" and e.value.retryable is False and "Check t to see" in e.value.message
