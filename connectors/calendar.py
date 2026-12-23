"""Google Calendar connector. Sign in once with: python -m connectors.calendar login

The sign-in token lives in ~/.one-mcp-gateway/google_token.json (mode 600), outside the project.
google-auth is only used for the sign-in; token refresh and API calls use httpx2.
"""
import json
import os
import sys
import time
from pathlib import Path

import httpx2
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from core import Action, GatewayError, Partial, home, private_home

SCOPE = "https://www.googleapis.com/auth/calendar.events"  # the only permission we ask for
TOKEN_URL = "https://oauth2.googleapis.com/token"  # fixed, so an edited token file cannot redirect the secrets
API = "https://www.googleapis.com/calendar/v3"
FIX = "Run 'python -m connectors.calendar login' in the project folder and sign in with Google (see README)."
WANT = 21  # one more than the 20 the gateway returns, to know if there is more
_transport = None  # tests put an httpx2.MockTransport here
_cache: dict = {}  # access token and its expiry time, kept for this process only


def _token_file() -> Path:
    return home() / "google_token.json"


def _read() -> dict | None:
    try:
        d = json.loads(_token_file().read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None  # valid JSON that is not an object would crash status()


def _save(data: dict) -> None:
    private_home()
    p = _token_file()
    with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    os.chmod(p, 0o600)  # also fixes a file that already existed with looser rights


def status() -> str:
    d = _read()
    if not d or not d.get("refresh_token"):
        return "not_connected"
    return "expired" if d.get("expired") else "connected"


class Window(BaseModel):
    start: AwareDatetime = Field(description="ISO 8601 with a time zone, e.g. 2026-12-24T10:00:00+05:30")
    end: AwareDatetime = Field(description="ISO 8601 with a time zone, after start")

    @field_validator("start", "end", mode="before")
    @classmethod
    def _text_only(cls, v):
        if not isinstance(v, str):  # pydantic would turn a number into a UTC time
            raise ValueError("use ISO 8601 text with a time zone")
        return v

    @field_validator("end")
    @classmethod
    def _after_start(cls, v, info):
        if "start" in info.data and v <= info.data["start"]:
            raise ValueError("end must be after start")
        return v


class ListEvents(Window):
    pass


class CreateEvent(Window):
    title: str = Field(min_length=1, max_length=200)


async def _access_token(c: httpx2.AsyncClient) -> str:
    if _cache.get("exp", 0) > time.time() + 60:
        return _cache["token"]
    d = _read() or {}
    r = await c.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": d.get("refresh_token"),
                                      "client_id": d.get("client_id"), "client_secret": d.get("client_secret")})
    if r.status_code == 400 and r.json().get("error") == "invalid_grant":  # e.g. 7 days passed in "Testing" mode
        _save(d | {"expired": True})
        _cache.clear()
        raise GatewayError("NOT_CONNECTED", "Google sign-in expired. " + FIX, nothing_changed=True)
    if r.status_code != 200:
        raise GatewayError("APP_ERROR", f"Google sign-in refresh failed (HTTP {r.status_code}).", r.status_code >= 500, nothing_changed=True)  # before the real request: nothing was sent
    j = r.json()
    _cache.update(token=j["access_token"], exp=time.time() + j.get("expires_in", 3600))
    return _cache["token"]


def _fail(r: httpx2.Response) -> GatewayError:
    code = r.status_code
    if code == 401:
        _cache.clear()  # the next try refreshes the token
        return GatewayError("APP_ERROR", "Google rejected the sign-in token and did not act on the request. "
                                         "Sign in again, then retry. " + FIX, True, nothing_changed=True)
    if code == 429 or (code == 403 and "ateLimitExceeded" in r.text):
        return GatewayError("RATE_LIMITED", "Google Calendar rate limit reached. Wait a minute and try again.", True, nothing_changed=True)
    if code == 403:
        return GatewayError("APP_ERROR", "Google refused access. Check that the Calendar API is enabled in your Google project "
                                         "and that you signed in with the calendar.events permission.", nothing_changed=True)
    if code == 404:
        return GatewayError("NOT_FOUND", "Google Calendar could not find that calendar.", nothing_changed=True)
    return GatewayError("APP_ERROR", f"Google Calendar returned an error (HTTP {code}).", code >= 500, nothing_changed=code < 500)


async def _call(method: str, path: str, **kw) -> dict:
    async with httpx2.AsyncClient(transport=_transport, timeout=None) as c:  # core.TIMEOUT is the one limit
        token = await _access_token(c)
        r = await c.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, **kw)
    if r.status_code != 200:
        raise _fail(r)
    return r.json()


def _event(e: dict) -> dict:
    t = lambda k: (e.get(k) or {}).get("dateTime") or (e.get(k) or {}).get("date")  # noqa: E731  all-day events use "date"
    return {"id": e["id"], "title": e.get("summary", "(no title)"), "start": t("start"), "end": t("end"), "url": e.get("htmlLink")}


async def list_events(a: ListEvents) -> list[dict]:
    j = await _call("GET", "/calendars/primary/events", params={
        "timeMin": a.start.isoformat(), "timeMax": a.end.isoformat(), "singleEvents": "true",
        "orderBy": "startTime", "maxResults": WANT})
    out = [_event(e) for e in j.get("items", [])]
    return Partial(out) if j.get("nextPageToken") else out  # more pages exist: never report it as complete


async def create_event(a: CreateEvent) -> dict:
    return _event(await _call("POST", "/calendars/primary/events", json={
        "summary": a.title, "start": {"dateTime": a.start.isoformat()}, "end": {"dateTime": a.end.isoformat()}}))


ACTIONS = [
    Action("calendar.list_events", "read", "List the events and meetings in the user's Google Calendar between a start and an end time. Use it to see what is scheduled or whether the user is free.", ListEvents, list_events),
    Action("calendar.create_event", "write", "Create a new event or meeting in the user's Google Calendar with a title, a start time and an end time. Use it to schedule, book or add something to the calendar.", CreateEvent, create_event),
]


def login() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow  # only needed for sign-in

    secret = home() / "google_client_secret.json"
    if not secret.exists():
        sys.exit(f"Save your Google OAuth client file as {secret} first (see README).")
    creds = InstalledAppFlow.from_client_secrets_file(str(secret), [SCOPE]).run_local_server(port=0, prompt="consent")
    _save(json.loads(creds.to_json()))
    _cache.clear()
    print(f"Signed in. Token saved to {_token_file()} (readable only by you).")


if __name__ == "__main__":
    if sys.argv[1:] != ["login"]:
        sys.exit("usage: python -m connectors.calendar login")
    login()
