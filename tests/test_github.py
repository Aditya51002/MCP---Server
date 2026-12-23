import httpx2
import pytest

import core
from connectors import github
from core import GatewayError

pytestmark = pytest.mark.anyio
seen = []


def issue(n, pr=False, **kw):
    d = {"number": n, "title": f"t{n}", "state": "open", "html_url": f"https://github.com/o/r/issues/{n}",
         "user": {"login": "bob"}, "labels": [{"name": "bug"}], "comments": 2,
         "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z", "body": "hi"}
    if pr:
        d["pull_request"] = {}
    return d | kw


def serve(monkeypatch, handler):
    seen.clear()

    def h(req):
        seen.append(req)
        return handler(req)
    monkeypatch.setattr(github, "_transport", httpx2.MockTransport(h))


@pytest.fixture(autouse=True)
def connected(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_FAKE")
    core.register("github", github.ACTIONS, github.status, github.FIX)


async def list_(**kw):
    return await core.run_action("read", "github.list_issues", {"owner": "o", "repo": "r"} | kw)


async def test_list_drops_pull_requests(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[issue(1), issue(2, pr=True), issue(3)]))
    r = await list_()
    assert [i["number"] for i in r["data"]] == [1, 3] and r["truncated"] is False
    assert r["data"][0] == {"number": 1, "title": "t1", "state": "open", "url": "https://github.com/o/r/issues/1",
                            "author": "bob", "labels": ["bug"], "comments": 2,
                            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z"}
    assert seen[0].headers["authorization"] == "Bearer ghp_FAKE" and seen[0].url.params["state"] == "open"


async def test_truncated_is_right_after_dropping_pull_requests(monkeypatch):
    # 100 raw items, half pull requests: 50 issues on page 1 -> more than 20 -> truncated
    page = [issue(n, pr=n % 2 == 0) for n in range(1, 101)]
    serve(monkeypatch, lambda req: httpx2.Response(200, json=page))
    r = await list_()
    assert len(r["data"]) == 20 and r["truncated"] is True and len(seen) == 1
    # 25 raw items, 6 of them pull requests -> 19 issues -> not truncated
    page = [issue(n, pr=n <= 6) for n in range(1, 26)]
    serve(monkeypatch, lambda req: httpx2.Response(200, json=page))
    r = await list_()
    assert len(r["data"]) == 19 and r["truncated"] is False


async def test_list_reads_next_page_when_first_is_mostly_pull_requests(monkeypatch):
    def h(req):
        p = int(req.url.params["page"])
        return httpx2.Response(200, json=[issue(p * 1000 + n, pr=n > 5) for n in range(100)] if p < 3 else [issue(9999)])
    serve(monkeypatch, h)
    r = await list_()
    assert len(r["data"]) == 13 and r["truncated"] is False and len(seen) == 3


async def test_get_issue(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=issue(7, body="x" * 5000)))
    r = await core.run_action("read", "github.get_issue", {"owner": "o", "repo": "r", "issue_number": 7})
    assert r["data"]["number"] == 7 and len(r["data"]["body"]) == 2000 and r["data"]["body_truncated"] is True
    assert seen[0].url.path == "/repos/o/r/issues/7"
    serve(monkeypatch, lambda req: httpx2.Response(200, json=issue(8, pr=True)))
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", "github.get_issue", {"owner": "o", "repo": "r", "issue_number": 8})
    assert e.value.code == "NOT_FOUND" and "pull request" in e.value.message


async def test_body_flag_is_false_when_text_fits(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=issue(7, body="x" * 2000)))
    r = await core.run_action("read", "github.get_issue", {"owner": "o", "repo": "r", "issue_number": 7})
    assert len(r["data"]["body"]) == 2000 and r["data"]["body_truncated"] is False


async def test_page_limit_with_more_pages_is_reported_truncated(monkeypatch):
    # every page is full (1 issue + 99 pull requests): after 10 pages we have 10 issues but cannot know the end
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[issue(1)] + [issue(n, pr=True) for n in range(2, 101)]))
    r = await list_()
    assert len(seen) == 10 and len(r["data"]) == 10 and r["truncated"] is True


async def test_renamed_repo_redirect_is_followed_on_github_with_token(monkeypatch):
    def h(req):
        if req.url.path == "/repos/o/old/issues":
            return httpx2.Response(301, headers={"location": "https://api.github.com/repositories/9/issues?state=open&per_page=100&page=1"})
        return httpx2.Response(200, json=[issue(1)])
    serve(monkeypatch, h)
    r = await list_(repo="old")
    assert [i["number"] for i in r["data"]] == [1] and [q.url.path for q in seen] == ["/repos/o/old/issues", "/repositories/9/issues"]
    assert all(q.headers["authorization"] == "Bearer ghp_FAKE" for q in seen)


