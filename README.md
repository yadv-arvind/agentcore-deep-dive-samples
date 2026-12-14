# agentcore-deep-dive-samples

Sample code for a deep dive into building agents with [Strands Agents](https://strandsagents.com/) and Amazon Bedrock AgentCore, one standalone folder per component.

## Repository structure

| Path | What's inside |
|:-----|:--------------|
| [`00-strands-spec-coder/`](./00-strands-spec-coder/) | Planner, coder and reviewer agents that implement a change in a local repo, with an independent check of the result |
| [`01-runtime/`](./01-runtime/) | The same agents on AgentCore Runtime: a background job per session, streamed progress events, and session and rollback experiments |
| [`02-code-interpreter/`](./02-code-interpreter/) | The repo moves into an AgentCore Code Interpreter sandbox. The agents read, write and test it there, and the check judges the result from Runtime. |
| [`03-memory/`](./03-memory/) | AgentCore Memory gives the agents each developer's preferences, kept private, and each repository's conventions, shared by everyone who works on it |
| [`04-gateway/`](./04-gateway/) | From a GitHub issue to a pushed branch with green CI: git through a private credential-brokering proxy, and CI and issue tools through AgentCore Gateway |
| [`settings.py`](./settings.py) | Loads `.env` and `resources.yaml`. `00-strands-spec-coder/` imports it with `from settings import settings`. The deployed samples keep their own copy. |
| [`resources.yaml`](./resources.yaml) | Non-secret settings: the Bedrock model ID |
| [`.env.example`](./.env.example) | Template for the environment variables and secrets. Copy it to `.env`. |
| [`requirements.txt`](./requirements.txt) | Pinned Python dependencies |
| [`setup.sh`](./setup.sh) | The first-time setup commands, in order |
| [`LICENSE`](./LICENSE) | MIT license |

## Finding things

- **Start here** → [`00-strands-spec-coder/`](./00-strands-spec-coder/), the local multi-agent coder
- **In order** → `00-strands-spec-coder/` → `01-runtime/` → `02-code-interpreter/` → `03-memory/` → `04-gateway/`. Each folder builds on the one before it and is a standalone copy.
- **By AgentCore component** → Runtime: [`01-runtime/`](./01-runtime/) · Code Interpreter: [`02-code-interpreter/`](./02-code-interpreter/) · Memory: [`03-memory/`](./03-memory/) · Gateway: [`04-gateway/`](./04-gateway/)
- **By tool** → Strands Agents: all five folders

More component folders are added as they are built.

## Prerequisites

| Requirement | Needed for | Install |
|:------------|:-----------|:--------|
| Python 3.12 and [uv](https://astral.sh/uv) | Every sample | `brew install uv` |
| AWS CLI with credentials | Every sample | [Install the AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| Node.js 20 or later and the `@aws/agentcore` CLI 0.31.1 | `01-runtime/`, `02-code-interpreter/`, `03-memory/` | `npm install -g @aws/agentcore@0.31.1` |
| AgentCore CLI 1.5.0, run with `npx` | `04-gateway/` | No install: its README runs `npx -y @aws/agentcore@1.5.0` |
| GitHub CLI (`gh`) | Creating the target repo in `setup.sh` | `brew install gh` |

Verify your AWS credentials:

```bash
aws sts get-caller-identity
```

You also need access to Amazon Nova Pro on Amazon Bedrock in a US region. See [Bedrock model access](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html).

`01-runtime/`, `02-code-interpreter/`, `03-memory/` and `04-gateway/` deploy with the AgentCore CLI through CDK, so they also need a CDK-bootstrapped account and region. Each README lists its own prerequisites, including the exact CLI version it was run with. `04-gateway/` uses CLI 1.x's project format, which CLI 0.31.1 cannot read, and `01-runtime/` to `03-memory/` use 0.x's, so keep 0.31.1 installed and run 1.5.0 for 04 through `npx`.

## Quick start

Run these from the repository root.

```bash
# 1. Create the environment and install the pinned dependencies
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

# 2. Configure: edit .env and set AWS_REGION. Uncomment AWS_PROFILE only if you use a named profile.
cp .env.example .env
```

Then follow [`00-strands-spec-coder/README.md`](./00-strands-spec-coder/README.md) to run the sample against a target repo. Continue with [`01-runtime/README.md`](./01-runtime/README.md) and then [`02-code-interpreter/README.md`](./02-code-interpreter/README.md). Those two run from their own folders and bundle a snapshot of `shop-api`, so they do not need the local clone.

[`setup.sh`](./setup.sh) lists the full setup commands from the start. Run them one at a time instead of executing the file:

- Replace `<you>` in the `gh repo create` line with your GitHub username.
- The `mkdir agentcore-deep-dive-samples` line creates this repo from scratch. Skip it, because you already have the repo.

## Results snapshot

A run of `00-strands-spec-coder` against a small FastAPI repo, `shop-api`, with the request "Add a DELETE /items/{item_id} endpoint". The independent check at the end of the run reported:

```text
== Independent check (not the agents' report) ==
Changed files:
  app/main.py: +8 -0
  tests/test_items.py: +16 -0
Tests: 4 before, 6 after. pytest: 6 passed, 1 warning in 0.11s
No problems found.
```

The sample's README has the [full output](./00-strands-spec-coder/README.md#sample-run) of this run. The [`01-runtime`](./01-runtime/README.md) and [`02-code-interpreter`](./02-code-interpreter/README.md) READMEs show the streamed events of their own runs, ending in a `verified` event with the same checks.

## Configuration

Secrets go in `.env`, which git ignores. Everything else goes in `resources.yaml`.

| Setting | File | Description |
|:--------|:-----|:------------|
| `AWS_REGION` | `.env` | Required. Use a US region for the Nova Pro model ID. |
| `AWS_PROFILE` | `.env` | Optional. Commented out in `.env.example`. Set it only if you use a named profile. |
| `model_id` | `resources.yaml` | Bedrock model ID, `us.amazon.nova-pro-v1:0` |

`01-runtime/`, `02-code-interpreter/` and `03-memory/` deploy only their `app/devagent/` folder, so each keeps its own copy of `settings.py` and `resources.yaml` there. `02-code-interpreter/` adds a `code_interpreter` section to its copy, and `03-memory/` adds a `memory` section.

## Clean up

`00-strands-spec-coder/` deploys nothing. `01-runtime/`, `02-code-interpreter/` and `03-memory/` each deploy a CloudFormation stack, which costs money while it exists. Delete the stacks you deployed:

```bash
aws cloudformation delete-stack --stack-name AgentCore-runtimedevagent-default --region <your-region>
aws cloudformation delete-stack --stack-name AgentCore-codeinterpreter-default --region <your-region>
aws cloudformation delete-stack --stack-name AgentCore-memory-default --region <your-region>
```

Each sample's README says what its stack holds and what remains after deletion. A stack deployed before the projects were renamed is named `AgentCore-devagentruntime-default`. Delete it the same way.

The setup steps create three things you may want to remove:

```bash
# The virtual environment and your local settings
rm -rf .venv .env

# The AgentCore CLI, if you installed it
npm uninstall -g @aws/agentcore

# The target repo on GitHub and its local clone (this deletes the GitHub repo permanently)
gh repo delete <you>/shop-api
rm -rf ../shop-api
```

`gh repo delete` asks for confirmation and needs the `delete_repo` scope. `uv` stays installed.

## Additional resources

- [Strands Agents](https://strandsagents.com/)
- [Strands Agents SDK for Python](https://github.com/strands-agents/sdk-python)
- [Strands Agents tools](https://github.com/strands-agents/tools)
- [Bedrock model access](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html)
- [AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agents-tools-runtime.html)
- [AgentCore Code Interpreter](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-tool.html)
- [AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory.html)
- [AgentCore CLI on GitHub](https://github.com/aws/agentcore-cli)

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
