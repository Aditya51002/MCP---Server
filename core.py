"""Core: action registry, search, safety check, action log, errors."""
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

import httpx2
from pydantic import BaseModel, ValidationError

TIMEOUT = 10.0
RATE_LIMIT, RATE_WINDOW = 30, 60.0  # shortcut: counted in memory, resets on restart, upgrade when more than one user or process shares the server
MAX_ITEMS = 20
# shortcut: tiny stopword list, word matching only; upgrade to embeddings if search evals miss
STOP = {"the", "and", "for", "with", "from", "that", "this", "all", "my", "me", "to", "of", "a", "an", "in", "on", "is", "it"}


class GatewayError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, nothing_changed: bool = False):
        super().__init__(message)
        # nothing_changed: the app definitely did not act, so even a write may be retried
        self.code, self.message, self.retryable, self.nothing_changed = code, message, retryable, nothing_changed

    def payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, "retryable": self.retryable}}


class Partial(list):
    """A list the connector knows may be incomplete; the result is reported as truncated."""


@dataclass(frozen=True)
class Action:
    id: str  # "github.list_issues"
    kind: Literal["read", "write"]
    description: str
    input_model: type[BaseModel]
    run: Callable[[BaseModel], Awaitable[Any]]

    @property
    def app(self) -> str:
        return self.id.split(".", 1)[0]


ACTIONS: dict[str, Action] = {}
CONNECTORS: dict[str, tuple[Callable[[], str], str]] = {}  # app -> (status(), fix text)
_calls: deque[float] = deque()


def home() -> Path:
    return Path(os.environ.get("ONE_MCP_HOME") or Path.home() / ".one-mcp-gateway")


def private_home() -> Path:
    """The gateway's own folder (log, Google token), created or repaired so only the user can open it."""
    d = home()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)  # also fixes a folder that already existed with looser rights
    return d


def register(app: str, actions: list[Action], status: Callable[[], str], fix: str) -> None:
    CONNECTORS[app] = (status, fix)
    for a in actions:
        ACTIONS[a.id] = a


# ---- search -----------------------------------------------------------------
def _words(text: str) -> set[str]:
    ws = re.findall(r"[a-z0-9]+", text.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in ws} - STOP


def _takes_a_number(a: Action) -> bool:
    return any(f.is_required() and f.annotation is int for f in a.input_model.model_fields.values())


def search(query: str, app: str | None = None) -> list[dict]:
    if not 1 <= len(query) <= 200:
        raise GatewayError("INVALID_INPUT", "query must be 1-200 characters.")
    q, number = _words(query), re.search(r"\b\d+\b", query)
    scored = []
    for a in ACTIONS.values():
        if app and a.app != app.strip().lower():
            continue
        s = len(q & _words(a.id + " " + a.description))
        if s and number and _takes_a_number(a):  # "issue 42" means one issue: it beats the action that lists many
            s += 1
        scored.append((s, a))
    scored = sorted((s for s in scored if s[0]), key=lambda s: -s[0])  # stable: ties keep registry order
    return [
        {"id": a.id, "app": a.app, "kind": a.kind, "description": a.description,
         "input_schema": a.input_model.model_json_schema()}
        for _, a in scored[:5]
    ]


def connections() -> list[dict]:
    out = []
    for app, (status, fix) in CONNECTORS.items():
        s = status()
        out.append({"app": app, "status": s} if s == "connected" else {"app": app, "status": s, "fix": fix})
    return out


# ---- setup finder -----------------------------------------------------------
CATALOG: list[dict] = json.loads((Path(__file__).parent / "catalog.json").read_text())


def find_setup(names: list[str] | None = None) -> dict:
    if not names:  # the catalog without steps: the AI picks names, then asks for those
        return {"items": [{k: i[k] for k in ("name", "type", "use_for")} for i in CATALOG]}
    if len(names) > 3:
        raise GatewayError("INVALID_INPUT", "Ask for at most 3 names at a time.")
    by_name = {i["name"].lower(): i for i in CATALOG}
    bad = [n for n in names if n.lower() not in by_name]
    if bad:  # names are public catalog text, so listing the valid ones leaks nothing
        raise GatewayError("UNKNOWN_SETUP_NAME", "Unknown name. Use these exact names: " + ", ".join(i["name"] for i in CATALOG) + ".")
    return {"items": [{k: i[k] for k in ("name", "type", "use_for", "steps")} for i in (by_name[n.lower()] for n in names)]}


