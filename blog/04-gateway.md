# GitHub issues and CI as MCP tools: wiring a coding agent through AgentCore Gateway

I wanted my coding agent to take a GitHub issue and hand back a branch. It could already plan, write and test code in an [AgentCore Code Interpreter](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-tool.html) sandbox. What it lacked was a way to reach GitHub without holding a GitHub credential.

This post is about the part [AgentCore Gateway](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway.html) solved, the part it did not, and the things that only showed up once it was deployed. The code is in [`04-gateway`](https://github.com/yadv-arvind/agentcore-deep-dive-samples/tree/main/04-gateway).

## The result first

One job, for the issue "Add a GET /items/count endpoint":

```text
{"event": "issue_read", "issue": 1}
{"event": "cloned"}
{"event": "spec_ready", "tasks": ["Add GET /items/count endpoint", "Add test for GET /items/count endpoint"]}
{"event": "verified", "ok": true, "tests_before": 6, "tests_after": 7}
{"event": "pushed", "branch": "devagent/20261222-151501-00000007"}
{"event": "ci_finished", "conclusion": "success"}
{"event": "issue_commented", "issue": 1, "comments": 1}
```

It took under two minutes. Getting to that run took considerably longer.

## Two doors to GitHub

The agent needs two different things from GitHub, and they want different doors.

| Need | Door | Why |
|:-----|:-----|:----|
| Read an issue, comment on it, check CI | Gateway tools | Small, well-shaped API calls that a tool describes well |
| Clone, commit, push | A private git proxy | This is `git`, not a handful of API calls |

My first design made git a set of tools too: get a file, commit a file. It teaches Gateway nicely, but it loses history and diffs, and it is not how hosted coding agents work. They clone into a sandbox and use `git`. [Claude Code on the web](https://code.claude.com/docs/en/cloud-environments), for one, routes that `git` through a proxy that holds the real credential. I built a small version of the same idea.

## Who holds which credential

```mermaid
flowchart LR
  you([You]) -- "1. IAM" --> rt[Runtime:<br/>harness and agents]
  rt -- "2. IAM, SigV4" --> gw[Gateway]
  gw -- "3. fine-grained token<br/>from AgentCore Identity" --> gh[(GitHub)]
  sb[Sandbox:<br/>no internet] -- "job credential" --> px[Git proxy]
  px -- "1-hour App token" --> gh
  rt -. "drives" .-> sb
```

1. **You to the Runtime:** your IAM identity.
2. **Runtime to the gateway:** the gateway's inbound auth is `AWS_IAM`, and the runtime's role signs each MCP request. An unsigned call gets `401`:

   ```text
   {"jsonrpc":"2.0","id":1,"error":{"code":-32001,"message":"Authentication error - Invalid credentials"}}
   ```

3. **Gateway to GitHub:** a fine-grained token limited to one repository, kept in AgentCore Identity. The agent never sees it.

The git path is separate. The sandbox runs in a VPC with no internet gateway and no NAT. Its one way out is a private API in front of the proxy. It holds a random job credential that works for one repository and one branch, for at most an hour, and is revoked when the job ends. The proxy swaps it for a GitHub App token.

In Strands, the gateway side is short:

```python
auth = SigV4HTTPXAuth(boto3.Session().get_credentials(), "bedrock-agentcore", region)
gateway = MCPClient(url=gateway_url, auth_provider=auth)
```

## Tool schemas are not free

An OpenAPI target turns every operation into a tool, and an agent sends every tool definition with every model call. I compared GitHub's published OpenAPI description with the two operations I needed for issues:

| Spec | Tools | Tokens per model call (estimated at 4 characters each) |
|:-----|------:|------:|
| GitHub, full | 1,288 | about 419,000 |
| Trimmed to issues | 2 | about 274 |

The full description alone is larger than Nova Pro's context window. The deployed gateway, with the CI operations added and its search tool, lists 6 tools at about 832 tokens.

Gateway also offers semantic search, which adds a tool that finds relevant tools for a query. It ranks well. For "why did the CI run fail" the three CI tools came first, and for "comment on an issue" the comment tool did. But it returned all five tools both times. With a catalogue this small it reorders and saves nothing. Trimming the spec did the real work.

## What deployment taught me

Everything here passed locally. These surfaced only against the real service.

| Symptom | Cause | What I did |
|:--------|:------|:-----------|
| A target failed to create | An OpenAPI response declared as `text/plain` is rejected | Declared it as `application/json` |
| GitHub needs `Authorization: Bearer`, the CLI sends an API key as `x-api-key` | The CLI has no setting for the header | A small CDK override |
| Posting a comment: "An internal error occurred" | The default `exceptionLevel` hides the reason | Set it to `DEBUG`, which showed GitHub's `400 Problems parsing JSON` |
| Why the JSON was bad | In my tests, a request field named `body` is sent as the whole request | A Strands `BeforeToolCallEvent` hook wraps the text |

That last one is a good example of why Strands hooks exist. The agent, its prompt and the spec stayed as they were:

```python
def wrap(self, event: BeforeToolCallEvent) -> None:
    arguments = event.tool_use.get("input")
    if isinstance(arguments, dict) and isinstance(arguments.get("body"), str):
        event.tool_use["input"] = {**arguments, "body": json.dumps({"body": arguments["body"]})}
```

It also exposed a mistake of mine. The job reported that it had commented whenever the agent *called* the tool, so it announced success while the issue stayed empty. Count results, not calls.

## What still does not work

The harness is meant to read a failing CI log and have the agent fix the code. I opened an issue asking for an unused import, so that tests would pass and lint would fail. CI failed as intended, the run's jobs listed fine, and then:

```text
{"event": "failed", "error": "RuntimeError: CI___downloadJobLog failed: An internal error occurred. Please retry later."}
```

GitHub answers that request with a `302` redirect to a signed download address. My guess is that the OpenAPI target cannot follow it, but I have not confirmed it. A Lambda target that follows the redirect and returns the end of the log is the likely fix. It would also trim the log, which an OpenAPI target cannot do.

That is the trade-off I would keep in mind. An OpenAPI target costs no code and suits plain JSON calls. Once you need to follow a redirect or cut down a response, you need code of your own.

## Green is not the same as right

One early run of the same issue returned a bare number instead of `{"count": n}`. Its own test agreed with it, so the check passed and CI was green. Nothing compared the code with what the issue asked for. Review the branch before you merge it. Measuring that gap is a job for evaluations, which comes later in this series.

## If you try it

- Trim your OpenAPI spec before you add it as a target.
- Turn on `DEBUG` the first time a tool call fails.
- Keep steps that must happen, such as pushing and revoking credentials, in code. Give the agents the steps that need judgement.
- A VPC-mode sandbox is slow to delete. Its network interfaces held my subnets for half an hour or more.
- The private network endpoint is billed per hour. Delete the stack when you finish.
