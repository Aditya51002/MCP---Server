import asyncio
import json
import shutil
import stat

import httpx2
import pytest

import core
from connectors import calendar
from core import GatewayError

pytestmark = pytest.mark.anyio
seen = []
START, END = "2026-12-24T10:00:00+05:30", "2026-12-24T11:00:00+05:30"


def ev(n, **kw):
    return {"id": f"e{n}", "summary": f"event {n}", "start": {"dateTime": START}, "end": {"dateTime": END}, "htmlLink": f"https://x/{n}"} | kw


def serve(monkeypatch, api, token=None):
    """api(req) answers calendar calls; token(req) answers token refreshes (default: a good token)."""
    seen.clear()

    async def h(req):
        seen.append(req)
        if req.url.host == "oauth2.googleapis.com":
            return token(req) if token else httpx2.Response(200, json={"access_token": "at-SECRET", "expires_in": 3600})
        r = api(req)
        return await r if asyncio.iscoroutine(r) else r
    monkeypatch.setattr(calendar, "_transport", httpx2.MockTransport(h))


def api_calls():
    return [r for r in seen if r.url.host != "oauth2.googleapis.com"]


@pytest.fixture(autouse=True)
def signed_in():
    calendar._cache.clear()
    calendar._save({"refresh_token": "rt-SECRET", "client_id": "cid", "client_secret": "csec-SECRET"})
    core.register("calendar", calendar.ACTIONS, calendar.status, calendar.FIX)


async def run(kind, action, **inp):
    return await core.run_action(kind, f"calendar.{action}", inp)


async def test_list_events(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": [ev(1), ev(2, start={"date": "2026-12-25"}, summary=None)]}))
    r = await run("read", "list_events", start=START, end=END)
    assert r["truncated"] is False and r["data"][0] == {"id": "e1", "title": "event 1", "start": START, "end": END, "url": "https://x/1"}
    assert r["data"][1]["start"] == "2026-12-25"
    q = api_calls()[0]
    assert q.headers["authorization"] == "Bearer at-SECRET" and q.url.params["timeMin"] == START and q.url.path.endswith("/calendars/primary/events")


async def test_list_truncated(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": [ev(n) for n in range(21)]}))
    r = await run("read", "list_events", start=START, end=END)
    assert len(r["data"]) == 20 and r["truncated"] is True
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": [ev(1)], "nextPageToken": "more"}))
    assert (await run("read", "list_events", start=START, end=END))["truncated"] is True


async def test_create_event(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=ev(5, summary="Lunch")))
    r = await run("write", "create_event", title="Lunch", start=START, end=END)
    assert r["data"]["title"] == "Lunch" and set(r) == {"action_id", "data"}
    q = api_calls()[0]
    assert q.method == "POST" and json.loads(q.content) == {"summary": "Lunch", "start": {"dateTime": START}, "end": {"dateTime": END}}


@pytest.mark.parametrize("start,end", [
    ("2026-12-24T10:00:00", END),          # no time zone
    ("2026-12-24", "2026-12-25"),          # date only
    (START, "2026-12-24T11:00:00"),
    (1766570400, END),                     # a number would silently become UTC
    (END, START),                          # end before start
    (START, START),                        # end equal to start
])
async def test_bad_times_refused_before_any_call(monkeypatch, start, end):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=ev(1)))
    for kind, action, extra in (("read", "list_events", {}), ("write", "create_event", {"title": "x"})):
        with pytest.raises(GatewayError) as e:
            await run(kind, action, start=start, end=end, **extra)
        assert e.value.code == "INVALID_INPUT"
    assert seen == []


async def test_end_before_start_message_names_the_field(monkeypatch):
    with pytest.raises(GatewayError) as e:
        await run("read", "list_events", start=END, end=START)
    assert "end" in e.value.message


