# Data storage and security in AgentCore Memory

Where [`03-memory`](../README.md)'s short-term and long-term memory is stored, what you can configure, how it is protected, and how to keep sensitive data out of it. The settings and API names come from the AgentCore CLI schema and the `bedrock-agentcore` service model. The default encryption key and current limits are worth confirming in the [AgentCore Memory documentation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html) before you rely on them for compliance.

## Where the data lives

| Data | What it is | Where |
|:-----|:-----------|:------|
| Short-term memory | Events from `CreateEvent`: actor ID, session ID and message payloads | Storage managed by AgentCore Memory, in the memory's region |
| Long-term memory | Records the strategies extract into namespaces | The same managed storage |
| Extraction | A model reads the events and writes records, in the background | Inside the service. A custom strategy runs with an execution role and model you choose. |

You cannot point Memory at your own Amazon S3 bucket or Amazon DynamoDB table. The data is reachable only through the Memory APIs.

## How records are stored and searched

The two kinds of memory are read in different ways:

| | Short-term events | Long-term records |
|:-|:------------------|:------------------|
| Read with | `ListEvents`, `GetEvent`, `ListSessions` | `RetrieveMemoryRecords` for search, and `ListMemoryRecords` and `GetMemoryRecord` |
| How | By actor and session, in order, as the conversation happened | Semantic search over the records in a namespace |
| Ranking | None | A relevance score derived from the cosine similarity of embedding vectors. It is not a percentage match. |
| Results | Every event in the session, paginated | `topK` results, 10 by default and at most 100 |

So long-term records are embedded as vectors and searched by vector similarity. The AWS documentation describes the service as fully managed. It does not name the vector store or the embedding model, and documents no setting to choose either for built-in or override strategies. A self-managed strategy can extract with any model and integrate external systems, but its records are still written to Memory with `BatchCreateMemoryRecords`.

In this sample, `Memory.recall` asks for `top_k: 6` and drops records scoring below `relevance_score: 0.3`. Because the score is a similarity, not a percentage, tune the threshold by looking at real scores, not by picking a round number.

## What you can configure

| Control | Setting | In this sample |
|:--------|:--------|:---------------|
| How long events are kept, 3 to 365 days | `eventExpiryDuration` on the memory in `agentcore/agentcore.json` | `30` |
| How long records are kept | `recordExpiryDurationDays` on a strategy, in the service API | Not set |
| The encryption key | `encryptionKeyArn` on the memory: a customer managed AWS KMS key | Not set, so the service's default key |
| A copy of every record | `streamDeliveryResources` streams records to Amazon Kinesis Data Streams, with full content or metadata only | Not set |
| Who reads which records | IAM policies, scoped to namespaces with the `bedrock-agentcore:namespace` condition key | Not scoped. The runtime role can read every namespace. |
| What is extracted | A custom strategy overrides the extraction prompt and model | Built-in strategies only |
| Deletion | `DeleteEvent`, `DeleteMemoryRecord`, or deleting the memory | Deleting the stack deletes the memory |

## Encryption and access

- **At rest.** Memory encrypts events and records by default. Set `encryptionKeyArn` to use a customer managed KMS key instead. With your own key you control rotation, every use of the key is logged in AWS CloudTrail, and disabling the key cuts off access to the data. Event metadata, the key-value pairs used to filter `ListEvents`, is not encrypted with the customer managed key, so never put sensitive values in it.
- **In transit.** Every Memory API call uses TLS.
- **Access.** IAM controls every call. Separation between actors comes from the application and its namespaces, unless the IAM policies add namespace conditions. In this sample, keeping Alice's preferences from Bob is application logic, not IAM.

## Sensitive data and tokenization

Memory has no built-in tokenization or PII redaction. What an event contains is stored, and sent to the extraction model. This sample's run showed how far a passing remark travels: "I always want type hints" in a request became a stored preference, and before a fix, a shared repository fact. The only reliable place to protect sensitive data is before `CreateEvent`.

| Approach | How | Trade-off |
|:---------|:----|:----------|
| Redact or mask | Run text through the sensitive information filters in Amazon Bedrock Guardrails, in anonymize or block mode, or through Amazon Comprehend PII detection, before saving | The simplest. Covers common PII types and your own regular expressions. Not reversible. |
| Tokenize | Replace each sensitive value with a token from a vault you run, for example DynamoDB with KMS, or a third-party tokenization service. Store only tokens in Memory, and turn them back into values only in trusted code. | Reversible. You build and operate the vault. |
| Do not extract | Write the event with `extraction_mode="SKIP"` in the SDK's `create_event`, so it stays in short-term memory and no strategy reads it | Works when you know which messages are sensitive |
| Tell the extractor | A custom strategy whose prompt says never to extract PII | Reduces the risk. It is not a guarantee: in this sample's run the model invented preferences. |

## Where text enters Memory in this sample

A redaction or tokenization step has to cover each of these:

| Entry point | What it writes | Actor |
|:------------|:---------------|:------|
| The intake agent's session manager | The developer's request or feedback, and the reply `Noted.` | The developer |
| `Memory.record_episode` | The spec's task titles and the outcome | The repository |
| `Memory.record_lesson` | One lesson from the coder | The repository |
| `Memory.record_feedback` | Feedback with `"scope": "repo"` | The repository |

The last three are in `app/devagent/memory.py`. A filter there, and on the text passed to the intake agent in `main.py`, covers every write. Adding a customer managed key needs only `encryptionKeyArn` on `devagent_memory` in `agentcore/agentcore.json`, and a key policy that lets the memory use the key.
