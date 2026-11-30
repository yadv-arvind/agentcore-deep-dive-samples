# Remember developers and repositories with AgentCore Memory

Give the coding agents from [`02-code-interpreter`](../02-code-interpreter/) durable memory with [Amazon Bedrock AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html). Each developer's preferences stay private to that developer, and each repository's conventions are shared by everyone who works on it.

| Information | Details |
|:------------|:--------|
| Type        | Feature demo |
| Language    | Python 3.12 locally, `PYTHON_3_14` on Runtime |
| Framework   | Strands Agents (`strands-agents` 1.62.x), `bedrock-agentcore` 1.25.x |
| Model       | Amazon Nova Pro (`us.amazon.nova-pro-v1:0`) on Amazon Bedrock |
| Components  | AgentCore Runtime, AgentCore Code Interpreter, AgentCore Memory |
| Complexity  | Intermediate |

> [!NOTE]
> Every step and experiment was run against a deployed stack, and their output is shown here and in [`docs/experiments.md`](docs/experiments.md). The run found that a developer's preference could reach the shared repository memory, and that the intake agent could invent preferences. Both are fixed. The output in Steps 4 and 5 is from before the fixes, and [What the run found](docs/findings.md) has a deployed run after them.

## Overview

- **The same agents and sandbox.** `02-code-interpreter` copied to this folder and deployed as its own stack, `AgentCore-memory-default`.
- **One memory, three strategies.** `agentcore.json` declares `devagent_memory` with `SEMANTIC`, `USER_PREFERENCE` and `EPISODIC` strategies. The stack passes its ID to the runtime as `MEMORY_DEVAGENT_MEMORY_ID`.
- **Two kinds of actor.** A developer is an actor, such as `dev-alice`. The repository is a second, synthetic actor, `repo:yadv-arvind_shop-api`. Preferences are stored under the developer and conventions under the repository.
- **The developer side runs itself.** A small intake agent carries `AgentCoreMemorySessionManager`. It saves the developer's request as an event and retrieves that developer's preferences before its model call. It only replies `Noted.`
- **The repository side is explicit.** `main.py` recalls the repository's conventions before planning and records each job's outcome after the check. The coder gets two tools, `recall_repo_conventions` and `record_repo_lesson`.

## Architecture

```
client (agentcore invoke --session-id <id>, payload names the developer)
   │
   ▼
AgentCore Runtime session
   └─ main.py: background job
        intake agent ── session manager ──► events and retrieval for actor dev-alice
        recall conventions ───────────────► retrieval for actor repo:yadv-arvind_shop-api
        planner / orchestrator / coder / reviewer, with the recalled notes
        coder tools: recall_repo_conventions, record_repo_lesson
        after verify.py: record the episode ─► event for actor repo:yadv-arvind_shop-api
              │
              ▼
AgentCore Memory: devagent_memory
   events (short-term) ──► strategies, in the background ──► records (long-term)
     /prefs/{actorId}/                      developer_preferences (USER_PREFERENCE)
     /facts/{actorId}/                      repo_facts (SEMANTIC)
     /episodes/{actorId}/{sessionId}/       attempts (EPISODIC), reflections in /episodes/{actorId}/
```

| Component | Purpose |
|:----------|:--------|
| `agentcore/agentcore.json` | The `devagent_memory` resource, its strategies and their namespace templates |
| `app/devagent/memory.py` | `Memory`: the session manager for the developer, recall and events for the repository |
| `app/devagent/agents/intake.py` | A tool-free agent that carries the session manager |
| `app/devagent/tools/repo_memory.py` | The coder's `recall_repo_conventions` and `record_repo_lesson` tools |
| `app/devagent/tools/implement_task.py` | Appends the recalled notes to every coder task, in code |
| `app/devagent/limits.py` | Stops the coder after a fixed number of test runs per task, and fails a job that runs too long |
| `app/devagent/main.py` | The `recalling` step, the episode record and the `feedback` action |
| `scripts/memory_records.py` | Lists records by strategy, and times extraction |

## Prerequisites

