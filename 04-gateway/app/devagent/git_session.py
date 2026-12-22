"""A job's access to git: the job credential, and the git package the sandbox installs.

The job credential is a random string that only the git proxy understands. Its SHA-256 goes into the job credential
table with the repository, the one branch the job may push to and an expiry; the string itself goes only to the
sandbox, one git command at a time. revoke() deletes the row, so the credential stops working when the job ends even
if the expiry has not passed. A leaked credential can only reach the proxy, and only from the sandbox's VPC.
"""
import hashlib
import re
import secrets
import time
import urllib.request

import boto3

from settings import settings

_package: bytes | None = None                       # cached for the life of this microVM


class GitSetupError(RuntimeError):
    """The git package or the job credential could not be prepared."""


def git_package() -> bytes:
    """The pinned git-core package, downloaded once and checked against git.package_sha256 in resources.yaml."""
    global _package
    if _package is None:
        cfg = settings.git
        try:
            with urllib.request.urlopen(cfg.package_url, timeout=60) as resp:
                data = resp.read()
        except OSError as exc:
            raise GitSetupError(f"could not download git from {cfg.package_url}: {exc}") from exc
        digest = hashlib.sha256(data).hexdigest()
        if digest != cfg.package_sha256:
            raise GitSetupError(f"the git package's SHA-256 is {digest}, not git.package_sha256 {cfg.package_sha256}")
        _package = data
    return _package


def branch_for(job_id: str) -> str:
    """A new branch per job, so a second job in the same session never pushes onto the first one's branch."""
    # The end of the ID, because session IDs written by hand often share their start.
    suffix = re.sub(r"[^A-Za-z0-9_-]", "-", job_id[-8:])
    return f"{settings.github.branch_prefix}{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{suffix}"


class JobCredential:
    def __init__(self, job_id: str, branch: str, repo: str | None = None):
        if not settings.job_credentials_table:
            raise GitSetupError("JOB_CREDENTIALS_TABLE is not set. The deployed stack sets it.")
        self.job_id, self.branch, self.repo = job_id, branch, repo or settings.github.repo
        self.value = secrets.token_urlsafe(32)
        self.hash = hashlib.sha256(self.value.encode()).hexdigest()
        self.expires_at = int(time.time()) + int(settings.git.credential_ttl_seconds)
        self._table = boto3.client("dynamodb", region_name=settings.region)
        self._table.put_item(TableName=settings.job_credentials_table, Item={
            "credential_hash": {"S": self.hash},
            "repo": {"S": self.repo},
            "branch": {"S": self.branch},
            "job_id": {"S": self.job_id},
            "expires_at": {"N": str(self.expires_at)},
        })

    def revoke(self) -> None:
        """Delete the row, so the proxy refuses the credential from now on. Safe to call more than once."""
        self._table.delete_item(TableName=settings.job_credentials_table, Key={"credential_hash": {"S": self.hash}})
