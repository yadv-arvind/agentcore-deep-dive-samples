"""The job's workspace: an AgentCore Code Interpreter session that holds the repo and runs its tests.

The Runtime container, which holds the agent's credentials, never has a working copy. The repository is cloned
into the sandbox through the git proxy, and from then on every read, write and test run goes through this session.
Model-written code, and the files the model chooses to write, stay in the sandbox.

The deployed sandbox runs in VPC mode with no route to the internet: the git proxy's private endpoint is the only
thing it can reach. It has no git and no root, so install_git() unpacks Amazon Linux's git-core package, which the
harness downloads and uploads, into a directory of its own.

One Sandbox per job. The session keeps its filesystem and installed packages between calls, and close()
stops it, because an idle session still bills.
"""
import base64
import hashlib
import importlib.util
import json
import re
import shlex
from pathlib import Path, PurePosixPath

from botocore.exceptions import ReadTimeoutError
from bedrock_agentcore.tools.code_interpreter_client import CodeInterpreter

from settings import settings

REPO_DIR = "repo"                     # the repository, relative to the sandbox's working directory
VENDOR_DIR = "vendor"                 # pytest and its pure-Python dependencies, uploaded at start, outside the repo
PYTHONPATH = f'export PYTHONPATH="$PWD/{VENDOR_DIR}"'     # put before any command that runs pytest
MAX_UPLOAD_CHARS = 400_000            # per writeFiles call
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}
SKIP_SUFFIXES = {".pyc", ".so"}
EXIT_MARKER = re.compile(r"^\[exit code (\d+)\]\s*$", re.MULTILINE)
GIT_DIR = "tools/git"                 # git-core unpacked here, outside the repo
GIT_PACKAGE_PARTS = "tools/git-core.rpm.b64"
GIT_ENV = (f'export PATH="$PWD/{GIT_DIR}/usr/bin:$PATH" GIT_EXEC_PATH="$PWD/{GIT_DIR}/usr/libexec/git-core" '
           f'GIT_TEMPLATE_DIR="$PWD/{GIT_DIR}/usr/share/git-core/templates" GIT_PAGER=cat GIT_TERMINAL_PROMPT=0 '
           'GIT_CONFIG_NOSYSTEM=1')
# Settings for every git command, passed with git's GIT_CONFIG_COUNT/KEY/VALUE environment variables so nothing is
# written to a config file. 5 MB of postBuffer keeps a push in one request with a Content-Length.
GIT_CONFIG = {"http.postBuffer": "5242880", "credential.helper": ""}


def git_config_env(config: dict[str, str]) -> str:
    """A shell line that exports config as GIT_CONFIG_COUNT, GIT_CONFIG_KEY_<n> and GIT_CONFIG_VALUE_<n>."""
    parts = [f"GIT_CONFIG_COUNT={len(config)}"]
    for i, (key, value) in enumerate(config.items()):
        parts += [f"GIT_CONFIG_KEY_{i}={shlex.quote(key)}", f"GIT_CONFIG_VALUE_{i}={shlex.quote(value)}"]
    return "export " + " ".join(parts)

# Runs inside the sandbox: unpacks a newc cpio archive, which is what rpm2cpio writes. The sandbox has no cpio.
CPIO_SCRIPT = """
import os, sys
data, i, dest = open(sys.argv[1], "rb").read(), 0, sys.argv[2]
while True:
    head = data[i:i + 110]
    mode, size, namesize = int(head[14:22], 16), int(head[54:62], 16), int(head[94:102], 16)
    name = data[i + 110:i + 110 + namesize - 1].decode()
    i = (i + 110 + namesize + 3) & ~3
    body, i = data[i:i + size], (i + size + 3) & ~3
    if name == "TRAILER!!!":
        break
    path = os.path.join(dest, name.lstrip("./"))
    kind = mode & 0o170000
    if kind == 0o040000:
        os.makedirs(path, exist_ok=True)
        continue
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if kind == 0o120000:
        os.path.lexists(path) or os.symlink(body.decode(), path)
    else:
        with open(path, "wb") as f:
            f.write(body)
        os.chmod(path, mode & 0o777)
"""

