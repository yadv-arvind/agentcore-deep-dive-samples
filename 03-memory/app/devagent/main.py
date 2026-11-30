"""AgentCore Runtime entrypoint: run the spec-first coding agents as a background job, with AgentCore Memory.

The repository lives in an AgentCore Code Interpreter sandbox, one session per job, as in 02-code-interpreter.
Memory adds two actors. The developer's preferences are saved and retrieved by the intake agent's session
manager. The repository's conventions are recalled before planning, passed to the coder with every task, and
updated after the job with what was tried and how it went.

Payload (the CLI sends a prompt string, so JSON goes inside "prompt"; a plain dict works too):
    {"action": "start",    "request": "...", "developer": "dev-alice"}   returns a job ID at once
    {"action": "run",      "request": "...", "developer": "dev-alice"}   starts the job and streams events until it ends
    {"action": "status"}                                                  returns the job's progress
    {"action": "watch"}                                                   streams events until the job ends
    {"action": "feedback", "text": "...", "developer": "dev-alice", "scope": "developer" or "repo"}
        saves feedback on a change: "developer" for a personal preference, "repo" for a convention everyone shares
A plain sentence means run, so a chat UI shows progress. "developer" defaults to memory.default_developer in
resources.yaml. A job is keyed by the session ID, so each session runs one job at a time, and the job keeps going
if the client disconnects: reconnect with watch.
"""
import asyncio
import json
import os
import threading
import time
from pathlib import Path

import boto3

# settings.py needs AWS_REGION. Runtime and local dev may not set it, so fall back to the SDK's region.
os.environ.setdefault("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION") or boto3.Session().region_name or "us-west-2")

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from agents.coder import coder
from agents.intake import build_intake, unexpected
from agents.orchestrator import orchestrator
from agents.planner import make_spec, planner
from agents.reviewer import reviewer
import limits
import memory
import sandbox
from progress import ProgressHook
from sandbox import Sandbox
from settings import settings
from tools.review_change import review_change
from verify import check_spec_paths, collect_tests, verify

app = BedrockAgentCoreApp()
log = app.logger

WORKSPACE = Path(__file__).parent / "workspace" / "shop-api"
JOBS: dict[str, dict] = {}          # lives as long as the session's microVM
_current = {"job": None}            # the job the progress hook writes to
RUNNING = ("starting", "starting_sandbox", "recalling", "planning", "coding", "verifying")


def _emit(job: dict, name: str, **fields) -> None:
    job["events"].append({"event": name, "at": round(time.time(), 1), **fields})


# One hook on each agent that runs tools. It reports to whichever job is running.
_progress = ProgressHook(lambda name, **fields: _emit(_current["job"], name, **fields) if _current["job"] else None)
for _agent in (orchestrator, coder, reviewer):
    _agent.hooks.add_hook(_progress)
_emit_current = lambda name, **fields: _emit(_current["job"], name, **fields) if _current["job"] else None
coder.hooks.add_hook(limits.TaskBudget(_emit_current))       # a fixed budget of test runs and tool calls per task
_deadline = limits.Deadline()
for _agent in (planner, orchestrator, coder, reviewer):
    _agent.hooks.add_hook(_deadline)                         # the job time limit


def _bullets(title: str, items: list[str]) -> str:
    return title + "\n" + "\n".join(f"- {item}" for item in items) if items else ""


def _open_memory(job: dict, developer: str) -> memory.Memory | None:
    try:
        mem = memory.Memory(developer, job["job_id"])
    except memory.MemoryOff as exc:
        _emit(job, "memory_off", reason=str(exc))
        return None
    _emit(job, "memory_ready", memory_id=mem.memory_id, developer=mem.developer, repo_actor=mem.repo_actor)
    return mem


def _recall(job: dict, mem: memory.Memory, request: str) -> str:
    """Save the request as the developer's turn, and return the notes recalled for the planner and the coder."""
    job["status"] = "recalling"
    intake = build_intake(mem.session_manager())
    history = len(intake.messages)                           # restored from short-term memory for this session
    reply = str(intake(f"Change request: {request}")).strip()
    preferences = memory.injected_context(intake.messages)  # what the session manager retrieved for the developer
    conventions = mem.recall_conventions(request)
    fields = {"reply_unexpected": reply[:300]} if unexpected(reply) else {}
    _emit(job, "memory_recalled", history_restored=history, preferences=preferences, conventions=conventions,
          **fields)
    return "\n\n".join(part for part in (
        _bullets("Developer preferences, from memory:", preferences),
        _bullets("Repository conventions and earlier attempts, from memory:", conventions),
    ) if part)