| Requirement | Version | Install |
|:------------|:--------|:--------|
| Python | 3.12 (tested) | [python.org](https://www.python.org/downloads/) |
| uv | any current version | `brew install uv` or [astral.sh/uv](https://astral.sh/uv) |
| Node.js | v26.0.0 (tested with `01-runtime`) | [nodejs.org](https://nodejs.org/) |
| AgentCore CLI | 0.31.1 (`--dry-run` tested) | `npm install -g @aws/agentcore@0.31.1` |
| AWS CLI | any current version | [Install the AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |

- AWS credentials, Amazon Nova Pro model access in a US region and a CDK-bootstrapped account and region, as in [`01-runtime`](../01-runtime/README.md#prerequisites).
- The Code Interpreter permissions from [`02-code-interpreter`](../02-code-interpreter/README.md#prerequisites) for local runs.
- For local runs and the script, your own credentials also need `bedrock-agentcore:CreateEvent`, `ListEvents`, `RetrieveMemoryRecords`, `ListMemoryRecords` and `GetMemory`. The deployed runtime gets them from the stack.

```bash
agentcore --version
aws sts get-caller-identity
```

## Quick start

Run these from `03-memory`. Step 2 creates AWS resources. Unlike `02-code-interpreter`, you deploy before running locally, because the local job needs a real memory.

### 1. Set the deployment target and install the CDK dependencies

```bash
cd 03-memory
cp agentcore/aws-targets.example.json agentcore/aws-targets.json
# Edit agentcore/aws-targets.json: set account to your 12-digit account ID and region

cd agentcore/cdk
npm install
cd ../..
```

### 2. Deploy the memory and the runtime

```bash
# Check that the project builds and synthesizes. Nothing is created.
agentcore deploy --dry-run

# Create the stack AgentCore-memory-default
agentcore deploy -v
agentcore status
```

A new memory takes a few minutes to become `ACTIVE`. Its ID is the deployed name plus a suffix, `memory_devagent_memory-<suffix>`. Note it from `agentcore status`, or list it:

```bash
aws bedrock-agentcore-control list-memories --region <your-region> --query "memories[].[id,status]" --output table
```

Export it for the local run and the script:

```bash
export AWS_REGION=<your-region>
export MEMORY_DEVAGENT_MEMORY_ID=<memory-id>
```

### 3. Measure extraction time

The script writes one preference event for a throwaway actor, then polls until the `USER_PREFERENCE` strategy has written a record from it.

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time
```

In the run for this README, the record appeared after about 74 seconds. [Experiment 3](docs/experiments.md#experiment-3-write-then-read-at-once) shows the output.

Leave at least that long between jobs in Step 4. A job never sees what it wrote itself. In the jobs below, every record appeared 60 to 75 seconds after its event.

### 4. Run three jobs as one developer

Each job uses its own session ID. The first states a preference in the request, the later ones do not.

```bash
agentcore invoke --session-id memory-session-alice-000000000000000001 --stream '{"action":"run","developer":"dev-alice","request":"Add a GET /items/count endpoint that returns {\"count\": n}, with a test. I always want type hints and one test per endpoint."}'

agentcore invoke --session-id memory-session-alice-000000000000000002 --stream '{"action":"run","developer":"dev-alice","request":"Add a DELETE /items endpoint that removes every item, with a test"}'

agentcore invoke --session-id memory-session-alice-000000000000000003 --stream '{"action":"run","developer":"dev-alice","request":"Add a GET /items/cheapest endpoint, with a test"}'
```

Look at the `memory_recalled` event in each run. You should see events like these, trimmed, with the memory ID redacted. The run predates the fixes in [What the run found](docs/findings.md), so its events carry a `brief` field that the current code no longer emits. The lines are decoded from the stream, as in `02-code-interpreter`.

Job 1 starts from an empty memory, and the coder records one lesson. It took about 40 seconds:

```text
{"event": "memory_ready", "memory_id": "memory_devagent_memory-<suffix>", "developer": "dev-alice", "repo_actor": "repo:yadv-arvind_shop-api"}
{"event": "memory_recalled", "history_restored": 0, "preferences": [], "conventions": [], "brief": "... Developer Preferences:\n- Always include type hints.\n- Include one test per endpoint."}
{"event": "spec_ready", "tasks": ["Add GET /items/count endpoint", "Add test for GET /items/count endpoint"]}
{"event": "lesson_recorded", "lesson": "Tests use FastAPI's TestClient and reset _items in each test."}
{"event": "verified", "ok": true, "problems": [], "files": {"app/main.py": {"added": 5, "deleted": 0}, "tests/test_items.py": {"added": 8, "deleted": 0}}, "tests_before": 6, "tests_after": 7}
{"event": "episode_recorded", "actor": "repo:yadv-arvind_shop-api"}
{"event": "done", "verified": true}
```

Job 2 started 49 seconds after job 1 ended. It recalls Alice's preferences but no conventions:

```text
{"event": "memory_recalled", "history_restored": 0, "preferences": ["{\"context\":\"Implementing new API routes\",\"preference\":\"Include exactly one test for each endpoint\",...}", "{\"context\":\"Writing or modifying Python code\",\"preference\":\"Always include type hints\",...}", "The user wants one test per endpoint.", "The user always wants type hints in code."], "conventions": []}
{"event": "changes", "diff": "+@app.delete(\"/items\")\n+def delete_all_items() -> dict[str, str]: ..."}
{"event": "verified", "ok": true, "problems": [], "tests_before": 6, "tests_after": 7}
```

Job 3 recalls both:

```text
{"event": "memory_recalled", "history_restored": 0, "preferences": ["The user wants one test per endpoint.", "The user requested adding a DELETE /items endpoint that removes every item, along with a test for it (recorded 2026-11-30T17:02:46.559Z).", "The user always wants type hints in code.", ...], "conventions": ["The user requested a change to yadv-arvind/shop-api to add a GET /items/count endpoint that returns {\"count\": n}, with a test.", "The GET /items/count change to yadv-arvind/shop-api was verified, with tests passing ...", "The user's repository yadv-arvind/shop-api has tests that use FastAPI's TestClient and reset _items in each test.", "The user always wants type hints in code and one test per endpoint."]}
{"event": "changes", "diff": "+@app.get(\"/items/cheapest\")\n+def get_cheapest_item() -> Item: ..."}
{"event": "verified", "ok": true, "problems": [], "tests_before": 6, "tests_after": 7}
```

What the output shows:

- **Preferences carry over.** Job 2 did not mention type hints or tests, and its `preferences` list both from memory. Every endpoint across the three jobs has a return type and one new test.
- **The extraction delay is real.** Job 1's preference events were extracted in about 63 seconds, before job 2 recalled. Its episode was written 7 seconds before the job ended and extracted about 62 seconds later. That was 10 seconds after job 2's recall, so job 2 got no conventions.
- **The coder's lesson reached the next job.** "Tests use FastAPI's TestClient and reset `_items` in each test" was recorded in job 1 and recalled as a convention in job 3.
- **Both preference strategies store the same thing.** `USER_PREFERENCE` writes JSON with a context and categories, and `SEMANTIC` writes the same preference as a sentence. The session manager retrieves both namespaces, so each preference arrives twice. The `SEMANTIC` strategy also stored the job 2 request itself as a fact about Alice.
- **`history_restored` is 0.** Each job used a new session, so there was no earlier conversation to restore.

To run locally instead, start the dev server with the variables from Step 2 exported, and send the same payloads with the curl from [`02-code-interpreter`](../02-code-interpreter/README.md#2-run-it-locally):

```bash
agentcore dev --skip-deploy
```

### 5. List the records

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py list
```

The script prints each actor's records by namespace, labelled with the strategy that wrote each: `developer_preferences (USER_PREFERENCE)`, `repo_facts (SEMANTIC)` or `attempts (EPISODIC)`. This listing ran after job 3, trimmed to 120 characters a record:

```text
=== actor dev-alice

  /prefs/dev-alice/  (2 records)
    [developer_preferences (USER_PREFERENCE)] 22:32:22 {"context":"Implementing new API routes","preference":"Include exactly one test for each endpoint",...
    [developer_preferences (USER_PREFERENCE)] 22:32:22 {"context":"Writing or modifying Python code","preference":"Always include type hints",...

  /facts/dev-alice/  (3 records)
    [repo_facts (SEMANTIC)] 22:32:20 The user always wants type hints in code.
    [repo_facts (SEMANTIC)] 22:32:20 The user wants one test per endpoint.
    [repo_facts (SEMANTIC)] 22:33:55 The user requested adding a DELETE /items endpoint that removes every item, along with a test ...

  /episodes/dev-alice/  (0 records)

=== actor repo:yadv-arvind_shop-api

  /prefs/repo:yadv-arvind_shop-api/  (1 records)
    [developer_preferences (USER_PREFERENCE)] 22:32:57 {"context":"Adding or modifying endpoints and tests in the yadv-arvind/shop-api repository","preference":"Always wants type hints and one test per endpoint",...

  /facts/repo:yadv-arvind_shop-api/  (5 records)
    [repo_facts (SEMANTIC)] 22:32:57 The user always wants type hints in code and one test per endpoint.
    [repo_facts (SEMANTIC)] 22:32:57 The user requested a change to yadv-arvind/shop-api to add a GET /items/count endpoint ...
    [repo_facts (SEMANTIC)] 22:32:57 The GET /items/count change to yadv-arvind/shop-api was verified, with tests passing ...
    [repo_facts (SEMANTIC)] 22:32:57 The user's repository yadv-arvind/shop-api has tests that use FastAPI's TestClient and reset _items in each test.
    [repo_facts (SEMANTIC)] 22:34:30 The user requested a change to yadv-arvind/shop-api to add a DELETE /items endpoint ...

  /episodes/repo:yadv-arvind_shop-api/  (0 records)
```

Matching each record to its strategy:

- **`USER_PREFERENCE`** wrote one record per preference for Alice. It also wrote one for the repository actor, because job 1's episode repeated her request.
- **`SEMANTIC`** wrote Alice's preferences again as sentences, and wrote each repository episode as facts: what was asked, and that it was verified.
- **`EPISODIC`** had written nothing for either actor at the time of this listing, a few minutes after the last job, so conventions came from `SEMANTIC` only. Its records appeared about 15 minutes after each session's last event. [What the run found](docs/findings.md) shows them.

## How it works

### Two actors

A developer's preferences belong to that person. A repository's conventions belong to the codebase and help every developer who works on it. Memory has no built-in notion of either, only actor IDs and namespaces, so the sample uses two actor IDs per job:

| Actor | Example | What is stored | Who reads it |
|:------|:--------|:---------------|:-------------|
| Developer | `dev-alice` | The intake agent's turns, so the developer's own words | Only jobs that run as `dev-alice` |
| Repository | `repo:yadv-arvind_shop-api` | Each job's outcome, coder lessons, and feedback with `scope` `repo` | Every job on this repository |

`memory.repo_actor()` replaces `/` with `_`. The namespace templates end in `/{actorId}/`, and retrieval matches by path prefix, so a slash inside an actor ID would nest one repository's records inside another's.

The isolation is in the application, not in IAM. The runtime's role can read every namespace in the memory. A later module scopes access with the `bedrock-agentcore:namespace` condition key.

### The developer side: the session manager

`AgentCoreMemorySessionManager` hooks into a Strands agent. It saves every message as an event for the configured actor and session. Before each model call it retrieves records from the namespaces in its `retrieval_config` and inserts them into the user message inside `<user_context>`.

It saves every message, including tool calls and their results, as JSON. Attached to the planner or the coder, that would send file contents and pytest output to the strategies as if the developer had said them. So the sample gives the session manager to a separate intake agent with no tools. Its events hold only the developer's request and the reply `Noted.` The reply carries nothing because it is saved too: an earlier version wrote a brief that summarised preferences, and Nova Pro invented some.

`main.py` reads the injected `<user_context>` back out of the intake agent's messages and reports it as `preferences` in the `memory_recalled` event.

### The repository side: explicit calls

| When | What | Code |
|:-----|:-----|:-----|
| Before planning | Retrieve facts and episode reflections for the repository, using the request as the query | `Memory.recall_conventions` |
| Each coder task | Append the recalled preferences and conventions to the task | `tools/implement_task.py` |
| During a task | The coder may look up conventions or record one lesson | `tools/repo_memory.py` |
| After the check | Write the spec's task titles and the outcome, including problems and reviewer rejections. Not the request, which can hold the developer's own preferences. | `Memory.record_episode` |

The episode record runs in code after `verify.py`, so the repository learns from every job, including failed ones, whether or not the model calls a tool.

### Why short-term memory is still needed

A Runtime session keeps state in its microVM, but only until the idle timeout or the session's maximum lifetime. Memory events outlive both. A new intake agent in the same session restores its history from them, and `history_restored` in the `memory_recalled` and `feedback_recorded` events counts those messages. In [Experiment 2](docs/experiments.md#experiment-2-a-rejected-approach), feedback sent after the job's microVM was gone, when `status` returned `unknown`, still restored 2 messages: the request and the reply. Events are also the only input to the long-term strategies.

### New events and actions

| Event or action | Meaning |
|:----------------|:--------|
| `memory_ready` | The memory ID, the developer and the repository actor |
| `memory_off` | `MEMORY_DEVAGENT_MEMORY_ID` is not set. The job runs without memory. |
| `memory_recalled` | Restored history, the developer's preferences and the repository's conventions. `reply_unexpected` when the intake agent said more than `Noted.` |
| `conventions_looked_up` | The coder called `recall_repo_conventions`, and how many records it found |
| `lesson_recorded` | The coder called `record_repo_lesson` |
| `episode_recorded` | The job's outcome was written to the repository actor |
| `memory_error` | A memory call failed. The job carries on without it. |
| `task_limit_reached` | The coder used its test runs or tool calls for one task and was stopped. The orchestrator gets the last test result. |
| `feedback` action | Saves feedback for the developer, and with `"scope": "repo"` also for the repository. Returns `feedback_recorded`. |

### What changed from `02-code-interpreter`

| File | Difference |
|:-----|:-----------|
| `agentcore.json` | Project `memory`, runtime `memory_devagent_sb`, and the `devagent_memory` memory |
| `memory.py`, `agents/intake.py`, `tools/repo_memory.py` | New |
| `main.py` | `developer` in the payload, the `recalling` status, the episode record and the `feedback` action |
| `agents/coder.py` | The two memory tools, and a prompt line about task notes and lessons |
| `tools/implement_task.py` | Appends the recalled notes to the task |
| `progress.py` | Emits `lesson_recorded` and `conventions_looked_up` |
| `limits.py` | New. The per-task budget and the job time limit, enforced by hooks instead of the prompt. |
| `settings.py`, `resources.yaml` | A `memory` section, and `MEMORY_DEVAGENT_MEMORY_ID` |
| `scripts/memory_records.py` | New. Replaces `probe_sandbox.py`, which stays in `02-code-interpreter`. |

## Experiments

[`docs/experiments.md`](docs/experiments.md) has three experiments to run once Step 4 works.

| Experiment | What it shows |
|:-----------|:--------------|
| A second developer | `dev-bob` gets the repository's conventions and none of `dev-alice`'s preferences |
| A rejected approach | Feedback with `"scope": "repo"` steers the next attempt at the same change |
| Write, then read at once | A record is not retrievable right after its event |

## Extraction

Each strategy turns events into records in the background: a model extracts candidate records from new messages, then consolidation merges each with related records already in the namespace. `EPISODIC` also reflects across finished episodes. [`docs/extraction.md`](docs/extraction.md) has the pipeline, what the runs showed and how to customize it.

### Built-in strategies

AgentCore Memory has four built-in strategies for long-term memory. Add them with `agentcore add memory --strategies`, or in `agentcore.json`. This sample uses three.

| Strategy | What it extracts | Steps | Record example from this sample's runs | In this sample |
|:---------|:-----------------|:------|:---------------------------------------|:---------------|
| `SEMANTIC` | Facts and knowledge stated in the conversation | Extraction, consolidation | "The user's repository yadv-arvind/shop-api has tests that use FastAPI's TestClient and reset _items in each test." | `repo_facts`, in `/facts/{actorId}/` |
| `USER_PREFERENCE` | Preferences and choices, as JSON with a context and categories | Extraction, consolidation | `{"context":"Writing or modifying Python code","preference":"Always include type hints",...}` | `developer_preferences`, in `/prefs/{actorId}/` |
| `EPISODIC` | Episodes: the situation, intent, actions and outcome of each interaction. Reflections then draw lessons across episodes. | Extraction, consolidation, reflection | `{"title":"Fixed Routes Before Parameterized Routes in FastAPI",...}`, a reflection | `attempts`, episodes in `/episodes/{actorId}/{sessionId}/`, reflections in `/episodes/{actorId}/` |
| `SUMMARIZATION` | A running summary of each session | Consolidation | | Not used. A job's session holds one request, so there is little to summarize. |

How each one behaved in the runs:

- **`SEMANTIC`** stored facts about every actor, including each developer's requests. It is the source of the repository's conventions.
- **`USER_PREFERENCE`** stored each preference once per actor. `SEMANTIC` stored the same preference again as a sentence, so the session manager retrieves it twice.
- **`EPISODIC`** wrote records about 15 minutes after a session's last event, against 60 to 75 seconds for the others. Its reflections on the repository are useful conventions. Its reflections on a developer describe the intake step, not the developer.

### Customizing strategies

| You want to | Use | Notes |
|:------------|:----|:------|
| Pick strategies, names and namespaces | Built-in strategies in `agentcore.json` | What this sample does |
| Add instructions to extraction, consolidation or reflection, or change the model | An override strategy, through the SDK or `UpdateMemory` | Appends up to 30,000 characters to the built-in prompt. CLI 0.31.1 cannot declare it in `agentcore.json`. |
| Run your own extraction, for example with redaction first | A self-managed strategy | Memory triggers your pipeline through SNS and S3, and you write records with `BatchCreateMemoryRecords` |

In the runs, records took 60 to 75 seconds, `EPISODIC` about 15 minutes, and consolidation merged three events into one convention.

## Data storage and security

Short-term events and long-term records are stored inside AgentCore Memory, in the memory's region. You cannot point them at your own storage. [`docs/data-and-security.md`](docs/data-and-security.md) has the full notes.

| Question | Answer | In this sample |
|:---------|:-------|:---------------|
| Where is the data? | Storage managed by the service, reachable only through the Memory APIs | `devagent_memory` in your region |
| How are records stored and searched? | Long-term records are embedded as vectors. `RetrieveMemoryRecords` ranks them by the cosine similarity of embedding vectors. AWS does not name the vector store or the embedding model, and documents no setting to choose either. Short-term events are not embedded: you list them by session. | `relevance_score: 0.3` drops weak matches. A score is not a percentage match. |
| Can I set retention? | Events: `eventExpiryDuration`, 3 to 365 days. Records: `recordExpiryDurationDays` per strategy. | Events 30 days. Records not set. |
| Is it encrypted at rest? | Yes, by default. `encryptionKeyArn` sets a customer managed KMS key. | Default key |
| Who can read it? | IAM, optionally scoped to namespaces with `bedrock-agentcore:namespace` | Not scoped. Separation between developers is application logic. |
| Is there tokenization or PII redaction? | No. Redact or tokenize before `CreateEvent`, for example with Amazon Bedrock Guardrails sensitive information filters or your own token vault. | None. Text enters through the intake agent and the three `record_*` methods in `memory.py`. |

> [!IMPORTANT]
> Whatever an event contains is stored and sent to the extraction model. Do not send secrets, credentials or personal data to this sample's agents unless you add a redaction step first.

## Configuration

| Setting | Where | Description |
|:--------|:------|:------------|
| `MEMORY_DEVAGENT_MEMORY_ID` | environment | The memory's ID. The stack sets it on the runtime. Set it yourself for local runs. Without it, jobs run with memory off. |
| `memory.repo` | `app/devagent/resources.yaml` | The repository the snapshot came from, `yadv-arvind/shop-api` |
| `memory.default_developer` | `app/devagent/resources.yaml` | The developer when the payload names none, `dev-alice` |
| `memory.*_namespace` | `app/devagent/resources.yaml` | Namespace templates. They must match `agentcore.json`. |
| `memory.top_k`, `memory.relevance_score` | `app/devagent/resources.yaml` | Records per retrieval, `6`, and the score below which a record is dropped, `0.3` |
| `limits.max_test_runs_per_task`, `limits.max_tool_calls_per_task` | `app/devagent/resources.yaml` | The coder's budget for one task, `4` test runs and `30` tool calls |
| `limits.job_timeout_seconds` | `app/devagent/resources.yaml` | The longest a job may run, `600`. Past it, the job fails at the next model call. |
| `eventExpiryDuration` | `agentcore/agentcore.json` | Days an event is kept, `30` |

The `code_interpreter` settings are unchanged from [`02-code-interpreter`](../02-code-interpreter/README.md#configuration).

## Troubleshooting

### Issue: `task_limit_reached`, or a job fails with `JobTimeout`
**Solution**: The request needs something the sandbox cannot provide, often a package it cannot install, and the coder kept retrying. Read the `tests_failed` events for the cause, then change the request or the sandbox. Raise the values in `limits` only for a change that is large but possible.

### Issue: `memory_off` with `MEMORY_DEVAGENT_MEMORY_ID is not set`
**Solution**: On a local run, export the memory ID from Step 2 before you start `agentcore dev`. On the deployed runtime, check that the deploy finished and that `agentcore status` shows the memory.

### Issue: `memory_recalled` is always empty
**Solution**: Extraction is asynchronous. Wait for the time Step 3 measured, then list the records. If the list is empty too, compare the namespace templates in `resources.yaml` with those in `agentcore.json`. A namespace that does not match returns nothing, with no error.

### Issue: `/episodes/...` has no records
**Solution**: The episodic strategy writes about 15 minutes after a session's last event, much later than the preference and fact strategies. List the records again later.

### Issue: `"developer" must be letters, digits ...`
**Solution**: The developer ID becomes a Memory actor ID. Use letters, digits, `-` and `_`, up to 64 characters.

### Issue: `AccessDeniedException` on `CreateEvent` or `RetrieveMemoryRecords`
**Solution**: Locally, your credentials need the actions in Prerequisites. On the runtime, the stack grants them to the execution role.

## Clean up

Remove the stack:

```bash
aws cloudformation delete-stack --stack-name AgentCore-memory-default --region <your-region>
```

This deletes the runtime, its execution role, the memory with all its events and records, and the memory's role. The CDK bootstrap resources remain, and so can the runtime's CloudWatch log group.

> [!WARNING]
> Deploying creates AWS resources, and model calls, sandbox sessions, memory events and strategy extraction cost money. Run the clean-up when you finish.

## Next steps

- **Break it on purpose** → work through the [experiments](docs/experiments.md).
- **Change what is remembered** → [extraction](docs/extraction.md): override prompts, models and self-managed strategies.
- **Before real data** → read [data storage and security](docs/data-and-security.md): retention, encryption keys, access and redaction.
- **See what a real run found** → [docs/findings.md](docs/findings.md): a preference leak and an invented preference, their fixes, and the episodic strategy's delay.
- **Compare** → run the same request against [`02-code-interpreter`](../02-code-interpreter/) and see what the recalled notes change in the spec.

## Additional resources

- [AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html)
- [bedrock-agentcore SDK for Python](https://github.com/aws/bedrock-agentcore-sdk-python)
- [Strands Agents: context management](https://strandsagents.com/docs/user-guide/concepts/agents/context-management/)
- [AgentCore CLI on GitHub](https://github.com/aws/agentcore-cli)
