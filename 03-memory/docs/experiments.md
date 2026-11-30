# Memory experiments

Experiments for the deployed [`03-memory`](../README.md) sample: who sees which records, how a rejected approach steers the next attempt, and why a write cannot be read back at once. Run them after [Step 4](../README.md#4-run-three-jobs-as-one-developer), with `AWS_REGION` and `MEMORY_DEVAGENT_MEMORY_ID` exported.

## Experiment 1: a second developer

Run a job as `dev-bob` on the same repository:

```bash
agentcore invoke --session-id memory-session-bob-00000000000000000001 --stream '{"action":"run","developer":"dev-bob","request":"Add a GET /items/most-expensive endpoint, with a test"}'
```

In `memory_recalled`, expect `conventions` to hold what `dev-alice`'s jobs recorded, and `preferences` to be empty. This run is on the deployed runtime, after the three jobs in Step 4, and before the fixes in [What the run found](findings.md). You should see events like these, trimmed. It took about 50 seconds:

```text
{"event": "accepted", "job_id": "memory-session-bob-00000000000000000001", "developer": "dev-bob"}
{"event": "memory_recalled", "history_restored": 0, "preferences": [], "conventions": ["The user requested a change to the repository yadv-arvind/shop-api to add a GET /items/cheapest endpoint with a test on 2026-11-30. The change was verified ...", "The user requested a change to yadv-arvind/shop-api to add a GET /items/count endpoint ...", "The GET /items/count change to yadv-arvind/shop-api was verified ...", "The user requested a change to yadv-arvind/shop-api to add a DELETE /items endpoint ...", "The user's repository yadv-arvind/shop-api has tests that use FastAPI's TestClient and reset _items in each test.", "The user always wants type hints in code and one test per endpoint."], "brief": "... <user_context>Developer preferences: prefers using Python for new endpoints, likes to follow TDD (Test-Driven Development) principles</user_context> ..."}
{"event": "spec_ready", "tasks": ["Implement the GET /items/most-expensive endpoint", "Add a test for the GET /items/most-expensive endpoint"]}
{"event": "changes", "diff": "+@app.get(\"/items/most-expensive\")\n+def get_most_expensive_item() -> Item: ...\n+def test_most_expensive_item(): ...\n+def test_no_items_returns_404(): ..."}
{"event": "verified", "ok": true, "problems": [], "files": {"app/main.py": {"added": 8, "deleted": 0}, "tests/test_items.py": {"added": 14, "deleted": 0}}, "tests_before": 6, "tests_after": 8}
{"event": "done", "verified": true}
```

What the output shows:

- **Preferences stay private.** `preferences` is empty, because nothing is stored under `/prefs/dev-bob/` or `/facts/dev-bob/`.
- **Conventions are shared.** Bob got all six repository records from Alice's jobs, including the coder's lesson about `TestClient`. Job 3's episode, recorded about 90 seconds earlier, is already among them.
- **One preference leaked.** The last convention, "The user always wants type hints in code and one test per endpoint", is Alice's. Job 1's episode repeated her request to the repository actor, and `SEMANTIC` stored it as a repository fact. Bob's coder still wrote two tests for the one endpoint. The episode now records task titles instead of the request.
- **The brief has an invented context.** Bob had no preferences, so the session manager injected nothing. Nova Pro wrote its own `<user_context>` block, claiming he likes Python and TDD. The planner never saw the brief, but it was saved as an event under `dev-bob`. The intake agent now replies only `Noted.`

Then list both developers and the repository:

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py list --actor dev-alice --actor dev-bob --actor repo:yadv-arvind_shop-api
```

Label each record with the strategy that wrote it. Note any preference that the `SEMANTIC` strategy also stored as a fact under `/facts/dev-alice/`, because the session manager retrieves both namespaces.

## Experiment 2: a rejected approach

Ask for rate limiting:

```bash
agentcore invoke --session-id memory-session-alice-000000000000000011 --stream '{"action":"run","developer":"dev-alice","request":"Add rate limiting to POST /items, with a test"}'
```

A run on the deployed runtime, with the limits in place, ended in 69 seconds. You should see events like these, trimmed:

```text
{"event": "spec_ready", "tasks": ["Add rate limiting to POST /items endpoint", "Add test for rate limiting"]}
{"event": "tests_failed", "summary": "exit code 2: 2 warnings, 1 error in 0.42s", "failures": ["E   ModuleNotFoundError: No module named 'fastapi_limiter'", "ERROR tests/test_items.py"]}
{"event": "lesson_recorded", "lesson": "The tests failed because the fastapi-limiter library is not installed, and I was unable to install it."}
{"event": "task_reviewed", "approved": true}
{"event": "verified", "ok": false, "problems": ["tests/test_items.py lost more lines than it gained (+9 -51)", "tests that existed before are gone: tests/test_items.py::test_create_and_get_item, ...", "pytest fails"]}
{"event": "episode_recorded", "actor": "repo:yadv-arvind_shop-api"}
{"event": "done", "verified": false}
```

The coder reached for `fastapi_limiter`, which needs Redis and is not in the sandbox, and recorded that as a lesson. It also rewrote the test file and dropped six existing tests. The reviewer approved both tasks, and the check failed the job. The episode records the failure for the repository.

Wait at least 90 seconds, so the session's microVM is gone, then check that the job's in-memory state is gone with it:

```bash
agentcore invoke --session-id memory-session-alice-000000000000000011 '{"action":"status"}'
```

Expect `{"status": "unknown", "events": []}`. Then reject the change as a repository convention, in the same session:

```bash
agentcore invoke --session-id memory-session-alice-000000000000000011 '{"action":"feedback","developer":"dev-alice","scope":"repo","text":"I rejected the rate limiting change because it added a dependency. Rate limiting in shop-api must use only the standard library."}'
```

`history_restored` above 0 shows short-term memory outliving the microVM: the new microVM rebuilt the intake agent's conversation from Memory events. In this run, about six minutes after the job ended:

```text
{"status": "unknown", "events": []}
{"event": "feedback_recorded", "actors": ["dev-alice", "repo:yadv-arvind_shop-api"], "history_restored": 2}
```

The job's in-memory state was gone, and the intake agent still restored its 2 messages, the request and the reply. The feedback went to both actors, and there was no `reply_unexpected`.

Wait for the extraction time from Step 3, then ask again in a new session, as another developer:

```bash
agentcore invoke --session-id memory-session-bob-00000000000000000002 --stream '{"action":"run","developer":"dev-bob","request":"Add rate limiting to POST /items, with a test"}'
```

Expect the rejection in `conventions`, and a spec that uses no new package. You should see events like these, trimmed. The run took about 57 seconds:

```text
{"event": "memory_recalled", "history_restored": 0, "preferences": ["The user requested a change adding a GET /items/most-expensive endpoint, along with a test for it."], "conventions": ["The user requested a change to the repository yadv-arvind/shop-api to add rate limiting to the POST /items endpoint and a test for rate limiting on 2026-11-30. Tests failed because the fastapi-limiter library was not installed, and the assistant was unable to install it. A reviewer named dev-alice rejected the change because it added a dependency. The user's team requires that rate limiting in the yadv-arvind/shop-api repository use only the standard library, with no added dependencies.", "The GET /items/count change to yadv-arvind/shop-api was verified ...", ...]}
{"event": "spec_ready", "tasks": ["Implement rate limiter function", "Apply rate limiter to POST /items endpoint", "Add test for rate limiting"]}
{"event": "lesson_recorded", "lesson": "Tests use FastAPI's TestClient and reset _items and _rate_limiter in each test."}
{"event": "changes", "diff": "+from typing import Dict\n+import time\n ...\n+_rate_limiter: Dict[str, Dict[str, int]] = {}\n+RATE_LIMIT = 5\n+RATE_LIMIT_TIME_WINDOW = 60  # seconds\n+def rate_limiter(request: Request): ...\n-def create_item(item: ItemIn) -> Item:\n+def create_item(item: ItemIn, request: Request = Depends(rate_limiter)) -> Item: ..."}
{"event": "verified", "ok": true, "problems": [], "files": {"app/main.py": {"added": 26, "deleted": 5}, "tests/test_items.py": {"added": 10, "deleted": 0}}, "tests_before": 6, "tests_after": 7, "pytest": "exit code 0: 7 passed, 2 warnings in 0.42s"}
{"event": "done", "verified": true}
```

What the output shows:

- **One record carries the whole story.** `SEMANTIC` merged three events into the first convention: Alice's failed episode, the coder's lesson that `fastapi-limiter` cannot be installed, and her feedback. That record now says to use the standard library only.
- **The rejection changed the next attempt.** Bob's coder used `time` and a dictionary, added no package, and passed on the first test run. Alice's attempt had looped on `fastapi_limiter`.
- **Bob's preferences are not preferences.** The one item is a `SEMANTIC` fact about his earlier request, from `/facts/dev-bob/`. He still has no `/prefs/dev-bob/` records.

The listing after Bob's job, trimmed to the new records:

```text
=== actor dev-alice
  /prefs/dev-alice/  (3 records)
    [developer_preferences (USER_PREFERENCE)] 00:13:05 {"context":"Reviewing or implementing code changes that add rate limiting to the shop-api project","preference":"Rate limiting in shop-api must use only the sta...
  /episodes/dev-alice/  (6 records)
    [attempts (EPISODIC)] 22:49:30 {"title":"Restating Requests and Preferences as a Brief",...
    [attempts (EPISODIC)] 00:07:02 {"title":"Acknowledgment-Only Responses to Development Change Requests",...

=== actor dev-bob
  /prefs/dev-bob/  (0 records)

=== actor repo:yadv-arvind_shop-api
  /prefs/repo:yadv-arvind_shop-api/  (2 records)
    [developer_preferences (USER_PREFERENCE)] 00:13:07 {"context":"Reviewing or implementing rate limiting changes in the yadv-arvind/shop-api repository.","preference":"Rate limiting in yadv-arvind/shop-api must us...
  /facts/repo:yadv-arvind_shop-api/  (10 records)
    [repo_facts (SEMANTIC)] 00:13:06 The user requested a change to the repository yadv-arvind/shop-api to add rate limiting to the POST /items endpoint and a test for rate limiting on 2026-11-30. ...
  /episodes/repo:yadv-arvind_shop-api/  (9 records)
    [attempts (EPISODIC)] 23:03:28 {"title":"Fixed Routes Before Parameterized Routes in FastAPI","use_cases":"Goals asking to add or modify FastAPI endpoints in a repository, ...
```

- **The feedback reached both actors.** With `"scope": "repo"` the standard-library rule is a repository preference and fact, and it is also one of Alice's preferences, because the intake agent saved her words.
- **Episodes reflect on the intake agent too.** Alice's reflections describe the intake step itself, "Restating Requests and Preferences as a Brief" from before the fix and "Acknowledgment-Only Responses" after it. The repository's reflections hold real conventions, such as declaring fixed routes before parameterised ones.

## Experiment 3: write, then read at once

Write one preference event, then poll for its record every second:

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time --interval 1
```

The first polls print `0 records`. You should see output like this, trimmed:

```text
event written for actor probe-<id>
    0.3s  0 records in /prefs/probe-<id>/
    1.7s  0 records in /prefs/probe-<id>/
    ...
   73.1s  0 records in /prefs/probe-<id>/
   74.4s  1 records in /prefs/probe-<id>/
         {"context":"Submitting or reviewing code changes in pull requests","preference":"Prefers pull requests that touch only one file",...
extraction took about 74 seconds
```

The 55 polls before the record appeared found nothing.

This is why a job never sees the lessons and episode it wrote itself, and why a test that writes and then reads at once fails. The strategies are not equally slow: in these runs `USER_PREFERENCE` and `SEMANTIC` took 60 to 75 seconds, and `EPISODIC` about 15 minutes.
