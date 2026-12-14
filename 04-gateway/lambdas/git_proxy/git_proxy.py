"""The git proxy: the only place a real GitHub credential is used for git.

The sandbox's git talks to this Lambda through a private API Gateway REST API that only the sandbox's VPC endpoint
can reach. Every request carries a job credential in an Authorization header. The proxy:

1. looks up the credential's SHA-256 in the job credential table. Unknown or expired: 401.
2. checks the request is for the job's repository. Anything else: 403.
3. lets fetches and clones through, and lets a push through only if every ref it updates is the job's own branch,
   refs/heads/devagent/<job>, and none is a deletion. Anything else: 403.
4. replaces the job credential with a GitHub App installation token that can only write that one repository's
   contents, and forwards the request to github.com.

API Gateway REST APIs rename a WWW-Authenticate response header, so git never sees a 401 challenge. The harness
therefore sends the credential on every request with http.extraHeader instead of waiting for one.
"""
import base64
import gzip
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

import boto3

import github_app

GITHUB = "https://github.com"
ZERO_SHA = "0" * 40
MAX_RESPONSE_BYTES = 5_500_000        # a Lambda response is capped at 6 MB, and base64 adds a third
PATH = re.compile(r"^/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/"
                  r"(?P<op>info/refs|git-upload-pack|git-receive-pack)$")
SERVICES = {"git-upload-pack", "git-receive-pack"}
FORWARD_HEADERS = ("content-type", "accept", "git-protocol", "content-encoding")
CONTENTS_WRITE = {"contents": "write"}

_table = None


def _response(status: int, message: str = "", body: bytes | None = None, content_type: str = "text/plain") -> dict:
    payload = body if body is not None else (message + "\n").encode()
    return {"statusCode": status, "headers": {"Content-Type": content_type, "Cache-Control": "no-cache"},
            "isBase64Encoded": True, "body": base64.b64encode(payload).decode()}


def _log(**fields) -> None:
    print(json.dumps({"source": "git_proxy", **fields}))


def credential_from(headers: dict) -> str | None:
    """The job credential from 'Authorization: Bearer <credential>' or Basic auth with the credential as password."""
    value = headers.get("authorization", "")
    scheme, _, rest = value.partition(" ")
    if scheme.lower() == "bearer" and rest.strip():
        return rest.strip()
    if scheme.lower() == "basic":
        try:
            _, _, password = base64.b64decode(rest.strip()).decode().partition(":")
        except ValueError:
            return None
        return password or None
    return None


def hash_credential(credential: str) -> str:
    return hashlib.sha256(credential.encode()).hexdigest()


def _lookup(credential_hash: str) -> dict | None:
    global _table
    if _table is None:
        _table = boto3.client("dynamodb")
    item = _table.get_item(TableName=os.environ["JOB_CREDENTIALS_TABLE"],
                           Key={"credential_hash": {"S": credential_hash}}, ConsistentRead=True).get("Item")
    if not item:
        return None
    return {"repo": item["repo"]["S"], "branch": item["branch"]["S"], "job_id": item["job_id"]["S"],
            "expires_at": int(item["expires_at"]["N"])}


def ref_updates(body: bytes) -> list[tuple[str, str, str]]:
    """(old sha, new sha, ref) for each command at the start of a git-receive-pack request.

    The request is pkt-lines: a 4-hex-digit length that counts itself, then the line. The first command carries the
    client's capabilities after a NUL byte. A flush packet, 0000, ends the commands, and the packfile follows.
    """
    commands, pos = [], 0
    while pos + 4 <= len(body):
        length = int(body[pos:pos + 4], 16)
        if length == 0:
            break
        if length < 4 or pos + length > len(body):
            raise ValueError("malformed pkt-line in the push request")
        line = body[pos + 4:pos + length].split(b"\0", 1)[0].decode().strip()
        pos += length
        if line.startswith("shallow ") or line.startswith("push-cert"):
            continue
        old, new, ref = line.split(" ", 2)
        commands.append((old, new, ref))
    return commands


def check_push(commands: list[tuple[str, str, str]], branch: str) -> str | None:
    """Why this push is refused, or None when every command updates the job's branch without deleting it."""
    if not commands:
        return "the push updates no refs"
    allowed = f"refs/heads/{branch}"
    for _, new, ref in commands:
        if ref != allowed:
            return f"this job may only push to {allowed}, not {ref}"
        if new == ZERO_SHA:
            return f"this job may not delete {ref}"
    return None


def _forward(method: str, url: str, headers: dict, body: bytes | None, token: str) -> tuple[int, str, bytes]:
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    out = {"Authorization": f"Basic {basic}", "User-Agent": "git/2 devagent-git-proxy"}
    out.update({name: headers[name] for name in FORWARD_HEADERS if headers.get(name)})
    req = urllib.request.Request(url, data=body if method == "POST" else None, method=method, headers=out)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.status, resp.headers.get("Content-Type", "application/octet-stream"), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", "text/plain") if exc.headers else "text/plain", exc.read()


def handler(event, context):
    started = time.time()
    method = event.get("httpMethod", "")
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    query = event.get("queryStringParameters") or {}
    raw = event.get("body") or ""
    body = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()

    match = PATH.match(event.get("path", ""))
    service = query.get("service") if match and match["op"] == "info/refs" else (match["op"] if match else None)
    if (not match or service not in SERVICES
            or (match["op"] == "info/refs" and method != "GET")
            or (match["op"] != "info/refs" and method != "POST")):
        return _response(404, "not a git smart HTTP endpoint")

    credential = credential_from(headers)
    if not credential:
        return _response(401, "missing job credential")
    job = _lookup(hash_credential(credential))
    if job is None or job["expires_at"] < time.time():
        _log(result="denied", reason="unknown or expired credential", op=match["op"])
        return _response(401, "unknown or expired job credential")

    repo = f"{match['owner']}/{match['name']}"
    if repo.lower() != job["repo"].lower():
        _log(job=job["job_id"], result="denied", reason="wrong repo", repo=repo)
        return _response(403, f"this job may only use {job['repo']}")

    refs = []
    if match["op"] == "git-receive-pack":
        try:
            plain = gzip.decompress(body) if headers.get("content-encoding") == "gzip" else body
            commands = ref_updates(plain)
        except (ValueError, OSError) as exc:
            return _response(400, f"could not read the push request: {exc}")
        refs = [ref for _, _, ref in commands]
        refusal = check_push(commands, job["branch"])
        if refusal:
            _log(job=job["job_id"], result="denied", reason=refusal, refs=refs)
            return _response(403, refusal)

    url = f"{GITHUB}/{job['repo']}.git/{match['op']}" + (f"?service={service}" if match["op"] == "info/refs" else "")
    status, content_type, payload = _forward(method, url, headers, body, github_app.installation_token(job["repo"], CONTENTS_WRITE))
    _log(job=job["job_id"], result="forwarded", op=match["op"], service=service, refs=refs, status=status,
         bytes=len(payload), ms=int((time.time() - started) * 1000))
    if len(payload) > MAX_RESPONSE_BYTES:
        return _response(502, "the response from GitHub is too large for this proxy's Lambda; see the README")
    return _response(status, body=payload, content_type=content_type)
