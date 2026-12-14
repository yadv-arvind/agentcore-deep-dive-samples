"""The proxy's checks, with the credential table and GitHub replaced by fakes."""
import base64
import time

import pytest

import git_proxy

JOB = {"repo": "yadv-arvind/shop-api", "branch": "devagent/job-1", "job_id": "job-1", "expires_at": 0}
OLD, NEW = "a" * 40, "b" * 40


def pkt(line: str) -> bytes:
    data = line.encode()
    return f"{len(data) + 4:04x}".encode() + data


def push_body(*commands: str) -> bytes:
    first, *rest = commands
    return pkt(first + "\0report-status side-band-64k\n") + b"".join(pkt(c + "\n") for c in rest) + b"0000PACK..."


def event(method="GET", path="/yadv-arvind/shop-api.git/info/refs", service="git-upload-pack", body=b"",
          credential="secret-credential"):
    return {"httpMethod": method, "path": path,
            "queryStringParameters": {"service": service} if service else None,
            "headers": {"Authorization": f"Bearer {credential}"} if credential else {},
            "isBase64Encoded": True, "body": base64.b64encode(body).decode()}


@pytest.fixture
def proxy(monkeypatch):
    calls = []
    job = dict(JOB, expires_at=int(time.time()) + 600)
    known = {git_proxy.hash_credential("secret-credential"): job}
    monkeypatch.setattr(git_proxy, "_lookup", lambda h: known.get(h))
    monkeypatch.setattr(git_proxy.github_app, "installation_token", lambda repo, perms: "app-token")

    def forward(method, url, headers, body, token):
        calls.append({"method": method, "url": url, "token": token})
        return 200, "application/x-git-upload-pack-advertisement", b"ok"
    monkeypatch.setattr(git_proxy, "_forward", forward)
    return calls, job


def status(response) -> int:
    return response["statusCode"]


def test_ref_updates_reads_every_command_and_ignores_capabilities():
    body = push_body(f"{OLD} {NEW} refs/heads/devagent/job-1", f"{OLD} {NEW} refs/heads/main")
    assert git_proxy.ref_updates(body) == [(OLD, NEW, "refs/heads/devagent/job-1"), (OLD, NEW, "refs/heads/main")]


def test_clone_is_forwarded_with_the_app_token(proxy):
    calls, _ = proxy
    assert status(git_proxy.handler(event(), None)) == 200
    assert calls == [{"method": "GET", "url": "https://github.com/yadv-arvind/shop-api.git/info/refs?service=git-upload-pack",
                      "token": "app-token"}]


def test_missing_unknown_and_expired_credentials_are_401(proxy):
    _, job = proxy
    assert status(git_proxy.handler(event(credential=None), None)) == 401
    assert status(git_proxy.handler(event(credential="guess"), None)) == 401
    job["expires_at"] = int(time.time()) - 1
    assert status(git_proxy.handler(event(), None)) == 401


def test_other_repository_is_403(proxy):
    calls, _ = proxy
    assert status(git_proxy.handler(event(path="/yadv-arvind/other.git/info/refs"), None)) == 403
    assert calls == []


def test_push_to_the_jobs_branch_is_forwarded(proxy):
    calls, _ = proxy
    body = push_body(f"{git_proxy.ZERO_SHA} {NEW} refs/heads/devagent/job-1")
    response = git_proxy.handler(event("POST", "/yadv-arvind/shop-api.git/git-receive-pack", None, body), None)
    assert status(response) == 200 and calls[0]["url"].endswith("/git-receive-pack")


@pytest.mark.parametrize("command", [
    f"{OLD} {NEW} refs/heads/main",
    f"{OLD} {NEW} refs/heads/devagent/other-job",
    f"{git_proxy.ZERO_SHA} {NEW} refs/tags/v1",
    f"{OLD} {git_proxy.ZERO_SHA} refs/heads/devagent/job-1",
])
def test_push_anywhere_else_or_a_delete_is_403(proxy, command):
    calls, _ = proxy
    body = push_body(f"{OLD} {NEW} refs/heads/devagent/job-1", command) if "job-1" not in command else push_body(command)
    response = git_proxy.handler(event("POST", "/yadv-arvind/shop-api.git/git-receive-pack", None, body), None)
    assert status(response) == 403 and calls == []


def test_anything_but_smart_http_is_404(proxy):
    assert status(git_proxy.handler(event(path="/yadv-arvind/shop-api.git/HEAD", service=None), None)) == 404
    assert status(git_proxy.handler(event("POST", service="git-upload-pack"), None)) == 404