# Runs inside the sandbox: lists the repo's files, or dumps them all as JSON, in one round trip.
TREE_SCRIPT = f"""
import json, os, sys
skip, out = {sorted(SKIP_DIRS)!r}, {{}}
for root, dirs, names in os.walk({REPO_DIR!r}):
    dirs[:] = sorted(d for d in dirs if d not in skip)
    for name in sorted(names):
        if name.endswith({tuple(sorted(SKIP_SUFFIXES))!r}) or name == ".DS_Store":
            continue
        path = os.path.join(root, name)
        rel = os.path.relpath(path, {REPO_DIR!r}).replace(os.sep, "/")
        try:
            with open(path, encoding="utf-8", newline="") as f:
                out[rel] = f.read() if sys.argv[1] == "dump" else None
        except (UnicodeDecodeError, OSError):
            pass
print(json.dumps(out if sys.argv[1] == "dump" else sorted(out)))
"""


# pytest imports a few pygments names at start-up. They are only used to colour output, and the sample runs
# pytest with --color=no, so these stubs stand in for the real package, which is large.
PYGMENTS_STUBS = {
    "pygments/__init__.py": (
        "from pygments import util\n\n\ndef highlight(*args, **kwargs):\n"
        "    raise RuntimeError('pygments is a stub in this sandbox: run pytest with --color=no')\n"
    ),
    "pygments/util.py": "class ClassNotFound(Exception):\n    pass\n\n\nclass OptionError(Exception):\n    pass\n",
    "pygments/lexer.py": "class Lexer:\n    pass\n",
    "pygments/lexers/__init__.py": "",
    "pygments/lexers/diff.py": "from pygments.lexer import Lexer\n\n\nclass DiffLexer(Lexer):\n    pass\n",
    "pygments/lexers/python.py": "from pygments.lexer import Lexer\n\n\nclass PythonLexer(Lexer):\n    pass\n",
    "pygments/formatters/__init__.py": "",
    "pygments/formatters/terminal.py": "class TerminalFormatter:\n    pass\n",
}


class SandboxError(RuntimeError):
    """The sandbox could not start, was missing something, or answered in a way this code does not expect."""


def clean_path(path: str) -> str:
    """A path inside the repository, as a relative POSIX path. Raises SandboxError for anything that escapes it."""
    posix = PurePosixPath(str(path).strip().replace("\\", "/"))
    if posix.is_absolute() or ".." in posix.parts or posix.as_posix() == ".":
        raise SandboxError(f"{path!r} is not a path inside the repository. Use a relative path such as app/main.py.")
    return posix.as_posix()


def vendored_files(modules: list[str]) -> dict[str, str]:
    """The .py files of modules installed in this container, keyed by path relative to site-packages."""
    files = {}
    for name in modules:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            raise SandboxError(f"{name} is not installed in this container, so it cannot be uploaded to the sandbox")
        if spec.submodule_search_locations:                       # a package: take every .py file under it
            root = Path(next(iter(spec.submodule_search_locations)))
            for path in sorted(root.rglob("*.py")):
                files[path.relative_to(root.parent).as_posix()] = path.read_text(encoding="utf-8")
        else:                                                     # a single-file module such as py.py
            files[Path(spec.origin).name] = Path(spec.origin).read_text(encoding="utf-8")
    return files


def _read_response(response: dict) -> tuple[bool, str]:
    """(is_error, text) from an invoke_code_interpreter response, which is a stream of result events."""
    is_error, texts = False, []
    for event in response.get("stream", []):
        result = event.get("result")
        if not result:
            continue
        is_error = is_error or bool(result.get("isError"))
        structured = result.get("structuredContent") or {}
        parts = [str(structured[key]) for key in ("stdout", "stderr") if structured.get(key)]
        if not parts:
            parts = [str(block.get("text", "")) for block in result.get("content") or [] if isinstance(block, dict)]
        texts.append("\n".join(part for part in parts if part))
    return is_error, "".join(texts)


