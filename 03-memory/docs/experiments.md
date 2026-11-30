# Memory experiments

Experiments for the deployed [`03-memory`](../README.md) sample: who sees which records, how a rejected approach steers the next attempt, and why a write cannot be read back at once. Run them after [Step 4](../README.md#4-run-three-jobs-as-one-developer), with `AWS_REGION` and `MEMORY_DEVAGENT_MEMORY_ID` exported.

## Experiment 1: a second developer

Run a job as `dev-bob` on the same repository:

```bash
agentcore invoke --session-id memory-session-bob-00000000000000000001 --stream '{"action":"run","developer":"dev-bob","request":"Add a GET /items/most-expensive endpoint, with a test"}'
```

In `memory_recalled`, expect `conventions` to hold what `dev-alice`'s jobs recorded, and `preferences` to be empty. Then list both developers and the repository:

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

Expect the rejection in `conventions`, and a spec that uses no new package. The `feedback_recorded` reply names both actors, and its `history_restored` counts the intake messages restored from the earlier job in the same session.

## Experiment 3: write, then read at once

Record a lesson and query for it in the same second:

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time --interval 1
```

The first polls print `0 records`. This is why a job never sees the lessons and episode it wrote itself, and why a test that writes and then reads at once fails. Record the time it takes for the blog post.