async def test_same_times_in_other_zones_are_accepted(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": []}))
    await run("read", "list_events", start="2026-12-24T04:30:00Z", end="2026-12-24T06:30:00+00:00")


async def test_not_signed_in(monkeypatch):
    calendar._token_file().unlink()
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": []}))
    with pytest.raises(GatewayError) as e:
        await run("read", "list_events", start=START, end=END)
    assert e.value.code == "NOT_CONNECTED" and "login" in e.value.message and seen == []


async def test_expired_sign_in_gives_not_connected(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": []}),
          token=lambda req: httpx2.Response(400, json={"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
    with pytest.raises(GatewayError) as e:
        await run("read", "list_events", start=START, end=END)
    assert e.value.code == "NOT_CONNECTED" and "login" in e.value.message and "SECRET" not in e.value.message
    assert api_calls() == [] and len(seen) == 1  # no retry of the refresh
    assert calendar.status() == "expired" and core.connections()[0]["status"] == "expired"
    # the next call is refused up front, without touching Google
    with pytest.raises(GatewayError) as e:
        await run("read", "list_events", start=START, end=END)
    assert e.value.code == "NOT_CONNECTED" and len(seen) == 1


async def test_access_token_is_reused(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json={"items": []}))
    for _ in range(3):
        await run("read", "list_events", start=START, end=END)
    assert len([r for r in seen if r.url.host == "oauth2.googleapis.com"]) == 1
    assert b"rt-SECRET" in [r for r in seen if r.url.host == "oauth2.googleapis.com"][0].content


async def test_timed_out_create_is_sent_once(monkeypatch):
    async def slow(req):
        await asyncio.sleep(1)
    monkeypatch.setattr(core, "TIMEOUT", 0.2)
    serve(monkeypatch, slow)
    with pytest.raises(GatewayError) as e:
        await run("write", "create_event", title="x", start=START, end=END)
    assert e.value.code == "TIMEOUT" and not e.value.retryable and "Check calendar" in e.value.message
    assert len(api_calls()) == 1


@pytest.mark.parametrize("resp,code,retryable", [
    (httpx2.Response(403, json={"error": {"errors": [{"reason": "rateLimitExceeded"}]}}), "RATE_LIMITED", True),
    (httpx2.Response(429), "RATE_LIMITED", True),
    (httpx2.Response(403, json={"error": {"errors": [{"reason": "accessNotConfigured"}]}}), "APP_ERROR", False),
    (httpx2.Response(404, text="SECRETREPLY"), "NOT_FOUND", False),
])
async def test_error_mapping(monkeypatch, resp, code, retryable):
    serve(monkeypatch, lambda req: resp)
    with pytest.raises(GatewayError) as e:
        await run("read", "list_events", start=START, end=END)
    assert (e.value.code, e.value.retryable) == (code, retryable)
    assert "SECRET" not in e.value.message and len(api_calls()) == 1


async def test_server_error_read_retried_once_write_not(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(503))
    with pytest.raises(GatewayError):
        await run("read", "list_events", start=START, end=END)
    assert len(api_calls()) == 2
    with pytest.raises(GatewayError) as e:
        await run("write", "create_event", title="x", start=START, end=END)
    assert len(api_calls()) == 3 and not e.value.retryable


async def test_rejected_access_token_is_refreshed_on_retry(monkeypatch):
    replies = iter([httpx2.Response(401), httpx2.Response(200, json={"items": [ev(1)]})])
    serve(monkeypatch, lambda req: next(replies))
    r = await run("read", "list_events", start=START, end=END)
    assert len(r["data"]) == 1 and len([x for x in seen if x.url.host == "oauth2.googleapis.com"]) == 2


def test_token_file_is_private_and_scope_is_narrow():
    assert stat.S_IMODE(calendar._token_file().stat().st_mode) == 0o600
    calendar._token_file().chmod(0o644)
    calendar._save({"refresh_token": "x"})
    assert stat.S_IMODE(calendar._token_file().stat().st_mode) == 0o600
    assert calendar.SCOPE == "https://www.googleapis.com/auth/calendar.events"


@pytest.mark.parametrize("junk", ["[1]", '"text"', "123", "null", "{not json"])
def test_token_file_that_is_not_an_object_means_not_connected(junk):
    calendar._token_file().write_text(junk)
    assert calendar.status() == "not_connected"
    assert core.connections()[0]["status"] == "not_connected"


@pytest.mark.parametrize("existing", [None, 0o755])
def test_save_makes_the_folder_private_whether_new_or_existing(existing):
    home = core.home()
    shutil.rmtree(home)  # the fixture already signed in, so start from no folder at all
    if existing:
        home.mkdir(parents=True)
        home.chmod(existing)
    calendar._save({"refresh_token": "x"})
    assert stat.S_IMODE(home.stat().st_mode) == 0o700 and stat.S_IMODE(calendar._token_file().stat().st_mode) == 0o600


async def test_rejected_write_says_sign_in_again_and_may_be_retried(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(401))
    with pytest.raises(GatewayError) as e:
        await run("write", "create_event", title="x", start=START, end=END)
    assert len(api_calls()) == 1  # never re-sent by the gateway
    assert e.value.retryable is True and "Sign in again, then retry" in e.value.message and "login" in e.value.message
    assert calendar._cache == {}


async def test_unclear_write_failure_is_still_not_retryable(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(503))
    with pytest.raises(GatewayError) as e:
        await run("write", "create_event", title="x", start=START, end=END)
    assert e.value.retryable is False


class FakeFlow:
    scopes = None

    @classmethod
    def from_client_secrets_file(cls, path, scopes):
        FakeFlow.scopes = scopes
        return cls()

    def run_local_server(self, **kw):
        FakeFlow.kw = kw
        return type("C", (), {"to_json": lambda s: json.dumps({"refresh_token": "rt-NEW-SECRET", "client_id": "c", "client_secret": "s"})})()


def test_login_asks_only_for_calendar_events_and_saves_a_private_token(monkeypatch, capsys):
    monkeypatch.setattr("google_auth_oauthlib.flow.InstalledAppFlow", FakeFlow)
    calendar._token_file().unlink()
    (core.home() / "google_client_secret.json").write_text("{}")
    calendar.login()
    assert FakeFlow.scopes == ["https://www.googleapis.com/auth/calendar.events"]
    assert json.loads(calendar._token_file().read_text())["refresh_token"] == "rt-NEW-SECRET"
    assert stat.S_IMODE(calendar._token_file().stat().st_mode) == 0o600 and calendar.status() == "connected"
    out = capsys.readouterr()
    assert "SECRET" not in out.out + out.err


def test_login_without_client_file_stops_with_a_clear_message():
    with pytest.raises(SystemExit) as e:
        calendar.login()
    assert "google_client_secret.json" in str(e.value)