class Sandbox:
    def __init__(self, emit=None):
        self.emit = emit or (lambda name, **fields: None)
        self.client: CodeInterpreter | None = None
        self.session_id: str | None = None

    # -- lifecycle ---------------------------------------------------------------------------------------

    def start(self) -> None:
        cfg = settings.code_interpreter
        self.client = CodeInterpreter(settings.region)
        try:
            self.session_id = self.client.start(identifier=cfg.identifier, session_timeout_seconds=cfg.session_timeout_seconds)
        except Exception as exc:
            self.client = None
            raise SandboxError(f"could not start a Code Interpreter session ({cfg.identifier}): {exc}") from exc
        self._upload_vendor()
        self._ensure_packages()
        self._shell(f"rm -rf {REPO_DIR} && mkdir {REPO_DIR}")
        _, python_version = self._shell(f"{cfg.python} --version")
        code, pytest_version = self._shell(f"{PYTHONPATH}\n{cfg.python} -m pytest --version")
        if code != 0:
            raise SandboxError(f"the pytest uploaded to the sandbox does not run: {pytest_version[-400:]}")
        self.emit("sandbox_started", session_id=self.session_id, identifier=cfg.identifier,
                  python=python_version.strip(), pytest=pytest_version.strip())

    def close(self) -> None:
        """Stop the session. Safe to call more than once, and never raises."""
        if self.client is None:
            return
        client, session_id, self.client = self.client, self.session_id, None
        try:
            client.stop()
        except Exception as exc:
            self.emit("sandbox_stop_failed", session_id=session_id, error=f"{type(exc).__name__}: {exc}")
        else:
            self.emit("sandbox_stopped", session_id=session_id)

    # -- low level ---------------------------------------------------------------------------------------

    def _invoke(self, method: str, arguments: dict) -> str:
        if self.client is None:
            raise SandboxError("the sandbox session is not running")
        is_error, text = _read_response(self.client.invoke(method, arguments))
        if is_error:
            raise SandboxError(f"{method} failed: {text[-1000:]}")
        return text

    def _shell(self, script: str, raw: bool = False) -> tuple[int, str]:
        """Run a shell script in the sandbox. Returns (exit code, output).

        stderr is merged into stdout, and the script prints its exit code as a marker on the last line, so the
        result does not depend on how the service reports exit codes. With raw=True the output is returned
        exactly as printed, which file contents need. Otherwise it is stripped.
        """
        wrapped = f"exec 2>&1\n{script}\nprintf '\\n[exit code %s]\\n' \"$?\""
        text = self._invoke("executeCommand", {"command": f"bash -c {shlex.quote(wrapped)}"})
        matches = list(EXIT_MARKER.finditer(text))
        if not matches:
            raise SandboxError(f"the sandbox gave no exit code for `{script[:80]}`. Output: {text[-500:]}")
        marker = matches[-1]
        before = text[: marker.start()]
        before = before[:-1] if before.endswith("\n") else before          # the newline the marker line added
        return int(marker.group(1)), (before if raw else before.strip())

    def _ensure_packages(self) -> None:
        """Check that the test dependencies are importable. Install the missing ones only if the config allows it."""
        cfg = settings.code_interpreter
        check = (f"{PYTHONPATH}\n{cfg.python} -c \"import importlib.util as u,sys; print(' '.join(m for m in sys.argv[1:] "
                 f"if u.find_spec(m) is None))\" {shlex.join(cfg.packages)}")
        _, missing_out = self._shell(check)
        missing = missing_out.split()
        pip_report = ""
        if missing and cfg.install_missing:
            code, pip_output = self._shell(f"{cfg.python} -m pip install -q {shlex.join(missing)}")
            pip_report = f" pip install exited {code}: {pip_output[-400:] or '(no output)'}"
            _, missing_out = self._shell(check)
            missing = missing_out.split()
        if missing:
            raise SandboxError(
                f"the sandbox is missing {', '.join(missing)}, and it has no way to install them "
                f"(code_interpreter.install_missing is {cfg.install_missing}).{pip_report} Use a custom interpreter with "
                "PUBLIC network mode, or change code_interpreter.packages in resources.yaml. See the README."
            )

    def _write(self, files: dict[str, str], base: str = REPO_DIR) -> None:
        directories = sorted({f"{base}/{PurePosixPath(name).parent.as_posix()}" for name in files})
        self._shell(f"mkdir -p {shlex.join(directories)}")
        batch, size = [], 0                                       # several calls, so none is too large
        for name, text in files.items():
            batch.append({"path": f"{base}/{name}", "text": text})
            size += len(text)
            if size >= MAX_UPLOAD_CHARS:
                self._invoke("writeFiles", {"content": batch})
                batch, size = [], 0
        if batch:
            self._invoke("writeFiles", {"content": batch})

    def _upload_vendor(self) -> None:
        """Copy pytest and its pure-Python dependencies into the sandbox. It has no network, so pip cannot."""
        files = vendored_files(settings.code_interpreter.upload_packages)
        files.update(PYGMENTS_STUBS)
        self._shell(f"rm -rf {VENDOR_DIR} && mkdir {VENDOR_DIR}")
        self._write(files, base=VENDOR_DIR)

    def _tree(self, mode: str):
        code, out = self._shell(f"{settings.code_interpreter.python} -W ignore -c {shlex.quote(TREE_SCRIPT)} {mode}", raw=True)
        try:
            if code != 0:
                raise ValueError(out[-300:])
            return json.loads(out)
        except ValueError as exc:
            raise SandboxError(f"could not read the repository's files from the sandbox: {exc}") from exc

    # -- git ---------------------------------------------------------------------------------------------

    def install_git(self, package: bytes) -> str:
        """Unpack git-core into GIT_DIR from the package bytes, and return `git --version`.

        The package travels as base64 text, because writeFiles takes text, in parts small enough for one call each.
        The sandbox checks the SHA-256 again after decoding, so a corrupted upload fails here and not in git.
        """
        cfg = settings.git
        _, arch = self._shell("uname -m")
        if arch.strip() != cfg.package_arch:
            raise SandboxError(f"the sandbox is {arch.strip()}, but git.package_url in resources.yaml is for {cfg.package_arch}")
        text = base64.b64encode(package).decode()
        step = MAX_UPLOAD_CHARS - 1000
        parts = {f"{i // step:04d}": text[i:i + step] for i in range(0, len(text), step)}
        self._shell(f"rm -rf {GIT_PACKAGE_PARTS} {GIT_DIR} && mkdir -p {GIT_PACKAGE_PARTS} {GIT_DIR}")
        self._write(parts, base=GIT_PACKAGE_PARTS)
        self._write({"cpio_extract.py": CPIO_SCRIPT}, base="tools")
        code, out = self._shell(
            f"set -e\ncat {GIT_PACKAGE_PARTS}/* | base64 -d > tools/git-core.rpm\n"
            f"echo \"{hashlib.sha256(package).hexdigest()}  tools/git-core.rpm\" | sha256sum -c --quiet\n"
            f"rpm2cpio tools/git-core.rpm > tools/git-core.cpio\n"
            f"{settings.code_interpreter.python} tools/cpio_extract.py tools/git-core.cpio {GIT_DIR}\n"
            f"rm -rf {GIT_PACKAGE_PARTS} tools/git-core.rpm tools/git-core.cpio\n"
            f"{GIT_ENV}\ngit --version")
        if code != 0:
            raise SandboxError(f"could not install git in the sandbox: {out[-600:]}")
        return out.strip().splitlines()[-1]

    def _git(self, script: str, credential: str | None = None) -> tuple[int, str]:
        """Run a shell script with the unpacked git on PATH.

        With a credential, every git command in the script sends it as an Authorization header (http.extraHeader).
        Git sends Authorization only after a 401 challenge, and API Gateway REST APIs rename the challenge header, so
        it goes on every request instead. The credential lives in this script's environment only: it is never written
        to the repository's config.
        """
        config = dict(GIT_CONFIG, **({"http.extraHeader": f"Authorization: Bearer {credential}"} if credential else {}))
        return self._shell(f"{GIT_ENV}\n{git_config_env(config)}\n{script}")

    def clone(self, url: str, credential: str) -> str:
        """Clone the repository into REPO_DIR through the git proxy. Returns the commit it checked out."""
        code, out = self._git(f"rm -rf {REPO_DIR}\ngit clone --quiet {shlex.quote(url)} {REPO_DIR}", credential)
        if code != 0:
            raise SandboxError(f"git clone through the proxy failed: {out[-600:]}")
        code, sha = self._git(f"git -C {REPO_DIR} rev-parse HEAD")
        if code != 0:
            raise SandboxError(f"the clone has no commit: {sha[-300:]}")
        return sha.strip()

    def commit_and_push(self, branch: str, message: str, credential: str) -> str | None:
        """Commit everything that changed and push it to refs/heads/<branch>. Returns the commit, or None when
        there was nothing to commit. Pushing the same branch again after a fix is a fast-forward."""
        author = settings.git.author
        name, email = author.split(" <", 1)[0], author.split("<", 1)[1].rstrip(">")
        # No `exit` here: _shell prints the exit code after the script, and exiting early would skip it.
        code, out = self._git(
            f"cd {REPO_DIR} && git add -A\n"
            f"if git diff --cached --quiet; then echo NOTHING_TO_COMMIT; else\n"
            f"git -c user.name={shlex.quote(name)} -c user.email={shlex.quote(email)} commit --quiet -m {shlex.quote(message)} "
            f"&& git push --quiet origin HEAD:refs/heads/{shlex.quote(branch)} "
            f"&& git rev-parse HEAD\nfi", credential)
        if code != 0:
            raise SandboxError(f"git push through the proxy failed: {out[-600:]}")
        if out.strip().endswith("NOTHING_TO_COMMIT"):
            return None
        return out.strip().splitlines()[-1]

    # -- the workspace -----------------------------------------------------------------------------------

    def list_files(self) -> list[str]:
        return self._tree("list")

    def read_file(self, path: str) -> str:
        rel = clean_path(path)
        code, out = self._shell(f"cat -- {shlex.quote(f'{REPO_DIR}/{rel}')}", raw=True)
        if code != 0:
            raise SandboxError(f"{rel}: no such file in the repository")
        return out

    def write_file(self, path: str, content: str) -> None:
        self._write({clean_path(path): content})

    def download_all(self) -> dict[str, str]:
        """Every text file in the repository, as it is now."""
        return self._tree("dump")

    def pytest(self, args: str = "") -> tuple[int, str]:
        """Run pytest on the repository in the sandbox. Returns (exit code, output)."""
        try:
            arguments = shlex.join(shlex.split(args))
        except ValueError as exc:
            return 2, f"could not read the pytest arguments: {exc}"
        try:
            return self._shell(f"{PYTHONPATH}\ncd {REPO_DIR} && {settings.code_interpreter.python} -m pytest -q --color=no -p no:cacheprovider {arguments}")
        except ReadTimeoutError:
            return 124, "pytest timed out inside the sandbox"


# The job that is running right now. A session runs one job at a time, so a module-level holder is enough.
_active: Sandbox | None = None


def activate(box: Sandbox | None) -> None:
    global _active
    _active = box


def active() -> Sandbox:
    if _active is None:
        raise SandboxError("no sandbox is running for this job")
    return _active