# ---- log --------------------------------------------------------------------
_SCHEMA = """CREATE TABLE IF NOT EXISTS action_log (
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  tool TEXT NOT NULL,
  action_id TEXT,
  status TEXT NOT NULL,
  error_code TEXT,
  duration_ms INTEGER NOT NULL
)"""


def _log(tool: str, action_id: str | None, code: str | None, started: float) -> None:
    try:
        if custom := os.environ.get("ONE_MCP_DB"):  # a folder the user chose is theirs: do not change its rights
            path = Path(custom)
            path.parent.mkdir(parents=True, exist_ok=True)
        else:
            path = private_home() / "log.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(_SCHEMA)
            db.execute(
                "INSERT INTO action_log (created_at, tool, action_id, status, error_code, duration_ms) VALUES (?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), tool, action_id, "error" if code else "ok", code,
                 int((time.monotonic() - started) * 1000)),
            )
    except (sqlite3.Error, OSError) as e:  # a broken log must not block the action; stdout is reserved for MCP
        print(f"action log failed: {type(e).__name__}", file=sys.stderr)


# ---- safety check + run -----------------------------------------------------
async def run_action(kind: Literal["read", "write"], action_id: Any, raw: Any) -> dict:
    started = time.monotonic()
    action = ACTIONS.get(action_id) if isinstance(action_id, str) else None  # unknown text is never logged
    code = None
    try:
        return await _run(kind, action, raw)
    except GatewayError as e:
        code = e.code
        raise
    except Exception:  # e.g. a connector's status() crashed; keep the error format and the log honest
        code = "APP_ERROR"
        raise GatewayError("APP_ERROR", "The gateway hit an unexpected problem checking or running this action.", True)
    finally:
        _log(f"run_{kind}_action", action.id if action else None, code, started)


async def _run(kind: str, action: Action | None, raw: Any) -> dict:
    if action is None:
        raise GatewayError("UNKNOWN_ACTION", "No such action. Use find_actions to get valid action ids.")
    if action.kind != kind:
        raise GatewayError("WRONG_TOOL", f"{action.id} is a {action.kind} action. Use run_{action.kind}_action instead.")
    try:
        args = action.input_model.model_validate(raw)
    except ValidationError as e:  # name the fields only: error text would echo the input values
        fields = ", ".join(".".join(map(str, x["loc"])) or "input" for x in e.errors())
        raise GatewayError("INVALID_INPUT", f"Invalid input for {action.id}. Check: {fields}. find_actions shows the schema.")
    now = time.monotonic()
    while _calls and now - _calls[0] > RATE_WINDOW:
        _calls.popleft()
    if len(_calls) >= RATE_LIMIT:
        raise GatewayError("RATE_LIMITED", f"More than {RATE_LIMIT} actions in a minute. Wait a minute and retry.", True)
    _calls.append(now)
    status, fix = CONNECTORS[action.app]
    if (s := status()) != "connected":
        raise GatewayError("NOT_CONNECTED", f"{action.app} is {s.replace('_', ' ')}. {fix}")

    last: GatewayError | None = None
    for _ in range(2 if kind == "read" else 1):  # a write is never retried
        try:
            data = await asyncio.wait_for(action.run(args), TIMEOUT)
            last = None
            break
        except (asyncio.TimeoutError, httpx2.TimeoutException):  # our own limit, or one a library raised
            last = GatewayError("TIMEOUT", f"{action.app} did not answer in {TIMEOUT:g}s." + (" Try again later." if kind == "read" else ""), kind == "read")
        except httpx2.TransportError:  # connection lost, reset or refused
            last = GatewayError("APP_ERROR", f"The connection to {action.app} was lost.", True)
        except GatewayError as e:
            last = e
            if e.code != "APP_ERROR" or not e.retryable:  # only transient app failures are worth a second try
                break
        except Exception:  # never forward exception text: it may hold a token or a raw reply
            last = GatewayError("APP_ERROR", f"{action.app} failed unexpectedly.", True)
    if last:
        if kind == "write" and not last.nothing_changed:  # timeout, lost connection, 5xx: the call may have reached the app
            last.retryable = False
            last.message += f" Check {action.app} to see if the change was made before trying again."
        raise last
    if kind == "write":
        return {"action_id": action.id, "data": data}
    truncated = isinstance(data, list) and (len(data) > MAX_ITEMS or isinstance(data, Partial))
    return {"action_id": action.id, "data": list(data[:MAX_ITEMS]) if truncated else data, "truncated": truncated}
