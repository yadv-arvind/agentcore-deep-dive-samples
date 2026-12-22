"""AgentCore Runtime entrypoint: run the spec-first coding agents as a background job, on a real GitHub repository.

As in 03-memory, the agents work in an AgentCore Code Interpreter sandbox with AgentCore Memory. 04 connects the job
to GitHub:

- The sandbox clones the repository through the git proxy with a job credential, and the harness pushes the
  verified change to a devagent/ branch the same way. The real GitHub credential stays in the proxy.
- The harness reads the issue, and waits for CI, through the DevTools gateway's Tracker and CI tools. When CI fails,
  the coder gets the end of the failing log and fixes the change, up to ci.max_fix_rounds times.
- The reporter agent comments on the issue through the gateway's Tracker tool.

Payload (the CLI sends a prompt string, so JSON goes inside "prompt"; a plain dict works too):
    {"action": "start",    "issue": 3, "developer": "dev-alice"}          returns a job ID at once
    {"action": "run",      "issue": 3, "developer": "dev-alice"}          starts the job and streams events until it ends
    "request": "..." works in place of, or as well as, "issue": the job then has no issue to read or comment on, or
    the request is added to the issue's text.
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
import uuid

import boto3

# settings.py needs AWS_REGION. Runtime and local dev may not set it, so fall back to the SDK's region.
os.environ.setdefault("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION") or boto3.Session().region_name or "us-west-2")

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from mcp_proxy_for_aws.sigv4_helper import SigV4HTTPXAuth
from strands.tools.mcp import MCPClient

from agents.coder import coder
from agents.intake import build_intake, unexpected
from agents.orchestrator import orchestrator
from agents.planner import make_spec, planner
from agents.reporter import build_reporter
from agents.reviewer import reviewer
import limits
import memory
import sandbox
from git_session import JobCredential, branch_for, git_package
from progress import ProgressHook
from sandbox import Sandbox
from settings import settings
from tools.review_change import review_change
from verify import check_spec_paths, collect_tests, verify

app = BedrockAgentCoreApp()
log = app.logger

JOBS: dict[str, dict] = {}          # lives as long as the session's microVM
_current = {"job": None}            # the job the progress hook writes to
COMMENT_TOOL = "Tracker___createIssueComment"
RUNNING = ("starting", "starting_sandbox", "reading_issue", "cloning", "recalling", "planning", "coding", "verifying",
           "pushing", "waiting_for_ci", "fixing_ci", "reporting")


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
    conventions = memory.recall_conventions(request)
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
    if job.get("ci"):
        lines.append(f"CI: {job['ci']} after {job.get('ci_rounds', 0)} fix round(s).")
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


def _owner_and_name() -> tuple[str, str]:
    owner, name = settings.github.repo.split("/", 1)
    return owner, name


def _gateway() -> MCPClient:
    """An MCP client for the DevTools gateway, signed with SigV4 for its AWS_IAM authorizer. Use it as a context
    manager: the session, and the tools it lists, work only inside it. Tools are named <target>___<operation>."""
    if not settings.gateway_url:
        raise RuntimeError("AGENTCORE_GATEWAY_DEVTOOLS_URL is not set. The deployed stack sets it; set it yourself "
                           "for a local run.")
    auth = SigV4HTTPXAuth(boto3.Session().get_credentials(), "bedrock-agentcore", settings.region)
    return MCPClient(url=settings.gateway_url, auth_provider=auth)


def _call(gw: MCPClient, name: str, arguments: dict) -> dict | str:
    """Call one gateway tool from code. Returns its JSON result as a dict, or its text when it is not JSON."""
    result = gw.call_tool_sync(f"devagent-{uuid.uuid4().hex[:12]}", name, arguments)
    text = "\n".join(block.get("text", "") for block in result.get("content") or [] if isinstance(block, dict))
    if result.get("status") == "error":
        raise RuntimeError(f"{name} failed: {text[:500]}")
    if isinstance(result.get("structuredContent"), dict) and result["structuredContent"]:
        return result["structuredContent"]
    try:
        return json.loads(text)
    except ValueError:
        return text


def _read_issue(job: dict, gw: MCPClient, issue: int) -> str:
    """The issue's title and body, read through the gateway's Tracker target."""
    job["status"] = "reading_issue"
    owner, name = _owner_and_name()
    data = _call(gw, "Tracker___getIssue", {"owner": owner, "repo": name, "issue_number": issue})
    if not isinstance(data, dict) or not data.get("title"):
        raise RuntimeError(f"could not read issue #{issue} in {settings.github.repo}: {str(data)[:300]}")
    job["issue_title"] = data["title"]
    _emit(job, "issue_read", issue=issue, title=data["title"], url=data.get("html_url"))
    return f"{data['title']}\n\n{data.get('body') or ''}".strip()


def _wait_for_ci(job: dict, gw: MCPClient, branch: str, sha: str) -> dict:
    """Poll the CI target until the run for this commit finishes, or ci.wait_seconds pass."""
    job["status"] = "waiting_for_ci"
    owner, name = _owner_and_name()
    deadline = time.monotonic() + settings.ci.wait_seconds
    seen = None
    while time.monotonic() < deadline:
        data = _call(gw, "CI___listWorkflowRuns",
                     {"owner": owner, "repo": name, "branch": branch, "head_sha": sha, "per_page": 1})
        if not isinstance(data, dict) or "workflow_runs" not in data:
            raise RuntimeError(f"the CI target returned no runs list: {str(data)[:300]}")
        run = data["workflow_runs"][0] if data["workflow_runs"] else None
        if run and seen is None:
            seen = run["id"]
            _emit(job, "ci_started", run_id=run["id"], workflow=run.get("name"), url=run.get("html_url"))
        if run and run.get("status") == "completed":
            _emit(job, "ci_finished", run_id=run["id"], conclusion=run.get("conclusion"), url=run.get("html_url"))
            return {"run_id": run["id"], "status": "completed", "conclusion": run.get("conclusion"),
                    "url": run.get("html_url")}
        time.sleep(settings.ci.poll_seconds)
    _emit(job, "ci_timeout", waited_seconds=settings.ci.wait_seconds, run_id=seen)
    return {"run_id": seen, "status": "timed_out", "conclusion": None, "url": None}


def _fix_from_ci(job: dict, gw: MCPClient, ci: dict) -> None:
    """Give the coder the end of the failed job's log, read through the gateway's CI target, to fix the change."""
    job["status"] = "fixing_ci"
    owner, name = _owner_and_name()
    jobs = _call(gw, "CI___listRunJobs", {"owner": owner, "repo": name, "run_id": ci["run_id"]})
    failed = [j for j in (jobs.get("jobs") or []) if j.get("conclusion") == "failure"] if isinstance(jobs, dict) else []
    if not failed:
        raise RuntimeError(f"CI run {ci['run_id']} failed, but no failed job was listed: {str(jobs)[:300]}")
    failed_job = failed[0]
    steps = [step["name"] for step in failed_job.get("steps") or [] if step.get("conclusion") == "failure"]
    log = str(_call(gw, "CI___downloadJobLog", {"owner": owner, "repo": name, "job_id": failed_job["id"]}))
    log = log[-settings.ci.log_chars:]                       # the error and the summary are at the end
    _emit(job, "ci_log_read", run_id=ci["run_id"], failed_job=failed_job.get("name"), failed_steps=steps,
          chars=len(log))
    notes = memory.notes()
    task = ("Task: the tests pass in the sandbox, but CI failed on this change. Fix the cause.\n"
            f"Failing CI job: {failed_job.get('name')}. Failed steps: {', '.join(steps) or 'unknown'}.\n"
            f"End of the CI log:\n```\n{log or '(empty)'}\n```\n"
            "Read the files the failure points at, change only what it needs, run the tests, and report what you changed.")
    coder(f"{task}\n\nTask notes:\n{notes}" if notes else task)


def _report(job: dict, gw: MCPClient, report: dict | None) -> None:
    """Comment on the issue through the reporter agent, whose only tool is the gateway's comment tool."""
    job["status"] = "reporting"
    owner, name = _owner_and_name()
    facts = {
        "result": job.get("outcome"),
        "branch": job.get("branch") if job.get("pushed") else None,
        "branch_url": f"https://github.com/{settings.github.repo}/tree/{job['branch']}" if job.get("pushed") else None,
        "files_changed": report["files"] if report else {},
        "tests": report["pytest"] if report else None,
        "problems_found_by_the_check": report["problems"] if report else [],
        "ci": job.get("ci"),
        "ci_url": job.get("ci_url"),
        "ci_fix_rounds": job.get("ci_rounds", 0),
        "error": job.get("error"),
    }
    reporter = build_reporter(list(gw.list_tools_sync(tool_filters={"allowed": [COMMENT_TOOL]})))
    reporter(f"Owner: {owner}\nRepo: {name}\nIssue number: {job['issue']}\n\nFacts:\n{json.dumps(facts, indent=2)}")
    # A call is not a comment: count only the comment tool's calls whose result succeeded.
    blocks = [block for message in reporter.messages for block in message.get("content", [])]
    calls = {block["toolUse"]["toolUseId"] for block in blocks
             if "toolUse" in block and block["toolUse"]["name"] == COMMENT_TOOL}
    results = [block["toolResult"] for block in blocks
               if "toolResult" in block and block["toolResult"]["toolUseId"] in calls]
    posted = sum(1 for result in results if result.get("status") != "error")
    if posted:
        _emit(job, "issue_commented", issue=job["issue"], comments=posted)
    else:
        error = " ".join(c.get("text", "") for result in results[-1:] for c in result.get("content", []))
        _emit(job, "issue_comment_missing", issue=job["issue"], error=error[:300] or "the comment tool was not called")


