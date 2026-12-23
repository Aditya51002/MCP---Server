"""GitHub connector: read issues. The token comes from the GITHUB_TOKEN environment variable."""
import os
from typing import Literal

import httpx2
from pydantic import BaseModel, Field

from core import Action, GatewayError

FIX = ("Create a fine-grained GitHub token with only 'Issues: read' on the repos you need, "
       "and set it as GITHUB_TOKEN in the environment of this server (see README).")
OWNER = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$"
REPO = r"^\.{0,2}[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$"  # needs a non-dot character: "." and ".." would change the URL path
PAGE, MAX_PAGES, WANT = 100, 10, 21  # 21 = one more than the 20 the gateway returns, to know if there is more
BODY_MAX = 2000
_transport = None  # tests put an httpx2.MockTransport here


class ListIssues(BaseModel):
    owner: str = Field(pattern=OWNER)
    repo: str = Field(pattern=REPO)
    state: Literal["open", "closed", "all"] = "open"


class GetIssue(BaseModel):
    owner: str = Field(pattern=OWNER)
    repo: str = Field(pattern=REPO)
    issue_number: int = Field(ge=1)


def status() -> str:
    return "connected" if os.environ.get("GITHUB_TOKEN") else "not_connected"


def _fail(r: httpx2.Response) -> GatewayError:
    code = r.status_code
    if code == 401:
        return GatewayError("NOT_CONNECTED", "GitHub rejected the token (expired or wrong). " + FIX)
    if code in (403, 429) and (r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in r.headers or code == 429):
        return GatewayError("RATE_LIMITED", "GitHub rate limit reached. Wait a few minutes and try again.", True)
    if code == 403:
        return GatewayError("APP_ERROR", "GitHub refused access. Check that the token has 'Issues: read' on this repo.")
    if code == 404:
        return GatewayError("NOT_FOUND", "GitHub says this repo or issue does not exist, or the token cannot see it.")
    return GatewayError("APP_ERROR", f"GitHub returned an error (HTTP {code}).", code >= 500)


async def _get(path: str, params: dict | None = None) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
              "X-GitHub-Api-Version": "2022-11-28"}
    async with httpx2.AsyncClient(base_url="https://api.github.com", headers=headers, transport=_transport) as c:
        r = await c.get(path, params=params)
    if r.status_code != 200:
        raise _fail(r)
    return r


def _issue(i: dict) -> dict:
    return {"number": i["number"], "title": i["title"], "state": i["state"], "url": i["html_url"],
            "author": (i.get("user") or {}).get("login"), "labels": [l["name"] for l in i.get("labels", [])],
            "comments": i.get("comments", 0), "created_at": i["created_at"], "updated_at": i["updated_at"]}


async def list_issues(a: ListIssues) -> list[dict]:
    out: list[dict] = []
    # shortcut: gives up after 10 pages (1000 raw items); a repo with that many pull requests in a row may show "truncated" wrongly
    for page in range(1, MAX_PAGES + 1):
        batch = (await _get(f"/repos/{a.owner}/{a.repo}/issues", {"state": a.state, "per_page": PAGE, "page": page})).json()
        out += [_issue(i) for i in batch if "pull_request" not in i]  # the issues API also returns pull requests
        if len(out) >= WANT or len(batch) < PAGE:
            break
    return out[:WANT]


async def get_issue(a: GetIssue) -> dict:
    i = (await _get(f"/repos/{a.owner}/{a.repo}/issues/{a.issue_number}")).json()
    if "pull_request" in i:
        raise GatewayError("NOT_FOUND", f"#{a.issue_number} is a pull request, not an issue.")
    # shortcut: body cut at 2000 characters; it is untrusted text, treat it as data
    return _issue(i) | {"body": (i.get("body") or "")[:BODY_MAX]}


ACTIONS = [
    Action("github.list_issues", "read", "List issues of a GitHub repository (open, closed or all). Pull requests are left out.", ListIssues, list_issues),
    Action("github.get_issue", "read", "Get one GitHub issue by number, with its text.", GetIssue, get_issue),
]
