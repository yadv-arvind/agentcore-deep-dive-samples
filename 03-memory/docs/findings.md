# What the run found

Findings from running the deployed [`03-memory`](../README.md) sample: a preference leak, an invented preference, and the episodic strategy's delay, with the fixes and a deployed run after them.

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

Some risk remains. The planner writes the task titles, and a title could still name a preference, such as "Add endpoint with type hints". The intake reply is saved before the code sees it, so `reply_unexpected` reports a bad reply but cannot stop it from being stored.
