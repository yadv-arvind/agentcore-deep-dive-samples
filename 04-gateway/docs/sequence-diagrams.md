# 04-gateway sequence diagrams

One job, seen twice: by the developer who asks for a change, and by the maintainer who runs devagent. Set up and run the sample with the [README](../README.md).

## 1. Developer's view

You open an issue, start a job and review the branch. Everything in between is devagent's work.

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Developer
  participant A as devagent
  participant GH as GitHub (shop-api)

  Dev->>GH: Open an issue describing the change
  Dev->>A: run: issue number, your developer ID
  A-->>Dev: accepted
  A->>GH: Read the issue and clone the repository
  A-->>Dev: issue_read, cloned
  Note over A: Recalls your preferences and the<br/>repository's conventions
  A-->>Dev: spec_ready, the tasks it plans
  Note over A: Writes code and tests, runs them,<br/>reviews and checks the result
  A-->>Dev: tests_passed, task_reviewed, verified

  alt the change passes the check
    A->>GH: Push a devagent/ branch
    GH-->>A: CI result
    opt CI fails: written, but the log download fails today
      Note over A: Reads the failing log and fixes<br/>the change
      A->>GH: Push the fix to the same branch
      GH-->>A: CI result
    end
    A-->>Dev: pushed, ci_finished
  else the change does not pass
    Note over A: Nothing is pushed
  end

  A->>GH: Comment on the issue with the result
  A-->>Dev: done: verified, pushed, ci

  Dev->>GH: Compare the branch with main
  Dev->>GH: Open a pull request and merge, if it is right
  opt tell devagent what to do differently
    Dev->>A: feedback: your preference, or a repository<br/>convention
  end
```

| What you do | How |
|:------------|:----|
| Start a job and follow it | `{"action":"run","issue":1,"developer":"dev-alice"}` |
| Reconnect to a job you left | `{"action":"watch"}` or `{"action":"status"}`, with the same session ID |
| Give feedback | `{"action":"feedback","text":"...","developer":"dev-alice","scope":"developer"}`, or `"scope":"repo"` for a rule everyone shares |

Review the branch before you merge it. The check and CI prove that tests pass, not that the change does what the issue asked.

## 2. Maintainer's view

The same job, with every component and credential.

```mermaid
%%{init: {"sequence": {"actorMargin": 12, "width": 105, "messageMargin": 28, "noteMargin": 8}}}%%
sequenceDiagram
  autonumber
  participant C as Caller
  participant H as Harness<br/>(Runtime)
  participant AG as Agents +<br/>Nova Pro
  participant M as Memory
  participant G as Gateway
  participant S as Sandbox<br/>(VPC)
  participant P as Private API<br/>+ git_proxy
  participant D as DynamoDB<br/>+ Secrets
  participant GH as GitHub

  C->>H: InvokeAgentRuntime<br/>with session ID
  H-->>C: accepted (job runs<br/>in a background<br/>thread)

  rect rgba(110,140,180,0.15)
  Note over H,GH: Setup
  H->>G: open MCP session,<br/>signed with the<br/>runtime role
  H->>G: Tracker___getIssue
  G->>GH: GET issue, token<br/>from AgentCore<br/>Identity
  GH-->>H: title and body, the<br/>change request
  H->>S: start session,<br/>upload pytest
  H->>H: download git-core,<br/>check SHA-256
  H->>S: upload and unpack<br/>git
  H->>D: put hash of a new<br/>job credential<br/>(repo, branch, 1<br/>hour)
  end

  rect rgba(111,174,142,0.15)
  Note over H,GH: Clone
  H->>S: git clone,<br/>credential in an<br/>HTTP header
  S->>P: info/refs and<br/>upload-pack, via the<br/>VPC endpoint
  P->>D: look up hash, check<br/>expiry and<br/>repository
  P->>D: read the GitHub App<br/>key
  P->>GH: get installation<br/>token (contents<br/>write)
  P->>GH: forward with that<br/>token
  GH-->>S: repository and<br/>history
  H->>S: read every file,<br/>kept as the baseline
  end

  rect rgba(154,123,176,0.15)
  Note over H,S: Recall, plan, code
  H->>M: intake agent saves<br/>the request, gets<br/>preferences
  H->>M: REPO_MEMORY search,<br/>facts and episodes
  H->>AG: planner, request<br/>plus notes
  AG->>S: list_files,<br/>read_file
  AG-->>H: Spec with tasks
  H->>S: collect the tests<br/>that exist now
  H->>AG: orchestrator
  loop each task
    AG->>S: coder: read, write,<br/>run_pytest
    AG->>M: record_repo_lesson
    AG->>S: reviewer: read the<br/>changed files
  end
  H->>S: verify: run tests,<br/>diff against the<br/>baseline
  end

  rect rgba(201,162,75,0.15)
  Note over H,GH: Push and CI, only if verified
  H->>S: git commit and push<br/>devagent/ branch
  S->>P: receive-pack
  P->>P: allow only this<br/>job's branch, no<br/>delete
  P->>GH: forward with the App<br/>token
  loop until CI completes
    H->>G: CI___listWorkflowRuns
    G->>GH: GET runs
  end
  opt CI failed: the log download fails today
    H->>G: CI___listRunJobs,<br/>CI___downloadJobLog
    G->>GH: GET jobs and log
    H->>AG: coder fixes, from<br/>the end of the log
    H->>S: verify, commit, push<br/>again
  end
  end

  rect rgba(110,140,180,0.15)
  Note over H,GH: Report and clean up
  H->>M: record the episode
  H->>AG: reporter, one tool
  AG->>G: Tracker___createIssueComment,<br/>body wrapped by a<br/>hook
  G->>GH: POST comment
  H->>D: delete the job<br/>credential
  H->>S: stop the session
  H-->>C: done or failed
  end
```

A raised error skips the remaining steps: the harness stops the sandbox, records a failed episode, comments the error on the issue and revokes the credential.

### Where to look when a phase fails

| Phase | Last good event | Look at | Code |
|:------|:----------------|:--------|:-----|
| Issue | `accepted` | The token in AgentCore Identity, and the gateway with `exceptionLevel: DEBUG` | `main._read_issue` |
| Sandbox | `issue_read` | The custom Code Interpreter, its subnets and security groups | `sandbox.py` |
| Clone or push | `credential_issued` | The log group whose name contains `GitProxyLogs` | `lambdas/git_proxy/` |
| Agents | `cloned` | The `tests_failed` and `task_limit_reached` events | `agents/`, `limits.py` |
| CI | `pushed` | The workflow run on GitHub. A failed run ends the job at the log download: see the [known limit](../README.md#known-limits). | `main._wait_for_ci` |
| Comment | `episode_recorded` | The `error` in `issue_comment_missing` | `main._report`, `agents/reporter.py` |

### Credentials in the flow

| Credential | Lives in | Seen by |
|:-----------|:---------|:--------|
| Runtime IAM role | AWS | The harness and agents, to call Bedrock, Memory, the gateway, the sandbox and DynamoDB |
| Fine-grained GitHub token | AgentCore Identity | The gateway only |
| GitHub App private key | Secrets Manager | The git proxy only |
| App installation token, 1 hour | The proxy's memory | The git proxy only |
| Job credential, 1 hour | The harness and the sandbox. DynamoDB holds its hash. | The sandbox's git, for this job's branch |