def _outcome(job: dict, report: dict | None) -> str:
    """One paragraph on how the job went, written to the repository's memory for the episodic strategy."""
    if report is None:
        return f"The attempt failed before it finished: {job.get('error', 'unknown error')}"
    lines = [f"Outcome: {'verified, tests pass' if report['ok'] else 'not verified'}.",
             f"Files changed: {', '.join(report['files']) or 'none'}.",
             f"Tests: {report['pytest']}."]
    if report["problems"]:
        lines.append("Problems found by the check: " + "; ".join(report["problems"]) + ".")
    rejections = [e["reason"][:300] for e in job["events"]
                  if e["event"] in ("task_reviewed", "final_review") and not e["approved"] and e.get("reason")]
    if rejections:
        lines.append("The reviewer rejected it: " + " | ".join(rejections))
    return " ".join(lines)


def _record_episode(job: dict, mem: memory.Memory | None, report: dict | None) -> None:
    if mem is None:
        return
    # The task titles describe the change. The request is not used: it can hold the developer's own preferences,
    # and the repository actor is shared by every developer.
    change = "; ".join(job.get("tasks") or []) or "a change that failed before the spec was ready"
    try:
        mem.record_episode(change, _outcome(job, report))
        _emit(job, "episode_recorded", actor=mem.repo_actor)
    except Exception as exc:                                 # memory must never fail a finished job
        _emit(job, "memory_error", step="record_episode", error=f"{type(exc).__name__}: {exc}")


def _run_job(job: dict, request: str, developer: str) -> None:
    ping_task = app.add_async_task("devagent_build")        # /ping reports HealthyBusy until this completes
    _current["job"] = job
    limits.start_job()
    box = None
    mem = None
    try:
        box = Sandbox(emit=lambda name, **fields: _emit(job, name, **fields))
        sandbox.activate(box)
        job["status"] = "starting_sandbox"
        box.start()                                          # fail before any model call if the sandbox is unusable
        _emit(job, "snapshot_loaded", files=box.load(WORKSPACE))   # the only copy of the repo is now in the sandbox
        files = box.list_files()

        notes = ""
        mem = _open_memory(job, developer)
        if mem:
            try:
                notes = _recall(job, mem, request)
            except Exception as exc:                         # run without memory rather than not at all
                _emit(job, "memory_error", step="recall", error=f"{type(exc).__name__}: {exc}")
        memory.activate(mem, notes)

        job["status"] = "planning"
        _emit(job, "planning")
        spec = make_spec(
            f"{request}\n\n"
            + (f"{notes}\n\nApply these in the spec where they bear on the change.\n\n" if notes else "")
            + f"The repository's files, as relative paths from its root:\n"
            f"{chr(10).join(files)}\n\nRead the files the change touches with exactly these relative paths before planning."
        )
        if not spec.tasks:
            raise RuntimeError("The planner returned a spec with no tasks.")
        invented = check_spec_paths(spec, files)
        if invented:
            raise RuntimeError("The spec refers to paths that do not exist, so the plan is probably invented: " + "; ".join(invented))
        job["tasks"] = [t.title for t in spec.tasks]
        _emit(job, "spec_ready", tasks=job["tasks"])
        tests_before = collect_tests()
        _emit(job, "baseline", tests=len(tests_before))
        job["status"] = "coding"
        spec_json = spec.model_dump_json(indent=2)
        result = orchestrator(
            f"Spec:\n{spec_json}\n\n"
            "Implement every task in the spec, then call review_change for that task, whatever the test result. "
            "Report the outcome."
        )
        job["summary"] = str(result)
        job["status"] = "verifying"
        report = verify(WORKSPACE, box, spec, tests_before)
        reviews = sum(1 for e in job["events"] if e["event"] == "task_reviewed")
        if reviews < len(spec.tasks):                        # the orchestrator skipped a review: do it from code
            verdict = str(review_change(spec_json, ", ".join(report["files"]) or "none"))
            _emit(job, "final_review", approved=verdict.strip().startswith("APPROVE"), reason=verdict[:400])
        box.close()                                          # everything that needs the repo is done
        _emit(job, "changes", diff=report.pop("diff"))
        _emit(job, "verified", **report)
        _record_episode(job, mem, report)
        job["verified"] = report["ok"]
        job["status"] = "done"
        _emit(job, "done", verified=report["ok"])
    except Exception as exc:                                 # report any failure through status
        if box:
            box.close()
        job["error"] = f"{type(exc).__name__}: {exc}"
        _record_episode(job, mem, None)
        job["status"] = "failed"
        _emit(job, "failed", error=job["error"])
    finally:
        if box:
            box.close()                                      # a no-op when it is already stopped
        sandbox.activate(None)
        memory.activate(None)
        limits.end_job()
        app.complete_async_task(ping_task)


