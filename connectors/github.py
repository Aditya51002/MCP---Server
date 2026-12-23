"""GitHub connector: read issues. The token comes from the GITHUB_TOKEN environment variable."""
import os
import re
from typing import Literal

import httpx2
from pydantic import BaseModel, Field

from core import Action, GatewayError, Partial

FIX = ("Create a fine-grained GitHub token with only 'Issues: read' on the repos you need, "
       "and set it as GITHUB_TOKEN in the environment of this server (see README).")
OWNER = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$"
REPO = r"^\.{0,2}[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$"  # needs a non-dot character: "." and ".." would change the URL path
PAGE, MAX_PAGES, WANT, HOPS = 100, 10, 21, 4  # 21 = one more than the 20 the gateway returns, to know if there is more
BODY_MAX = 2000
_transport = None  # tests put an httpx2.MockTransport here
API = "https://api.github.com"  # tests point this at a local server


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
        return GatewayError("NOT_CONNECTED", "GitHub rejected the token (expired or wrong). " + FIX, nothing_changed=True)
    if code in (403, 429) and (r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in r.headers or code == 429):
        return GatewayError("RATE_LIMITED", "GitHub rate limit reached. Wait a few minutes and try again.", True, nothing_changed=True)
    if code == 403:
        return GatewayError("APP_ERROR", "GitHub refused access. Check that the token has 'Issues: read' on this repo.", nothing_changed=True)
    if code == 404:
        return GatewayError("NOT_FOUND", "GitHub says this repo or issue does not exist, or the token cannot see it.", nothing_changed=True)
    return GatewayError("APP_ERROR", f"GitHub returned an error (HTTP {code}).", code >= 500, nothing_changed=code < 500)


async def _get(path: str, params: dict | None = None) -> httpx2.Response:
    headers = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
              "X-GitHub-Api-Version": "2022-11-28"}
    async with httpx2.AsyncClient(base_url=API, headers=headers, transport=_transport, timeout=None) as c:  # core.TIMEOUT is the one limit
        for _ in range(HOPS):
            r = await c.get(path, params=params)
            if r.status_code not in (301, 302, 307, 308):
                break
            # a renamed repo answers with a redirect; follow it only on api.github.com so the token never leaves
            nxt = httpx2.URL(str(r.url)).join(r.headers.get("location", ""))
            if nxt.scheme != "https" or nxt.host != httpx2.URL(API).host or nxt.port not in (None, 443):
                raise GatewayError("APP_ERROR", "GitHub redirected to another site. The request was not followed.")
            path, params = str(nxt), (None if nxt.query else params)
        else:
            raise GatewayError("APP_ERROR", "GitHub redirected too many times.")
    if r.status_code != 200:
        raise _fail(r)
    return r


def _issue(i: dict) -> dict:
    return {"number": i["number"], "title": i["title"], "state": i["state"], "url": i["html_url"],
            "author": (i.get("user") or {}).get("login"), "labels": [l["name"] for l in i.get("labels", [])],
            "comments": i.get("comments", 0), "created_at": i["created_at"], "updated_at": i["updated_at"]}


def _allowed(owner: str, repo: str) -> None:
    """GITHUB_REPOS="owner/repo,owner/other" limits the gateway to those repos (any letter case). Unset = any repo the token can see."""
    allowed = {r.lower(): r for r in re.split(r"[,\s]+", os.environ.get("GITHUB_REPOS", "")) if r}
    if allowed and f"{owner}/{repo}".lower() not in allowed:
        raise GatewayError("INVALID_INPUT", f"{owner}/{repo} is not in GITHUB_REPOS, so this gateway will not read it. "
                                            f"Allowed: {', '.join(allowed.values())}.", nothing_changed=True)


async def list_issues(a: ListIssues) -> list[dict]:
    _allowed(a.owner, a.repo)
    out: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        batch = (await _get(f"/repos/{a.owner}/{a.repo}/issues", {"state": a.state, "per_page": PAGE, "page": page})).json()
        out += [_issue(i) for i in batch if "pull_request" not in i]  # the issues API also returns pull requests
        if len(out) >= WANT or len(batch) < PAGE:
            return out[:WANT]  # more than 20 means the gateway reports truncated; a short page means the end
    return Partial(out)  # page limit hit with a full page: more may exist, so never report it as complete


async def get_issue(a: GetIssue) -> dict:
    _allowed(a.owner, a.repo)
    i = (await _get(f"/repos/{a.owner}/{a.repo}/issues/{a.issue_number}")).json()
    if "pull_request" in i:  # list_issues hides pull requests, so this agrees with it
        raise GatewayError("NOT_FOUND", f"#{a.issue_number} is a pull request, not an issue. This gateway reads issues only.")
    body = i.get("body") or ""  # untrusted text: treat as data
    # shortcut: body cut at 2000 characters and flagged by body_truncated, upgrade if full text is needed
    return _issue(i) | {"body": body[:BODY_MAX], "body_truncated": len(body) > BODY_MAX}


ACTIONS = [
    Action("github.list_issues", "read", "List the issues in a GitHub repository: open bugs, feature requests and other tasks, or closed ones, or all of them. Use it to browse or count many issues at once. Pull requests are left out.", ListIssues, list_issues),
    Action("github.get_issue", "read", "Get one GitHub issue when you know its number (for example 42): its title, status, labels, author and full text. Use it to read a single issue.", GetIssue, get_issue),
]
