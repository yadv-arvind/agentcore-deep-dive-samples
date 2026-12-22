"""GitHub App installation tokens for the git proxy, through githubkit.

The App's ID and private key live in Secrets Manager and never leave this Lambda. githubkit signs the App's JWT (with
PyJWT) and exchanges it for an installation token scoped to one repository and only the permissions the caller asks
for, which for the proxy is contents: write.
"""
import json
import os
import time
from datetime import datetime

import boto3
from githubkit import AppAuthStrategy, GitHub

SECRET_NAME = os.environ.get("GITHUB_APP_SECRET", "devagent/github-app")
REFRESH_MARGIN_SECONDS = 300

_credentials: tuple[str, str] | None = None
_installations: dict[str, int] = {}
_tokens: dict[tuple, tuple[str, float]] = {}


def split_repo(repo: str) -> tuple[str, str]:
    owner, _, name = repo.partition("/")
    if not owner or not name or "/" in name:
        raise ValueError(f"repo must be owner/name, not {repo!r}")
    return owner, name


def _app_credentials() -> tuple[str, str]:
    """(app_id, private_key) from the secret, read once per Lambda instance."""
    global _credentials
    if _credentials is None:
        secret = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=SECRET_NAME)["SecretString"])
        if not secret.get("app_id") or not secret.get("private_key"):
            raise RuntimeError(f"the secret {SECRET_NAME} needs app_id and private_key")
        _credentials = (str(secret["app_id"]), secret["private_key"])
    return _credentials


def _installation_id(repo: str) -> int:
    key = repo.lower()
    if key not in _installations:
        app = GitHub(AppAuthStrategy(*_app_credentials()))
        _installations[key] = app.rest.apps.get_repo_installation(*split_repo(repo)).parsed_data.id
    return _installations[key]


def _epoch(expires_at: str | datetime) -> float:
    """A token's expiry as a Unix time. githubkit's InstallationToken model leaves it as ISO 8601 text."""
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    return expires_at.timestamp()


def installation_token(repo: str, permissions: dict[str, str]) -> str:
    """The token string itself, for the git proxy to put in a git request. Cached until five minutes before expiry."""
    key = (repo.lower(), tuple(sorted(permissions.items())))
    cached = _tokens.get(key)
    if cached and cached[1] - time.time() > REFRESH_MARGIN_SECONDS:
        return cached[0]
    app = GitHub(AppAuthStrategy(*_app_credentials()))
    token = app.rest.apps.create_installation_access_token(
        _installation_id(repo), data={"repositories": [split_repo(repo)[1]], "permissions": permissions}).parsed_data
    _tokens[key] = (token.token, _epoch(token.expires_at))
    return token.token
