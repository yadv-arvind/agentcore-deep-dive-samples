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

Ask for rate limiting, then reject the result as a repository convention:

```bash
agentcore invoke --session-id memory-session-alice-000000000000000010 --stream '{"action":"run","developer":"dev-alice","request":"Add rate limiting to POST /items, with a test"}'

agentcore invoke --session-id memory-session-alice-000000000000000010 '{"action":"feedback","developer":"dev-alice","scope":"repo","text":"I rejected the rate limiting change because it added a dependency. Rate limiting in shop-api must use only the standard library."}'
```

Wait for the extraction time from Step 3, then ask again in a new session, as another developer:

```bash
agentcore invoke --session-id memory-session-bob-00000000000000000002 --stream '{"action":"run","developer":"dev-bob","request":"Add rate limiting to POST /items, with a test"}'
```

Expect the rejection in `conventions`, and a spec that uses no new package. The `feedback_recorded` event names both actors, and its `history_restored` counts the intake messages restored from the earlier job in the same session.

## Experiment 3: write, then read at once

Record a lesson and query for it in the same second:

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time --interval 1
```

The first polls print `0 records`. This is why a job never sees the lessons and episode it wrote itself, and why a test that writes and then reads at once fails. Record the time it takes for the blog post.
