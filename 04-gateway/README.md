# Connect devagent to GitHub with AgentCore Gateway

Take a GitHub issue to a tested, pushed branch with green CI. The sandbox uses real `git` through a private credential-brokering proxy, and the agents reach CI and the issue tracker through [Amazon Bedrock AgentCore Gateway](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway.html).

| Information | Details |
|:------------|:--------|
| Type        | Feature demo |
| Language    | Python 3.12 locally, `PYTHON_3_14` on Runtime, Python 3.13 on Lambda |
| Framework   | Strands Agents (`strands-agents` 1.68.x), `bedrock-agentcore` 1.30.x, `mcp-proxy-for-aws` 1.8.x, `githubkit` 0.17.x |
| AgentCore CLI | 1.5.0, v1 project format. Samples `01` to `03` use CLI 0.31.1. |
| Model       | Amazon Nova Pro (`us.amazon.nova-pro-v1:0`) on Amazon Bedrock |
| Components  | AgentCore Runtime, Code Interpreter (VPC mode), Memory, Gateway, Identity (API key credential) |
| Complexity  | Advanced |

> [!NOTE]
> Deployed in us-east-1 and run against a real `shop-api` in December 2026: a job took issue #1 to a pushed branch with green CI and a comment on the issue, in under two minutes. **The CI fix loop does not work**: the harness detects a failed run but cannot download its log through the gateway. See [Known limits](#known-limits). The broker and inbound-auth experiments have not been run. See [Results snapshot](#results-snapshot).

## Overview

