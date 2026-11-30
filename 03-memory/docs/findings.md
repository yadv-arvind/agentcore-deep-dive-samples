# What the run found

Findings from running the deployed [`03-memory`](../README.md) sample: a preference leak, an invented preference, the episodic strategy's delay and a coder that looped past its attempt limit, with the fixes and deployed runs after them.

Alice's preference reached the shared repository memory, and the intake agent invented a preference for Bob. Both are fixed, and a deployed run after the fixes is shown below. The run also showed why `EPISODIC` looked empty.

| Finding | Cause | Effect | Fix |
|:--------|:------|:-------|:----|
| A developer's preference became a repository fact | `record_episode` wrote the raw request to the repository actor. Job 1's request said "I always want type hints and one test per endpoint". | `/facts/repo:...` and `/prefs/repo:...` held Alice's preference, and Bob's job recalled it as a convention | The episode now holds the spec's task titles, not the request. A job that fails before the spec is ready records no titles. |
| The intake agent invented a context block | Bob had no preferences, and Nova Pro wrote its own `<user_context>` into a brief, claiming he likes TDD | The planner never saw the brief, but it was saved as an event under `dev-bob`, so extraction could store it as his preference | The intake agent replies only `Noted.` The `brief` field is gone, and `reply_unexpected` appears on `memory_recalled` or `feedback_recorded` when the model says more. |
| `EPISODIC` wrote no records | Episodes are extracted about 15 minutes after a session's last event, far later than the other strategies | Jobs run minutes apart recall only `SEMANTIC` facts | None needed. Expect reflections only from jobs older than about 15 minutes. |

## After the fixes

The stack was redeployed with the fixes, which updates the runtime and keeps the memory. Two new developers ran one job each. `dev-carol` stated a new preference:

```bash
agentcore invoke --session-id memory-session-carol-00000000000000000001 --stream '{"action":"run","developer":"dev-carol","request":"Add a GET /items/total endpoint that returns {\"total\": sum of prices}, with a test. I always want a docstring on every function."}'
```

`dev-dave` stated none:

```bash
agentcore invoke --session-id memory-session-dave-000000000000000000001 --stream '{"action":"run","developer":"dev-dave","request":"Add a GET /items/average-price endpoint, with a test"}'
```

Both jobs ended in `verified` with tests passing. Neither `memory_recalled` event had a `brief` or a `reply_unexpected` field. The listing two minutes after Dave's job, trimmed:

```text
=== actor dev-carol
  /prefs/dev-carol/  (1 records)
    [developer_preferences (USER_PREFERENCE)] 22:47:35 {"context":"Writing or reviewing code, ...","preference":"Always wants a docstring on every function.",...
  /facts/dev-carol/  (2 records)
    [repo_facts (SEMANTIC)] 22:47:33 The user always wants a docstring on every function.
    [repo_facts (SEMANTIC)] 22:47:33 The user wants a GET /items/total endpoint that returns {"total": sum of prices}, along with a test for it.

=== actor dev-dave
  /prefs/dev-dave/  (0 records)
  /facts/dev-dave/  (1 records)
    [repo_facts (SEMANTIC)] 22:48:33 The user requested a change adding a GET /items/average-price endpoint with a test.

=== actor repo:yadv-arvind_shop-api
  /facts/repo:yadv-arvind_shop-api/  (9 records)
    [repo_facts (SEMANTIC)] 22:32:57 The user always wants type hints in code and one test per endpoint.
    ...
    [repo_facts (SEMANTIC)] 22:48:21 The user requested a change to yadv-arvind/shop-api to add a GET /items/total endpoint with a test on 2026-11-30. The change was verified ...
    [repo_facts (SEMANTIC)] 22:49:24 The user requested a change to the repository yadv-arvind/shop-api to implement a GET /items/average-price endpoint with a test on 2026-11-30. The change was verified ...
  /episodes/repo:yadv-arvind_shop-api/  (5 records)
    [attempts (EPISODIC)] 22:48:30 {"situation":"The user asked for a change to a shop API repository: adding a DELETE /items endpoint that removes every item, together with a test. ...
    [attempts (EPISODIC)] 22:50:14 {"situation":"A user submitted a change request to a shop API repository asking for a new GET /items/cheapest endpoint along with a test. ...
    [attempts (EPISODIC)] 22:50:17 {"title":"Verifying Warnings After Passing Test Suite Runs","use_cases":"Goals asking to implement or modify a code change ...
```

What the listing shows:

- **No new leak.** Carol's docstring preference is under her own actor only. The repository facts from her job describe the endpoint and its result, with no docstring. The type-hint fact from 22:32:57 is the old leak, written before the fix.
- **No invented preference.** Dave has no preference records. His one fact is his own request.
- **Episodes are slow.** The `attempts` records are for the DELETE and cheapest jobs from the first run, written about 15 minutes after those sessions' last events. Records with a `title` and `use_cases` are reflections across episodes.

The fixes stop new leaks. They do not remove records already extracted. To start clean, delete the stack and deploy again, which deletes the memory with its records.

## The coder looped past its attempt limit

The first try at Experiment 2 asked for rate limiting. The coder imported `fastapi_limiter`, which the sandbox cannot install, and rewrote and retested the same files for six minutes: 37 file writes and 19 failed test runs on the first task. Its prompt says to stop after 4 attempts, and Nova Pro ignored it. The runtime session was then terminated mid-job, and the log shows only `Session terminated, killing shell`. The job never reached its failure handler, so no episode was recorded, and its Code Interpreter session stayed open until it was stopped by hand.

| Fix | Where |
|:----|:------|
| A hook on the coder allows 4 test runs and 30 tool calls per task, then cancels the next tool call and stops the coder with the last test result. The run emits `task_limit_reached`. | `limits.TaskBudget` |
| A hook on every agent fails the job at the next model call once it has run 600 seconds. The job ends through the usual failure path, so the episode is recorded and the sandbox stops. | `limits.Deadline` |

Checked offline, a Nova Pro agent told never to give up stopped at 4 test runs with `stop_reason: cancelled`, and the deadline raised `JobTimeout`. Rerun on the deployed stack, the same request ended in 69 seconds without reaching a limit. The model took a different path, and the check failed the job. Why the runtime session was terminated while it reported busy is not yet known.

## Episodes reflect on the agent's own steps

`EPISODIC` reflects on whatever an actor's events show. The intake agent's events are the developer's request and its reply, so Alice's reflections describe the intake step itself: "Restating Requests and Preferences as a Brief" from before the fix, and "Acknowledgment-Only Responses to Development Change Requests" after it. They are not about Alice. The session manager does not retrieve `/episodes/` for developers, so these records are stored but never reach a prompt. The repository's reflections are useful conventions, such as "Fixed Routes Before Parameterized Routes in FastAPI", because its events are about the code.

## Remaining risk

Some risk remains. The planner writes the task titles, and a title could still name a preference, such as "Add endpoint with type hints". The intake reply is saved before the code sees it, so `reply_unexpected` reports a bad reply but cannot stop it from being stored.
