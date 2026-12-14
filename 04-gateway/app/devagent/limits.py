"""Limits enforced in code, because a model can ignore the ones in its prompt.

A request the sandbox cannot satisfy, such as one that needs a package it cannot install, made the coder rewrite
and retest the same files for six minutes, past the "stop after 4 attempts" in its prompt. Two hooks bound that:

- TaskBudget, on the coder: each implement_task call gets a fixed number of test runs and tool calls. When it is
  spent, the next tool call is cancelled and the coder stops, returning the last failure to the orchestrator.
- Deadline, on every agent: once the job has run too long, the next model call raises JobTimeout. The orchestrator
  catches errors from its tools, so a timeout in the coder ends the job at the orchestrator's next model call. The
  job then fails through the usual path: the episode is recorded, the sandbox stops and "failed" is emitted.
"""
import time

from strands.hooks import AfterToolCallEvent, BeforeInvocationEvent, BeforeModelCallEvent, BeforeToolCallEvent
from strands.hooks import HookProvider, HookRegistry

from settings import settings


class JobTimeout(RuntimeError):
    """The job ran past limits.job_timeout_seconds."""


_deadline = {"at": None}


def start_job() -> None:
    _deadline["at"] = time.monotonic() + settings.limits.job_timeout_seconds


def end_job() -> None:
    _deadline["at"] = None


class Deadline(HookProvider):
    def register_hooks(self, registry: HookRegistry) -> None:
        registry.add_callback(BeforeModelCallEvent, self.check)

    def check(self, event) -> None:
        at = _deadline["at"]
        if at is not None and time.monotonic() > at:
            raise JobTimeout(f"the job ran longer than {settings.limits.job_timeout_seconds} seconds")


class TaskBudget(HookProvider):
    """Counts the coder's test runs and tool calls in one invocation, which is one implement_task call."""

    def __init__(self, emit):
        self.emit = emit
        self.tests = 0
        self.calls = 0
        self.last_test = ""

    def register_hooks(self, registry: HookRegistry) -> None:
        registry.add_callback(BeforeInvocationEvent, self.reset)
        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def reset(self, event) -> None:
        self.tests, self.calls, self.last_test = 0, 0, ""

    def _spent(self, name: str) -> str | None:
        if name == "run_pytest" and self.tests >= settings.limits.max_test_runs_per_task:
            return f"{settings.limits.max_test_runs_per_task} test runs"
        if self.calls >= settings.limits.max_tool_calls_per_task:
            return f"{settings.limits.max_tool_calls_per_task} tool calls"
        return None

    def before(self, event) -> None:
        name = event.tool_use["name"]
        spent = self._spent(name)
        if spent is None:
            self.calls += 1
            self.tests += name == "run_pytest"
            return
        message = (f"Stopped: this task used its {spent}. The task is not done. "
                   f"Last test result:\n{self.last_test or '(no test run)'}")
        self.emit("task_limit_reached", limit=spent, last_test=self.last_test[:300])
        event.cancel_tool = message
        event.agent.cancel(message=message, after_current_tools=True)

    def after(self, event) -> None:
        if event.tool_use["name"] == "run_pytest":
            blocks = (event.result or {}).get("content") or []
            text = " ".join(b.get("text", "") for b in blocks if isinstance(b, dict))
            self.last_test = text[-1500:]
