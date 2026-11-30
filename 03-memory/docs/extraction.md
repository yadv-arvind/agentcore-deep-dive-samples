# How extraction works, and how to customize it

How AgentCore Memory turns [`03-memory`](../README.md)'s events into long-term records, what this sample's runs showed about it, and the three levels of control you have over it. Strategy names, fields and limits come from the `bedrock-agentcore` SDK and the service API model. The customization code below has not been run in this sample.

## The pipeline

Long-term memory is built only from events. Each strategy on the memory reads new events in the background and writes records into its own namespaces.

```
CreateEvent (actor, session, messages)
   │
   ▼
short-term memory: the event is stored, and readable at once with ListEvents
   │  in the background, per strategy
   ▼
extraction     a model reads the new messages and proposes candidate records
   │
   ▼
consolidation  each candidate is compared with related records already in the
   │           namespace, then added, merged into one, or dropped
   ▼
long-term record in the strategy's namespace, readable with RetrieveMemoryRecords
   │  EPISODIC only
   ▼
reflection     completed episodes are compared, and insights across them are
               written to the reflection namespace
```

| Strategy | Steps | What it keeps | In this sample |
|:---------|:------|:--------------|:---------------|
| `SEMANTIC` | extraction, consolidation | Facts | `repo_facts`, `/facts/{actorId}/` |
| `USER_PREFERENCE` | extraction, consolidation | Preferences, as JSON with a context and categories | `developer_preferences`, `/prefs/{actorId}/` |
| `SUMMARIZATION` | consolidation into a running summary per session | A summary of each session | Not used |
| `EPISODIC` | extraction, consolidation, reflection | Episodes: the situation, intent, actions and outcome. Reflections: lessons across episodes. | `attempts`, `/episodes/{actorId}/{sessionId}/`, reflections in `/episodes/{actorId}/` |

## What this sample's runs showed

| Behaviour | Evidence |
|:----------|:---------|
| Records are not readable at once | The `time` probe found nothing in 55 polls, then a record after 74 seconds |
| `SEMANTIC` and `USER_PREFERENCE` take about a minute | Every record in the runs appeared 60 to 75 seconds after its event |
| `EPISODIC` waits for the episode to end | Its records appeared about 15 minutes after a session's last event |
| Consolidation merges | Alice's failed rate-limiting episode, the coder's `fastapi-limiter` lesson and her feedback became one convention. The `TestClient` lesson, recorded twice, is stored once. |
| Two strategies can store the same thing | Alice's preference is stored by `USER_PREFERENCE` as JSON and by `SEMANTIC` as a sentence |
| Extraction keeps whatever it finds | A remark in a request became a repository fact. Requests became facts about a developer. Reflections described the intake step instead of the developer. |

## Customizing it

| Level | What you change | How |
|:------|:----------------|:----|
| 1. Built-in strategy | The type, name, description, namespace templates, and event expiry | `agentcore.json`. This is what the sample uses. |
| 2. Override strategy | Text appended to the built-in extraction, consolidation or reflection prompt, and the Bedrock model each step uses | A `customMemoryStrategy` with an override configuration, through the SDK or `UpdateMemory` |
| 3. Self-managed strategy | All of it. Memory decides when to run, and your own code extracts and writes the records. | A `customMemoryStrategy` with `selfManagedConfiguration`, plus your pipeline |

### Level 2: override strategies

Each override replaces nothing. It appends instructions of up to 30,000 characters to the built-in prompt, and can choose the model for that step.

| Override | Steps you can change |
|:---------|:--------------------|
| `semanticOverride` | `extraction`, `consolidation` |
| `userPreferenceOverride` | `extraction`, `consolidation` |
| `summaryOverride` | `consolidation` |
| `episodicOverride` | `extraction`, `consolidation`, `reflection`. Reflection also takes its own namespace templates. |

The runs suggest two uses here. A repository strategy could be told to keep only facts about the code, which would have stopped the preference leak at extraction as well as in code. A developer strategy could be told to keep only preferences about how code is written, not a record of every request.

This adds a custom semantic strategy for repository conventions to the deployed memory, with the SDK:

```python
from bedrock_agentcore.memory import MemoryClient

client = MemoryClient(region_name="us-east-1")
client.add_custom_semantic_strategy_and_wait(
    memory_id="<memory-id>",
    name="repo_conventions",
    description="Conventions and lessons about each repository's code",
    namespace_templates=["/conventions/{actorId}/"],
    extraction_config={
        "prompt": "Extract only facts about the repository's code, tests, tooling and past attempts. "
                  "Never extract a person's preferences, names or personal data.",
        "modelId": "us.amazon.nova-pro-v1:0",
    },
    consolidation_config={
        "prompt": "Merge facts that describe the same convention. Keep the newest outcome of an attempt.",
        "modelId": "us.amazon.nova-pro-v1:0",
    },
)
```

To use it, add `conventions_namespace: /conventions/{actorId}/` to `resources.yaml` and have `Memory.recall_conventions` read it.

Three things to know before you do:

- **The CLI cannot declare it.** AgentCore CLI 0.31.1's `agentcore.json` schema accepts only the four built-in types. A strategy added through the SDK or API lives outside the stack, so a later `agentcore deploy` can change or remove it.
- **A chosen model needs a role.** The memory needs an execution role that lets it invoke the model: `executionRoleArn` on the memory in `agentcore.json`, `memoryExecutionRoleArn` in the API.
- **It applies to new events.** Records already extracted are not reprocessed.

### Level 3: self-managed strategies

Memory keeps the triggering and storage, and your code does the extraction.

| Setting | What it does | Range |
|:--------|:-------------|:------|
| `triggerConditions` | When to run: after a number of messages, a number of tokens, or an idle period in a session | 1 to 50 messages, 100 to 500,000 tokens, 10 to 3,000 seconds idle |
| `invocationConfiguration` | Where Memory sends the job: an Amazon SNS topic, with the payload in an Amazon S3 bucket | |
| `historicalContextWindowSize` | How many earlier messages to include with the new ones | |

Your pipeline reads the payload, runs whatever extraction you need, including redaction or tokenization first, and writes records with `BatchCreateMemoryRecords`. This is the level to choose when extraction must follow rules a prompt cannot guarantee, such as never storing personal data.

## Operating extraction

| Task | API |
|:-----|:----|
| See extraction jobs that can be started | `ListMemoryExtractionJobs` |
| Re-run extraction for events that failed it | `StartMemoryExtractionJob` |
| Keep an event out of extraction | `create_event(..., extraction_mode="SKIP")` in the SDK |
| Fix or remove a bad record | `BatchUpdateMemoryRecords`, `BatchDeleteMemoryRecords`, `DeleteMemoryRecord` |
| See which strategy wrote a record | `memoryStrategyId` on each record. `scripts/memory_records.py list` prints the strategy's name. |