def _run_job(job: dict, request: str, issue: int | None, developer: str) -> None:
    ping_task = app.add_async_task("devagent_build")        # /ping reports HealthyBusy until this completes
    _current["job"] = job
    limits.start_job()
    box = credential = gw = None
    mem = None
    report = None
    try:
        client = _gateway()
        client.__enter__()                                   # opens the MCP session
        gw = client
        if issue is not None:
            issue_text = _read_issue(job, gw, issue)
            request = f"{issue_text}\n\n{request}" if request else issue_text

        box = Sandbox(emit=lambda name, **fields: _emit(job, name, **fields))
        sandbox.activate(box)
        job["status"] = "starting_sandbox"
        box.start()                                          # fail before any model call if the sandbox is unusable
        job["status"] = "cloning"
        _emit(job, "git_installed", version=box.install_git(git_package()))
        job["branch"] = branch_for(job["job_id"])
        credential = JobCredential(job["job_id"], job["branch"])
        _emit(job, "credential_issued", branch=job["branch"], expires_at=credential.expires_at)
        url = f"{settings.git_proxy_url.rstrip('/')}/{settings.github.repo}.git"
        _emit(job, "cloned", commit=box.clone(url, credential.value))
        baseline = box.download_all()                        # the repo before any agent touched it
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
        report = verify(baseline, box, spec, tests_before)
        reviews = sum(1 for e in job["events"] if e["event"] == "task_reviewed")
        if reviews < len(spec.tasks):                        # the orchestrator skipped a review: do it from code
            verdict = str(review_change(spec_json, ", ".join(report["files"]) or "none"))
            _emit(job, "final_review", approved=verdict.strip().startswith("APPROVE"), reason=verdict[:400])
        _emit(job, "changes", diff=report.pop("diff"))
        _emit(job, "verified", **report)

        # Push only a verified change. After a CI failure the coder fixes it, the check runs again, and the fix is
        # pushed to the same branch, up to ci.max_fix_rounds times.
        job["ci_rounds"] = 0
        message = f"devagent: {job.get('issue_title') or request.splitlines()[0][:72]}\n\nJob {job['job_id']}"
        while report["ok"]:
            job["status"] = "pushing"
            sha = box.commit_and_push(job["branch"], message, credential.value)
            if sha is None:
                _emit(job, "nothing_to_push")
                break
            job["pushed"] = True
            _emit(job, "pushed", branch=job["branch"], commit=sha)
            ci = _wait_for_ci(job, gw, job["branch"], sha)
            job["ci"], job["ci_url"] = ci.get("conclusion") or ci.get("status"), ci.get("url")
            if ci.get("conclusion") != "failure" or job["ci_rounds"] >= settings.ci.max_fix_rounds:
                break
            job["ci_rounds"] += 1
            _fix_from_ci(job, gw, ci)
            report = verify(baseline, box, spec, tests_before)
            _emit(job, "changes", diff=report.pop("diff"))
            _emit(job, "verified", **report)

        box.close()                                          # everything that needs the repo is done
        job["verified"] = report["ok"]
        job["outcome"] = ("CI passed" if job.get("ci") == "success" else
                          f"pushed, CI {job.get('ci')}" if job.get("pushed") else
                          "not pushed: the change did not pass the check")
        _record_episode(job, mem, report)
        if issue is not None:
            _report(job, gw, report)
        job["status"] = "done"
        _emit(job, "done", verified=report["ok"], pushed=bool(job.get("pushed")), ci=job.get("ci"))
    except Exception as exc:                                 # report any failure through status
        if box:
            box.close()
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["outcome"] = "failed"
        _record_episode(job, mem, None)
        if issue is not None and gw is not None:
            try:
                _report(job, gw, report)
            except Exception as report_exc:              # the failure itself is what the job reports
                _emit(job, "issue_comment_missing", issue=issue, error=f"{type(report_exc).__name__}: {report_exc}")
        job["status"] = "failed"
        _emit(job, "failed", error=job["error"])
    finally:
        if credential:
            try:
                credential.revoke()
                _emit(job, "credential_revoked")
            except Exception as exc:                         # the row still expires on its own
                _emit(job, "credential_revoke_failed", error=f"{type(exc).__name__}: {exc}")
        if box:
            box.close()                                      # a no-op when it is already stopped
        if gw:
            gw.__exit__(None, None, None)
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


