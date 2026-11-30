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
> The stack synthesizes with `agentcore deploy --dry-run`, and the new code was checked offline. Nothing in this folder has run against a real memory yet, so this README shows no sample output. Steps 2 to 5 are untested. Record what you see when you run them.

## Overview

- **The same agents and sandbox.** `02-code-interpreter` copied to this folder and deployed as its own stack, `AgentCore-memory-default`.
- **One memory, three strategies.** `agentcore.json` declares `devagent_memory` with `SEMANTIC`, `USER_PREFERENCE` and `EPISODIC` strategies. The stack passes its ID to the runtime as `MEMORY_DEVAGENT_MEMORY_ID`.
- **Two kinds of actor.** A developer is an actor, such as `dev-alice`. The repository is a second, synthetic actor, `repo:yadv-arvind_shop-api`. Preferences are stored under the developer and conventions under the repository.
- **The developer side runs itself.** A small intake agent carries `AgentCoreMemorySessionManager`. It saves the developer's request as an event and injects that developer's preferences before each model call.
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

A new memory takes a few minutes to become `ACTIVE`. Note its ID from `agentcore status`, and export it for the local run and the script:

```bash
export AWS_REGION=<your-region>
export MEMORY_DEVAGENT_MEMORY_ID=<memory-id>
```

### 3. Measure extraction time

The script writes one preference event for a throwaway actor, then polls until the `USER_PREFERENCE` strategy has written a record from it.

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time
```

Note the time it prints. Records appear seconds to a minute after an event, so a job never sees what it wrote itself. Leave at least that long between jobs in Step 4.

### 4. Run three jobs as one developer

Each job uses its own session ID. The first states a preference in the request, the later ones do not.

```bash
agentcore invoke --session-id memory-session-alice-000000000000000001 --stream '{"action":"run","developer":"dev-alice","request":"Add a GET /items/count endpoint that returns {\"count\": n}, with a test. I always want type hints and one test per endpoint."}'

agentcore invoke --session-id memory-session-alice-000000000000000002 --stream '{"action":"run","developer":"dev-alice","request":"Add a DELETE /items endpoint that removes every item, with a test"}'

agentcore invoke --session-id memory-session-alice-000000000000000003 --stream '{"action":"run","developer":"dev-alice","request":"Add a GET /items/cheapest endpoint, with a test"}'
```

Look at the `memory_recalled` event in each run. In the first, `preferences` and `conventions` are empty. From the second on, `preferences` holds what the first request said, and `conventions` holds what the earlier jobs recorded.

To run locally instead, start the dev server with the variables from Step 2 exported, and send the same payloads with the curl from [`02-code-interpreter`](../02-code-interpreter/README.md#2-run-it-locally):

```bash
agentcore dev --skip-deploy
```

### 5. List the records

```bash
uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py list
```

The script prints each actor's records by namespace, labelled with the strategy that wrote each: `developer_preferences (USER_PREFERENCE)`, `repo_facts (SEMANTIC)` or `attempts (EPISODIC)`.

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

It saves every message, including tool calls and their results, as JSON. Attached to the planner or the coder, that would send file contents and pytest output to the strategies as if the developer had said them. So the sample gives the session manager to a separate intake agent with no tools. Its events hold only the developer's request and a short reply.

`main.py` reads the injected `<user_context>` back out of the intake agent's messages and reports it as `preferences` in the `memory_recalled` event.

### The repository side: explicit calls

| When | What | Code |
|:-----|:-----|:-----|
| Before planning | Retrieve facts and episode reflections for the repository, using the request as the query | `Memory.recall_conventions` |
| Each coder task | Append the recalled preferences and conventions to the task | `tools/implement_task.py` |
| During a task | The coder may look up conventions or record one lesson | `tools/repo_memory.py` |
| After the check | Write the request and the outcome, including problems and reviewer rejections | `Memory.record_episode` |

The episode record runs in code after `verify.py`, so the repository learns from every job, including failed ones, whether or not the model calls a tool.

### Why short-term memory is still needed

A Runtime session keeps state in its microVM, but only until the idle timeout or the session's maximum lifetime. Memory events outlive both. A new intake agent in the same session restores its history from them, and `history_restored` in the `memory_recalled` and `feedback_recorded` events counts those messages. Events are also the only input to the long-term strategies.

### New events and actions

| Event or action | Meaning |
|:----------------|:--------|
| `memory_ready` | The memory ID, the developer and the repository actor |
| `memory_off` | `MEMORY_DEVAGENT_MEMORY_ID` is not set. The job runs without memory. |
| `memory_recalled` | Restored history, the developer's preferences, the repository's conventions and the intake brief |
| `conventions_looked_up` | The coder called `recall_repo_conventions`, and how many records it found |
| `lesson_recorded` | The coder called `record_repo_lesson` |
| `episode_recorded` | The job's outcome was written to the repository actor |
| `memory_error` | A memory call failed. The job carries on without it. |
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
| `settings.py`, `resources.yaml` | A `memory` section, and `MEMORY_DEVAGENT_MEMORY_ID` |
| `scripts/memory_records.py` | New. Replaces `probe_sandbox.py`, which stays in `02-code-interpreter`. |

## Experiments

[`docs/experiments.md`](docs/experiments.md) has three experiments to run once Step 4 works.

| Experiment | What it shows |
|:-----------|:--------------|
| A second developer | `dev-bob` gets the repository's conventions and none of `dev-alice`'s preferences |
| A rejected approach | Feedback with `"scope": "repo"` steers the next attempt at the same change |
| Write, then read at once | A record is not retrievable right after its event |

## Configuration

| Setting | Where | Description |
|:--------|:------|:------------|
| `MEMORY_DEVAGENT_MEMORY_ID` | environment | The memory's ID. The stack sets it on the runtime. Set it yourself for local runs. Without it, jobs run with memory off. |
| `memory.repo` | `app/devagent/resources.yaml` | The repository the snapshot came from, `yadv-arvind/shop-api` |
| `memory.default_developer` | `app/devagent/resources.yaml` | The developer when the payload names none, `dev-alice` |
| `memory.*_namespace` | `app/devagent/resources.yaml` | Namespace templates. They must match `agentcore.json`. |
| `memory.top_k`, `memory.relevance_score` | `app/devagent/resources.yaml` | Records per retrieval, `6`, and the score below which a record is dropped, `0.3` |
| `eventExpiryDuration` | `agentcore/agentcore.json` | Days an event is kept, `30` |

The `code_interpreter` settings are unchanged from [`02-code-interpreter`](../02-code-interpreter/README.md#configuration).

## Troubleshooting

### Issue: `memory_off` with `MEMORY_DEVAGENT_MEMORY_ID is not set`
**Solution**: On a local run, export the memory ID from Step 2 before you start `agentcore dev`. On the deployed runtime, check that the deploy finished and that `agentcore status` shows the memory.

### Issue: `memory_recalled` is always empty
**Solution**: Extraction is asynchronous. Wait for the time Step 3 measured, then list the records. If the list is empty too, compare the namespace templates in `resources.yaml` with those in `agentcore.json`. A namespace that does not match returns nothing, with no error.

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
- **Compare** → run the same request against [`02-code-interpreter`](../02-code-interpreter/) and see what the recalled notes change in the spec.

## Additional resources

- [AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html)
- [bedrock-agentcore SDK for Python](https://github.com/aws/bedrock-agentcore-sdk-python)
- [Strands Agents: context management](https://strandsagents.com/docs/user-guide/concepts/agents/context-management/)
- [AgentCore CLI on GitHub](https://github.com/aws/agentcore-cli)