- **A real repository.** The bundled snapshot from `03-memory` is gone. Each job clones `shop-api` from GitHub into the sandbox and, once the check passes, pushes the change to its own `devagent/<date>-<job>` branch.
- **Credentials stay outside the sandbox.** The sandbox holds only a job credential that works through the git proxy, for one repository and one branch, for at most an hour. The proxy swaps it for a GitHub App token. This is the pattern Claude Code on the web uses with its GitHub proxy.
- **The sandbox has no internet.** It runs in VPC mode in private subnets with no NAT gateway. Its only route out is a private API Gateway endpoint in front of the proxy.
- **Tools through one gateway.** The `DevTools` gateway, declared in `agentcore.json` and built by the AgentCore CLI, has two OpenAPI targets: `Tracker`, for GitHub Issues, and `CI`, for GitHub Actions. The harness calls them with Strands' `MCPClient`, signed with the runtime's IAM role.
- **CI is checked.** The harness waits for the run on the pushed commit, and the reporter agent comments the outcome on the issue. Fixing a failed run from its log is written but does not work yet: see [Known limits](#known-limits).

## Architecture

### How a job works

Blue steps are the harness: plain Python in `main.py` that runs them in this order every time. Orange steps are agents, where a model decides what to do.

```mermaid
flowchart TB
  s1["1. Read the issue"]:::code --> s2["2. Clone the repo into the sandbox"]:::code
  s2 --> s3["3. Recall preferences and conventions"]:::code
  s3 --> s4["4. Plan, write code, test, review"]:::agent
  s4 --> s5["5. Verify the diff and tests"]:::code
  s5 --> q1{"Passed?"}
  q1 -- yes --> s6["6. Commit and push a devagent/ branch"]:::code
  s6 --> s7["7. Wait for CI"]:::code
  s7 --> q2{"CI failed, and<br/>fix rounds left?"}
  q2 -- yes --> fix["Fix from the CI log"]:::agent
  fix --> s5
  q2 -- no --> s8["8. Record the outcome in memory"]:::code
  q1 -- no --> s8
  s8 --> s9["9. Comment on the issue"]:::agent
  s9 --> s10["10. Revoke the job credential"]:::code
  classDef code fill:#E6F1FB,stroke:#185FA5,color:#042C53
  classDef agent fill:#FAEEDA,stroke:#854F0B,color:#412402
```

| Step | Code in `app/devagent` | Goes through |
|:-----|:-----------------------|:-------------|
| 1 | `main._read_issue` | The gateway's `Tracker` target |
| 2 | `Sandbox.clone` | The git proxy |
| 3 | `main._recall`, with the intake agent and `REPO_MEMORY` | AgentCore Memory |
| 4 | `orchestrator`, which calls the coder and reviewer | The sandbox |
| 5 | `verify.verify`, judged in the Runtime, not the sandbox | The sandbox |
| 6 | `Sandbox.commit_and_push` | The git proxy |
| 7 | `main._wait_for_ci`, and `main._fix_from_ci` on failure. The fix does not work yet: see [Known limits](#known-limits). | The gateway's `CI` target |
| 8 | `main._record_episode` | AgentCore Memory |
| 9 | `main._report`, with the reporter agent | The gateway's `Tracker` target |
| 10 | `JobCredential.revoke`, in a `finally` block | DynamoDB |

A job that raises an error skips to recording the failure, commenting on the issue and revoking the credential.

For the full exchange between the parts, see the [sequence diagrams](docs/sequence-diagrams.md): one from the developer's view and one for the maintainer.

### AWS resources

![AWS architecture of 04-gateway: AgentCore Runtime, Memory, Gateway, Identity and a Code Interpreter in a private VPC, with a private API Gateway and Lambda as the git proxy](docs/images/aws-architecture.png)

The diagram is editable in [`docs/images/aws-architecture.drawio`](docs/images/aws-architecture.drawio). It omits IAM roles, security groups and log delivery. Only the sandbox is inside the VPC, and its one way out is the `execute-api` endpoint. The Runtime is outside it and drives the sandbox through the AgentCore API.

| Caller | May call | Enforced by |
|:-------|:---------|:------------|
| Runtime | Nova Pro, Memory, the `DevTools` gateway, the sandbox, `PutItem` and `DeleteItem` on the credential table | Its IAM execution role |
| Gateway | The `github-api` credential in AgentCore Identity | Its IAM role |
| Sandbox | HTTPS inside the VPC only | No internet route, security groups. It has no AWS role. |
| Private API | Accepts only the VPC endpoint | Resource policy on `aws:SourceVpce` |
| Git proxy Lambda | `GetItem` on the table, read the App key secret | Its IAM role |

### Components

| Component | Purpose |
|:----------|:--------|
| `agentcore/agentcore.json` | The runtime, the memory, the `DevTools` gateway with its `Tracker` and `CI` targets, and the `github-api` credential |
| `agentcore/cdk/lib/gateway-sample.ts` | What `agentcore.json` cannot describe: the VPC, the VPC-mode sandbox, the git proxy and its private API, and the credential table |
| `agentcore/cdk/lib/cdk-stack.ts` | v1's stack, plus `GatewaySample` and the `Authorization: Bearer` override for the GitHub targets |
| `app/devagent/main.py` | The harness: reads the issue, clones, runs the agents, verifies, pushes, waits for CI, runs the fix rounds, comments |
| `app/devagent/sandbox.py` | Installs git in the sandbox, clones and pushes through the proxy, runs pytest |
| `app/devagent/git_session.py` | Mints and revokes job credentials, and downloads the pinned git package |
| `app/devagent/memory.py` | The developer's session manager, and `REPO_MEMORY`: a Strands `MemoryManager` over the repository's facts and episodes |
| `app/devagent/agents/reporter.py` | The agent that comments on the issue with the gateway's `Tracker___createIssueComment` tool |
| `lambdas/git_proxy/` | The credential broker for git, and its GitHub App tokens through `githubkit` |
| `schemas/` | The trimmed GitHub Issues and GitHub Actions OpenAPI specs |

## Prerequisites

| Requirement | Version | Install |
|:------------|:--------|:--------|
| Python | 3.12 (tested) | [python.org](https://www.python.org/downloads/) |
| uv | any current version | `brew install uv` or [astral.sh/uv](https://astral.sh/uv) |
| Node.js | 20 or later | [nodejs.org](https://nodejs.org/) |
| AgentCore CLI | 1.5.0, run with `npx` | No install: the commands below run `npx -y @aws/agentcore@1.5.0` |
| AWS CLI | any current version | [Install the AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| jq | any current version | `brew install jq` |

- AWS credentials, Amazon Nova Pro model access in a US region and a CDK-bootstrapped account and region, as in [`01-runtime`](../01-runtime/README.md#prerequisites).
- A region where Code Interpreter supports VPC mode. `network.availability_zone_ids` in `app/devagent/resources.yaml` lists us-east-1's supported zone IDs, `use1-az1` and `use1-az2`. For another region, take the zone IDs from the [AgentCore VPC guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html).
- A GitHub account that owns `shop-api`, the repository from the root [`setup.sh`](../setup.sh). `github.repo` in `resources.yaml` names it.
- Your credentials also need `secretsmanager:CreateSecret` for Step 2, and the deploy permissions below.

<details>
<summary>Deploy permissions a developer user needed on top of its AgentCore permissions</summary>

Attach this as a managed policy. An inline policy may exceed the 2,048-character limit per user. Replace `<account-id>`, and the region if you use another. The CDK bootstrap roles can normally create almost anything in the account, so protect this user's keys as you would an administrator's, and detach the policy when you finish.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "cloudformation:*",
      "Resource": [
        "arn:aws:cloudformation:us-east-1:<account-id>:stack/CDKToolkit/*",
        "arn:aws:cloudformation:us-east-1:<account-id>:stack/AgentCore-*/*"
      ]
    },
    { "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": "arn:aws:iam::<account-id>:role/cdk-hnb659fds-*" },
    { "Effect": "Allow", "Action": "ssm:GetParameter", "Resource": "arn:aws:ssm:us-east-1:<account-id>:parameter/cdk-bootstrap/*" },
    {
      "Effect": "Allow",
      "Action": [
        "xray:GetTraceSegmentDestination", "xray:UpdateTraceSegmentDestination",
        "xray:GetIndexingRules", "xray:UpdateIndexingRule",
        "logs:DescribeResourcePolicies", "logs:PutResourcePolicy", "logs:CreateLogGroup", "logs:PutRetentionPolicy",
        "application-signals:StartDiscovery", "iam:CreateServiceLinkedRole"
      ],
      "Resource": "*"
    }
  ]
}
```

Reading the git proxy's logs needs `logs:FilterLogEvents` as well, or use an administrator session.

</details>

04 uses CLI 1.5's project format, and `01` to `03` use CLI 0.31.1's, so run 04's commands through `npx` and leave your installed CLI as it is:

```bash
ac() { npx -y @aws/agentcore@1.5.0 "$@"; }
ac --version
aws sts get-caller-identity
```

## Quick start

Run these from `04-gateway`. Steps 1 and 2 set up GitHub, which the stack cannot do for you. Step 5 creates AWS resources.

### 1. Set up GitHub (~15 min)

Follow [`docs/github-setup.md`](docs/github-setup.md), which has every click and command. In this order, you:

| Order | What | Settings |
|:------|:-----|:---------|
| 1 | Create a GitHub App and generate its private key | **Contents** read and write. No webhook. Note the **App ID**. |
| 2 | Install the App | **Only select repositories**: `shop-api` |
| 3 | Create a fine-grained token | `shop-api` only. **Issues** read and write, **Actions** read-only. |
| 4 | Push [the CI workflow](shop-api-files/.github/workflows/test.yml) to `shop-api`'s `main` | Yourself: the App has no Workflows permission |
| 5 | Add a ruleset on `main` | **Active**, require a pull request, block deletions and force pushes |
| 6 | Open an issue in `shop-api` | It is the change request. Note its number. |

The workflow comes before the ruleset, because the ruleset refuses a direct push to `main`.

### 2. Store the App's key in Secrets Manager (~1 min)

```bash
export AWS_REGION=<your-region>
aws secretsmanager create-secret --name devagent/github-app --region "$AWS_REGION" \
  --secret-string "$(jq -n --arg app_id <app-id> --rawfile private_key <path-to-private-key.pem> '{app_id: $app_id, private_key: $private_key}')"
```

Only the git proxy can read the secret. To replace the key later, run the same command with `put-secret-value --secret-id` in place of `create-secret --name`.

### 3. Set the deployment target and install the CDK dependencies (~2 min)

```bash
cp agentcore/aws-targets.example.json agentcore/aws-targets.json
# Edit agentcore/aws-targets.json: set account to your 12-digit account ID and region

cd agentcore/cdk
npm install
cd ../..
```

### 4. Give the deploy the fine-grained token (~1 min)

`agentcore.json` already declares the `github-api` credential. The CLI reads its value from `AGENTCORE_CREDENTIAL_GITHUB_API` and creates an AgentCore Identity API key credential provider from it:

```bash
export AGENTCORE_CREDENTIAL_GITHUB_API=<fine-grained-token>
```

Both gateway targets read the token from Identity and send it as `Authorization: Bearer`.

### 5. Deploy (~15 min)

```bash
ac deploy
ac status
```

The deploy creates the stack `AgentCore-gateway-default`. Export its outputs for the scripts:

```bash
out() { aws cloudformation describe-stacks --stack-name AgentCore-gateway-default --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?contains(OutputKey,'$1')].OutputValue" --output text; }
export AGENTCORE_GATEWAY_DEVTOOLS_URL=$(out DevToolsUrl) GIT_PROXY_URL=$(out GitProxyUrl) \
  CODE_INTERPRETER_ID=$(out CodeInterpreterId) JOB_CREDENTIALS_TABLE=$(out JobCredentialsTable)
```

### 6. Run a job on the issue

```bash
ac invoke --runtime gateway_devagent --session-id gateway-session-alice-0000000000000001 \
  --payload '{"action":"run","issue":<issue-number>,"developer":"dev-alice"}'
```

A job that succeeds emits these events in order, with the `03-memory` events in between:

| Event | Meaning |
|:------|:--------|
| `issue_read` | The issue's title and URL, read through `Tracker___getIssue` |
| `sandbox_started`, `git_installed` | The VPC-mode sandbox is up and git is unpacked in it |
| `credential_issued` | The job's branch, and when its credential expires |
| `cloned` | The commit the clone checked out |
| `spec_ready` … `verified` | Planning, coding and the check, as in `03-memory` |
| `pushed` | The branch and the commit pushed through the proxy |
| `ci_started`, `ci_finished` | The CI run for that commit and its conclusion, from `CI___listWorkflowRuns` |
| `ci_log_read` | Not reached today: the log download fails. See [Known limits](#known-limits). |
| `issue_commented` | The reporter posted the outcome on the issue |
| `credential_revoked` | The job credential no longer works |
| `done` | `verified`, `pushed` and `ci` |

## How it works

### The git broker

The sandbox's git never sees a GitHub credential. For each request the proxy:

1. Hashes the job credential and looks it up in the job credential table. Unknown or expired → `401`.
2. Checks the URL names the job's repository. Anything else → `403`.
3. Lets clones and fetches through. For a push, reads the ref updates at the start of the request and allows only `refs/heads/<the job's branch>`, never a deletion. Anything else → `403`.
4. Forwards the request to `github.com` with a GitHub App installation token that can write that repository's contents and nothing else.

The GitHub ruleset on `main` is the backstop if the proxy has a bug. Claude Code on the web leaves branch limits to rulesets alone; this proxy checks the branch as well.

| Credential | Where it lives | Who uses it |
|:-----------|:---------------|:------------|
| GitHub App private key | Secrets Manager, `devagent/github-app` | The git proxy |
| App installation token (1 hour, `contents: write`) | The proxy Lambda's memory | The git proxy |
| Job credential | The harness, and the sandbox for one git command at a time; only its hash is in DynamoDB | The sandbox's git |
| Fine-grained token (Issues, Actions) | AgentCore Identity | The `Tracker` and `CI` targets |

API Gateway REST APIs rename a `WWW-Authenticate` response header, so git never gets a challenge. The harness sends the credential on every request as `http.extraHeader`, through git's `GIT_CONFIG_*` environment variables, so it is never written to a config file.

### Git in a sandbox without git

The Code Interpreter image has no git, and commands run as a user without `sudo`, so `dnf install` cannot work, even with network access. The harness downloads Amazon Linux 2023's `git-core` package from a pinned URL and checks its SHA-256. It uploads the package as base64 text, and the sandbox unpacks it with `rpm2cpio` into `tools/git`. In the test run this took about 8 seconds.

### The gateway

`agentcore.json` declares the `DevTools` gateway, and the CLI builds it. The two targets are OpenAPI specs, so neither needs code:

| Target | Spec | Tools |
|:-------|:-----|:------|
| `Tracker` | `schemas/github_issues.json` | `getIssue`, `createIssueComment` |
| `CI` | `schemas/github_actions.json` | `listWorkflowRuns`, `listRunJobs`, `downloadJobLog` |

CLI v1 binds the gateway to the runtime: it sets `AGENTCORE_GATEWAY_DEVTOOLS_URL` and grants `bedrock-agentcore:InvokeGateway` on the gateway. `main.py` connects with Strands' `MCPClient(url=..., auth_provider=SigV4HTTPXAuth(...))`, where `SigV4HTTPXAuth` comes from `mcp-proxy-for-aws`. The reporter gets its one tool from the same client with `tool_filters`. Semantic search is on by default, which adds the `x_amz_bedrock_agentcore_search` tool.

One part goes beyond the CLI: it sends an API key target's key as `x-api-key`, and its schema has no setting for the header. GitHub needs `Authorization: Bearer`, so `GatewaySample.sendGitHubTokenAsBearer` sets `CredentialParameterName` and `CredentialPrefix` on the targets that use the `github-api` credential.

One gateway behaviour needs a workaround. A request-body field named `body` is sent as the whole request rather than as a field inside it, and GitHub's comment field has that name, so plain text is refused with `400 Problems parsing JSON`. `CommentBodyAsJson`, a Strands hook on the reporter agent (`BeforeToolCallEvent`), wraps the text as `{"body": ...}` before the tool runs.

To see an error like this, set `exceptionLevel` to `DEBUG` on the gateway in `agentcore.json` and redeploy. With `NONE`, a failed call says only "An internal error occurred".

### Repository memory

`memory.REPO_MEMORY` is a Strands `MemoryManager` over two read-only `AgentCoreMemoryStore`s: the repository actor's facts and its episodes. It serves the harness's recall before planning (`MemoryManager.search`) and gives the coder its `recall_repo_conventions` tool, which is `MemoryManager`'s search tool under that name.

Lessons are still recorded by a tool of our own, `record_repo_lesson`. An `AgentCoreMemoryStore` has no `add` method, and its only write path is automatic extraction of whole conversations, which would store the coder's file contents and test output as if they were conventions.

### What runs in code and what the agents do

| Step | Who | Why |
|:-----|:----|:----|
| Read the issue | Harness, through `Tracker___getIssue` | Memory recall needs the request text before any agent runs |
| Clone, push, wait for CI | Harness | They need no judgement, and the agents never get a git tool |
| Fix a CI failure | Coder | Meant to get the end of the failed job's log, trimmed in code to `ci.log_chars`. See [Known limits](#known-limits). |
| Comment on the issue | Reporter agent, with `Tracker___createIssueComment` as its only tool | Writing the summary is model work. A later module restricts which issue it may comment on with AgentCore Policy. |

### What changed from `03-memory`

| File | Difference |
|:-----|:-----------|
| `agentcore/` | Migrated to CLI 1.5 with `agentcore migrate`. Project `gateway`, runtime `gateway_devagent`, the `DevTools` gateway and its targets, the `github-api` credential. |
| `agentcore/cdk/lib/gateway-sample.ts`, `cdk-stack.ts` | New. The VPC, the sandbox, the git proxy and the credential table, wired to the runtime with v1's accessors. |
| `main.py` | `issue` in the payload, clone instead of snapshot, push, CI loop, issue comment, `MCPClient` for the gateway |
| `sandbox.py` | Installs git, clones and pushes. No snapshot upload. |
| `memory.py`, `agents/coder.py`, `tools/repo_memory.py` | Repository recall through `MemoryManager` and `AgentCoreMemoryStore` |
| `verify.py` | The baseline is the files read right after the clone |
| `git_session.py`, `agents/reporter.py` | New |
| `hooks.py` | Removed. Nothing used it. |
| `resources.yaml`, `settings.py` | `github`, `git`, `ci` and `network` sections. `memory.repo` moved to `github.repo`. |
| `lambdas/`, `schemas/`, `scripts/`, `shop-api-files/` | New. Run the proxy's tests from `lambdas` with `uv run --no-project --with "githubkit[auth-app]>=0.17,<0.18" --with boto3 --with pytest pytest`. |

## Experiments

| Experiment | Command | What it shows |
|:-----------|:--------|:--------------|
| Tool cost | `uv run --no-project python scripts/tool_cost.py spec` | What an untrimmed OpenAPI target costs |
| The gateway's tools and semantic search | `uv run --no-project --with mcp-proxy-for-aws python scripts/tool_cost.py live --query "comment on an issue"` | The tools the gateway lists, and the ones search returns |
| The broker holds | `cd app/devagent && uv run python ../../scripts/probe_broker.py` | No direct route to GitHub, `403` for `main` and tags, `401` after revoking |
| Inbound auth | `curl -s -X POST "$AGENTCORE_GATEWAY_DEVTOOLS_URL" -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'` | An unsigned request is refused |
| A CI failure | An issue that passes pytest but fails ruff, such as "Add GET /items/total, and import json in app/main.py for later use" | `ci_finished` with `failure`, then the job fails at the log download |

The tool cost result, from a run on 1 December 2026:

```text
GitHub, full                  1288 tools   1,676,762 characters  ~  419,190 tokens per model call
schemas/github_issues.json       2 tools       1,095 characters  ~      274 tokens per model call
```

An OpenAPI target turns each operation into a tool, and an agent sends every tool's definition with every model call. GitHub's full description would not fit in Nova Pro's context window at all.

## Results snapshot

One job on 22 December 2026, for the issue "Add a GET /items/count endpoint" with the body `Add GET /items/count that returns {"count": n}, with a test.` The events are decoded from the stream and trimmed:

```text
{"event": "issue_read", "issue": 1, "title": "Add a GET /items/count endpoint"}
{"event": "git_installed", "version": "git version 2.50.1"}
{"event": "cloned", "commit": "17e1827d..."}
{"event": "spec_ready", "tasks": ["Add GET /items/count endpoint", "Add test for GET /items/count endpoint"]}
{"event": "task_reviewed", "approved": true}
{"event": "verified", "ok": true, "tests_before": 6, "tests_after": 7}
{"event": "pushed", "branch": "devagent/20261222-151501-00000007"}
{"event": "ci_finished", "conclusion": "success"}
{"event": "issue_commented", "issue": 1, "comments": 1}
{"event": "done", "verified": true, "pushed": true, "ci": "success"}
```

> [!IMPORTANT]
> Review the branch before you merge it. An earlier run of the same issue returned a bare number instead of `{"count": n}`, and still passed both the check and CI: neither compares the code with the wording of the issue.

## Known limits

### The CI fix loop cannot read the log

On 30 December 2026, an issue that asked for an unused import passed the sandbox tests and failed CI's lint, as intended:

```text
{"event": "pushed", "branch": "devagent/20261230-092436-00000008"}
{"event": "ci_finished", "conclusion": "failure"}
{"event": "issue_commented", "issue": 2, "comments": 1}
{"event": "failed", "error": "RuntimeError: CI___downloadJobLog failed: An internal error occurred. Please retry later."}
```

Listing the runs and jobs works. `downloadJobLog` fails when called on its own too. GitHub answers it with a `302` redirect to a signed download address rather than the log, and the likely cause is that the gateway's OpenAPI target cannot follow it. This is not confirmed: the gateway was not run with `exceptionLevel` `DEBUG` for this call.

The job fails cleanly: it comments the error on the issue and revokes its credential. The pushed branch stays, with the change that failed CI, so do not merge it. A likely fix is a Lambda target that follows the redirect and returns the end of the log.

## Configuration

| Setting | Where | Description |
|:--------|:------|:------------|
| `github.repo` | `app/devagent/resources.yaml` | The one repository the git proxy serves, `yadv-arvind/shop-api` |
| `github.branch_prefix` | `app/devagent/resources.yaml` | Each job's branch starts with this, `devagent/` |
| `github.app_secret_name`, `github.api_credential` | `app/devagent/resources.yaml` | `devagent/github-app` and `github-api`, read by `gateway-sample.ts` |
| `git.package_url`, `git.package_sha256` | `app/devagent/resources.yaml` | The pinned `git-core` 2.50.1 package for `aarch64`, and its SHA-256 |
| `git.credential_ttl_seconds` | `app/devagent/resources.yaml` | How long a job credential works, `3600`. It is also revoked when the job ends. |
| `ci.poll_seconds`, `ci.wait_seconds`, `ci.max_fix_rounds`, `ci.log_chars` | `app/devagent/resources.yaml` | `15`, `600`, `2` and `4000` |
| `network.availability_zone_ids` | `app/devagent/resources.yaml` | The sandbox's subnets, by zone ID |
| `limits.job_timeout_seconds` | `app/devagent/resources.yaml` | `2400`, which includes the waits for CI |
| `AGENTCORE_GATEWAY_DEVTOOLS_URL` | environment | The CLI sets it on the runtime. Export it yourself for local runs and the scripts. |
| `GIT_PROXY_URL`, `JOB_CREDENTIALS_TABLE`, `CODE_INTERPRETER_ID` | environment | `gateway-sample.ts` sets them on the runtime. Export them yourself for local runs and the scripts. |

## Troubleshooting

### Issue: `Project build cannot resolve credential "github-api" before its first deployment`
**Solution**: `agentcore build` cannot synthesize the stack until the credential provider exists. Run `ac deploy` with `AGENTCORE_CREDENTIAL_GITHUB_API` set, as in Steps 4 and 5.

### Issue: `git clone through the proxy failed` with `401`
**Solution**: The job credential is unknown or expired. The proxy logs the reason to its log group, the one whose name contains `GitProxyLogs`. Check that `JOB_CREDENTIALS_TABLE` is the stack's table, and that the job started less than `git.credential_ttl_seconds` ago.

### Issue: `git clone through the proxy failed` with `502`
**Solution**: The proxy Lambda raised an error. Read its log group, the one whose name contains `GitProxyLogs`. A `401 Unauthorized` from GitHub means the App ID and private key in `devagent/github-app` do not match: compare the key's SHA-256 fingerprint with the one on the App's page. A warm Lambda keeps the old key after you change the secret, so update any setting on the function, or redeploy a code change, to start a fresh one.

### Issue: The job reports `issue_comment_missing`
**Solution**: The event's `error` says why. With the gateway's default `exceptionLevel`, it reads "An internal error occurred". Set `exceptionLevel` to `DEBUG`, redeploy, and run again.

### Issue: A delete or a failed deploy leaves the subnets and security group `DELETE_FAILED`
**Solution**: The sandbox's network interfaces are released well after the sandbox is deleted. In the run for this README it took 30 minutes or more. Delete the stack again later, or add `--deletion-mode FORCE_DELETE_STACK` once it is `DELETE_FAILED`, then delete the leftover VPC in the console.

### Issue: `git push through the proxy failed` with `403`
**Solution**: The push updated a ref other than the job's branch, or GitHub refused it. The proxy's log names the refs. A push that changes `.github/workflows/` is refused by GitHub, because the App has no Workflows permission.

### Issue: `the response from GitHub is too large for this proxy's Lambda`
**Solution**: A Lambda response is capped at 6 MB, so this proxy suits small repositories such as `shop-api`. For larger ones, run the proxy as a container behind an internal load balancer instead.

### Issue: `the sandbox is x86_64, but git.package_url in resources.yaml is for aarch64`
**Solution**: Set `git.package_url`, `git.package_sha256` and `git.package_arch` to the Amazon Linux 2023 `git-core` package for that architecture.

### Issue: `ci_timeout`
**Solution**: No run for the pushed commit finished within `ci.wait_seconds`. Check that the workflow from Step 1 is on `main` and runs for `devagent/**` branches.

## Clean up

```bash
aws cloudformation delete-stack --stack-name AgentCore-gateway-default --region "$AWS_REGION"
aws secretsmanager delete-secret --secret-id devagent/github-app --force-delete-without-recovery --region "$AWS_REGION"
```

The first command deletes the runtime, the memory, the gateway and its targets, the sandbox, the VPC, the private API, the git proxy and its log group, and the job credential table. The second deletes the App's private key. The `github-api` credential provider in AgentCore Identity, the CDK bootstrap resources and the runtime's log group remain. On GitHub, delete the `devagent/` branches, the App and the fine-grained token when you no longer need them.

> [!WARNING]
> Deploying creates AWS resources that cost money while they exist, including the `execute-api` interface endpoint, billed per hour in each of the two zones. Run the clean-up when you finish.

## Next steps

- **Restrict the tools** → AgentCore Policy on the `DevTools` gateway: the reporter may only comment on the job's own issue.
- **Act as the developer** → AgentCore Identity with OAuth, so the pull request is opened by the person who asked.
- **Compare** → run the same clone and push through a Strands Box (`agentcore create --containment private-vpc`), where the platform adds the GitHub credential on the way out instead of this sample's proxy.

## Additional resources

- [AgentCore Gateway](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway.html)
- [AgentCore Gateway inbound authorization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-inbound-auth.html)
- [AgentCore VPC configuration](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html)
- [API Gateway private REST APIs](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-private-apis.html)
- [Claude Code on the web: cloud environments](https://code.claude.com/docs/en/cloud-environments)
- [mcp-proxy-for-aws](https://github.com/aws/mcp-proxy-for-aws)