def _begin(job_id: str, text, issue, developer) -> tuple[dict | None, dict | None]:
    """Start a job for this session. Returns (job, None), or (None, rejection)."""
    existing = JOBS.get(job_id)
    if existing and existing["status"] in RUNNING:
        return None, {"event": "rejected", "reason": "a job is already running, send watch to follow it", "job_id": job_id}
    if issue is not None and (isinstance(issue, bool) or not isinstance(issue, int) or issue < 1):
        return None, {"event": "rejected", "reason": '"issue" must be a positive issue number'}
    if issue is None and (not isinstance(text, str) or not text.strip()):
        return None, {"event": "rejected", "reason": 'start and run need an "issue" number or a non-empty "request"'}
    text = text.strip() if isinstance(text, str) else ""
    try:
        developer = memory.check_developer(developer or settings.memory.default_developer)
    except ValueError as exc:
        return None, {"event": "rejected", "reason": str(exc)}
    job = {"job_id": job_id, "developer": developer, "issue": issue, "status": "starting", "events": []}
    JOBS[job_id] = job
    threading.Thread(target=_run_job, args=(job, text, issue, developer), daemon=True).start()
    return job, None


@app.entrypoint
async def invoke(payload, context):
    request = _parse(payload)
    job_id = getattr(context, "session_id", None) or "local"
    action = request.get("action", "start")

    if action in ("start", "run"):
        job, rejection = _begin(job_id, request.get("request"), request.get("issue"), request.get("developer"))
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