@pytest.mark.parametrize("target", [
    "https://evil.example/steal", "http://api.github.com/x", "https://api.github.com.evil.example/x",
    "https://api.github.com@evil.example/x", "https://api.github.com:8443/x"])
async def test_redirect_elsewhere_is_never_followed(monkeypatch, target):
    serve(monkeypatch, lambda req: httpx2.Response(302, headers={"location": target}))
    with pytest.raises(GatewayError) as e:
        await list_()
    assert e.value.code == "APP_ERROR" and len(seen) == 1 and "evil" not in e.value.message


async def test_redirect_loop_stops(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(301, headers={"location": "https://api.github.com/loop"}))
    with pytest.raises(GatewayError) as e:
        await list_()
    assert e.value.code == "APP_ERROR" and len(seen) == 4


@pytest.mark.parametrize("bad", [{"owner": "o/../x"}, {"repo": ".."}, {"repo": "r/issues"}, {"repo": "r?x=1"}, {"owner": "-a"}, {"state": "nope"}])
async def test_input_cannot_change_the_url(monkeypatch, bad):
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[]))
    with pytest.raises(GatewayError) as e:
        await list_(**bad)
    assert e.value.code == "INVALID_INPUT" and seen == []


@pytest.mark.parametrize("resp,code,retryable", [
    (httpx2.Response(404, json={"message": "Not Found SECRETREPLY"}), "NOT_FOUND", False),
    (httpx2.Response(401), "NOT_CONNECTED", False),
    (httpx2.Response(403, headers={"x-ratelimit-remaining": "0"}), "RATE_LIMITED", True),
    (httpx2.Response(429), "RATE_LIMITED", True),
    (httpx2.Response(403, json={"message": "Resource not accessible"}), "APP_ERROR", False),
])
async def test_error_mapping(monkeypatch, resp, code, retryable):
    serve(monkeypatch, lambda req: resp)
    with pytest.raises(GatewayError) as e:
        await list_()
    assert e.value.code == code and e.value.retryable is retryable
    assert "SECRETREPLY" not in e.value.message and "ghp_" not in e.value.message and len(seen) == 1


async def test_server_error_is_retried_once(monkeypatch):
    serve(monkeypatch, lambda req: httpx2.Response(502))
    with pytest.raises(GatewayError) as e:
        await list_()
    assert e.value.code == "APP_ERROR" and e.value.retryable and len(seen) == 2


async def test_missing_token_is_not_connected_and_makes_no_call(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN")
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[]))
    with pytest.raises(GatewayError) as e:
        await list_()
    assert e.value.code == "NOT_CONNECTED" and "GITHUB_TOKEN" in e.value.message and seen == []
    assert core.connections()[0]["status"] == "not_connected"


@pytest.mark.parametrize("action,inp", [("github.list_issues", {}), ("github.get_issue", {"issue_number": 1})])
@pytest.mark.parametrize("other", [{"owner": "someone-else", "repo": "r"}, {"owner": "Aditya51002", "repo": "other-repo"}, {"owner": "Aditya5100", "repo": "MCP---Server"}])
async def test_github_repos_refuses_other_repos_before_any_call(monkeypatch, action, inp, other):
    monkeypatch.setenv("GITHUB_REPOS", "Aditya51002/MCP---Server")
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[issue(1)]))
    with pytest.raises(GatewayError) as e:
        await core.run_action("read", action, other | inp)
    assert e.value.code == "INVALID_INPUT" and "GITHUB_REPOS" in e.value.message and "Aditya51002/MCP---Server" in e.value.message
    assert seen == []  # nothing was sent to GitHub


async def test_github_repos_ignores_letter_case_and_accepts_a_list(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOS", " Aditya51002/MCP---Server , Org/Other\nOrg/Third")
    serve(monkeypatch, lambda req: httpx2.Response(200, json=issue(1) if req.url.path.endswith("/1") else [issue(1)]))
    for owner, repo in (("aditya51002", "mcp---server"), ("ADITYA51002", "MCP---SERVER"), ("org", "OTHER"), ("Org", "third")):
        r = await core.run_action("read", "github.list_issues", {"owner": owner, "repo": repo})
        assert r["data"][0]["number"] == 1
    assert len(seen) == 4


@pytest.mark.parametrize("value", [None, "", "  "])
async def test_without_github_repos_any_repo_is_allowed(monkeypatch, value):
    monkeypatch.delenv("GITHUB_REPOS", raising=False) if value is None else monkeypatch.setenv("GITHUB_REPOS", value)
    serve(monkeypatch, lambda req: httpx2.Response(200, json=[issue(1)]))
    assert (await list_(owner="anyone", repo="anything"))["data"][0]["number"] == 1
