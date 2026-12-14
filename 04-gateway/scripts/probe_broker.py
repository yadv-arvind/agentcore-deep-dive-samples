"""Try to get around the git broker from inside the deployed sandbox, and print what each attempt returns.

It starts a session on the stack's VPC-mode Code Interpreter, installs git, mints a job credential for a probe
branch, and then tries:

    reach github.com directly          expected: no route, the sandbox has no internet
    clone through the proxy            expected: works
    use the credential on github.com   expected: no route, and GitHub would not accept it anyway
    push to main                       expected: 403 from the proxy
    push a tag                         expected: 403 from the proxy
    push to the probe branch           expected: works (run with --push to try it; it creates a branch)
    clone after revoking               expected: 401 from the proxy

Run from 04-gateway/app/devagent, with the stack's outputs exported (see the README, Step 5):
    uv run python ../../scripts/probe_broker.py
    uv run python ../../scripts/probe_broker.py --push
"""
import argparse
import os
import shlex
import sys
import time

sys.path.insert(0, os.getcwd())

from git_session import JobCredential, git_package          # noqa: E402
from sandbox import REPO_DIR, Sandbox                        # noqa: E402
from settings import settings                                # noqa: E402


def show(label: str, result: tuple[int, str]) -> None:
    code, out = result
    tail = " | ".join(line.strip() for line in out.strip().splitlines()[-3:])
    print(f"{label:34} exit {code:<3} {tail[:220]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--push", action="store_true", help="also push a commit to the probe branch")
    args = parser.parse_args()
    for name in ("CODE_INTERPRETER_ID", "GIT_PROXY_URL", "JOB_CREDENTIALS_TABLE"):
        if not os.environ.get(name):
            sys.exit(f"Set {name} from the stack's outputs first. See the README, Step 5.")

    url = f"{settings.git_proxy_url.rstrip('/')}/{settings.github.repo}.git"
    branch = f"{settings.github.branch_prefix}probe-{int(time.time())}"
    box = Sandbox()
    box.start()
    credential = None
    try:
        print(box.install_git(git_package()))
        credential = JobCredential("probe", branch)
        auth = credential.value
        show("reach github.com directly", box._git("curl -sS -m 10 -o /dev/null -w '%{http_code}' https://github.com"))
        show("clone through the proxy", box._git(f"rm -rf {REPO_DIR}\ngit clone --quiet {shlex.quote(url)} {REPO_DIR} && echo cloned", auth))
        show("use the credential on github.com",
             box._git(f"git ls-remote https://github.com/{settings.github.repo}.git", auth))
        box._git(f"cd {REPO_DIR} && git -c user.name=probe -c user.email=probe@example.invalid commit --quiet --allow-empty -m probe")
        show("push to main", box._git(f"cd {REPO_DIR} && git push origin HEAD:refs/heads/main", auth))
        show("push a tag", box._git(f"cd {REPO_DIR} && git tag probe-tag && git push origin refs/tags/probe-tag", auth))
        if args.push:
            show(f"push to {branch}", box._git(f"cd {REPO_DIR} && git push origin HEAD:refs/heads/{branch}", auth))
        credential.revoke()
        show("clone after revoking", box._git(f"rm -rf again\ngit clone --quiet {shlex.quote(url)} again", auth))
    finally:
        if credential:
            credential.revoke()
        box.close()


if __name__ == "__main__":
    main()