def _feedback(session_id: str, request: dict) -> dict:
    """Save a developer's feedback on a change. Runs in the caller's request, not as a job."""
    text, scope = request.get("text"), request.get("scope", "developer")
    if not isinstance(text, str) or not text.strip():
        return {"event": "rejected", "reason": 'feedback needs a non-empty "text"'}
    if scope not in ("developer", "repo"):
        return {"event": "rejected", "reason": '"scope" must be "developer" or "repo"'}
    try:
        mem = memory.Memory(request.get("developer") or settings.memory.default_developer, session_id)
    except (memory.MemoryOff, ValueError) as exc:
        return {"event": "rejected", "reason": str(exc)}
    intake = build_intake(mem.session_manager())
    history = len(intake.messages)
    reply = str(intake(f"Feedback on a change: {text.strip()}")).strip()
    actors = [mem.developer]
    if scope == "repo":
        mem.record_feedback(text.strip())
        actors.append(mem.repo_actor)
    fields = {"reply_unexpected": reply[:300]} if unexpected(reply) else {}
    return {"event": "feedback_recorded", "actors": actors, "history_restored": history, **fields}


def _parse(payload) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    prompt = payload.get("prompt")
    if isinstance(prompt, str):
        try:
            parsed = json.loads(prompt)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        return {"action": "run", "request": prompt}          # a plain sentence means run
    return payload


def _view(job: dict | None) -> dict:
    if job is None:
        return {"status": "unknown", "events": []}
    return dict(job)


async def _follow(job: dict):
    sent = 0
    while True:
        while sent < len(job["events"]):
            yield json.dumps(job["events"][sent])
            sent += 1
        if job["status"] in ("done", "failed"):
            return
        await asyncio.sleep(1)


def _begin(job_id: str, text, developer) -> tuple[dict | None, dict | None]:
    """Start a job for this session. Returns (job, None), or (None, rejection)."""
    existing = JOBS.get(job_id)
    if existing and existing["status"] in RUNNING:
        return None, {"event": "rejected", "reason": "a job is already running, send watch to follow it", "job_id": job_id}
    if not isinstance(text, str) or not text.strip():
        return None, {"event": "rejected", "reason": 'start and run need a non-empty "request"'}
    try:
        developer = memory.check_developer(developer or settings.memory.default_developer)
    except ValueError as exc:
        return None, {"event": "rejected", "reason": str(exc)}
    job = {"job_id": job_id, "developer": developer, "status": "starting", "events": []}
    JOBS[job_id] = job
    threading.Thread(target=_run_job, args=(job, text, developer), daemon=True).start()
    return job, None


@app.entrypoint
async def invoke(payload, context):
    request = _parse(payload)
    job_id = getattr(context, "session_id", None) or "local"
    action = request.get("action", "start")

    if action in ("start", "run"):
        job, rejection = _begin(job_id, request.get("request"), request.get("developer"))
        if rejection:
            yield json.dumps(rejection)
            return
        yield json.dumps({"event": "accepted", "job_id": job_id, "developer": job["developer"]})
        if action == "run":
            async for line in _follow(job):
                yield line
    elif action == "status":
        yield json.dumps(_view(JOBS.get(job_id)))
    elif action == "watch":
        job = JOBS.get(job_id)
        if job is None:
            yield json.dumps({"status": "unknown", "events": []})
            return
        async for line in _follow(job):
            yield line
    elif action == "feedback":
        try:
            yield json.dumps(await asyncio.to_thread(_feedback, job_id, request))
        except Exception as exc:
            yield json.dumps({"event": "failed", "error": f"{type(exc).__name__}: {exc}"})
    else:
        yield json.dumps({"event": "rejected", "reason": f"unknown action {action!r}"})


if __name__ == "__main__":
    app.run()
