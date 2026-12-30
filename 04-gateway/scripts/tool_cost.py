"""What tool definitions cost: GitHub's full OpenAPI description against the trimmed one, and the deployed gateway.

    spec    Count the operations in GitHub's published OpenAPI description and in schemas/github_issues.json, and
            estimate the tokens their tool definitions would add to every model call. An OpenAPI target turns each
            operation into one tool, and an agent sends every tool's definition with every request.
    live    List the deployed gateway's tools with the size of each definition, then ask the gateway's semantic
            search tool for the tools that match a task.

Run from 04-gateway:
    uv run --no-project python scripts/tool_cost.py spec
    uv run --no-project --with mcp-proxy-for-aws python scripts/tool_cost.py live --query "comment on an issue"

live needs AGENTCORE_GATEWAY_DEVTOOLS_URL (README, Step 5) and AWS credentials allowed to call
bedrock-agentcore:InvokeGateway. Token counts are estimates: about 4 characters per token.
"""
import argparse
import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

FULL_SPEC = ("https://raw.githubusercontent.com/github/rest-api-description/main/"
             "descriptions/api.github.com/api.github.com.json")
TRIMMED = Path(__file__).resolve().parent.parent / "schemas" / "github_issues.json"
METHODS = {"get", "put", "post", "delete", "patch"}
SEARCH_TOOL = "x_amz_bedrock_agentcore_search"


def tokens(chars: int) -> int:
    return round(chars / 4)


def tool_definitions(spec: dict) -> list[dict]:
    """One tool definition per operation, shaped the way an agent sends it: name, description, input schema."""
    tools = []
    for path, item in spec.get("paths", {}).items():
        shared = item.get("parameters", [])
        for method, op in item.items():
            if method not in METHODS:
                continue
            properties = {}
            for param in shared + op.get("parameters", []):
                if "$ref" in param:
                    param = spec["components"]["parameters"][param["$ref"].rsplit("/", 1)[-1]]
                properties[param["name"]] = {"type": param.get("schema", {}).get("type", "string"),
                                             "description": param.get("description", "")}
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {}).get("schema")
            if body:
                properties["body"] = body
            tools.append({"name": op.get("operationId", f"{method} {path}"),
                          "description": op.get("description") or op.get("summary", ""),
                          "inputSchema": {"type": "object", "properties": properties}})
    return tools


def cmd_spec(args) -> None:
    print(f"Downloading {FULL_SPEC} ...")
    with urllib.request.urlopen(FULL_SPEC, timeout=120) as resp:
        full = json.load(resp)
    for label, spec in (("GitHub, full", full), ("schemas/github_issues.json", json.loads(TRIMMED.read_text()))):
        tools = tool_definitions(spec)
        chars = len(json.dumps(tools))
        print(f"{label:28} {len(tools):5} tools  {chars:10,} characters  ~{tokens(chars):9,} tokens per model call")


async def _live(args) -> None:
    from mcp import ClientSession
    from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client

    url = args.gateway_url or os.environ.get("AGENTCORE_GATEWAY_DEVTOOLS_URL")
    if not url:
        sys.exit("Pass --gateway-url or set AGENTCORE_GATEWAY_DEVTOOLS_URL. See the README, Step 5.")
    region = args.region or os.environ.get("AWS_REGION")
    async with aws_iam_streamablehttp_client(endpoint=url, aws_service="bedrock-agentcore", aws_region=region) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools, cursor = [], None
            while True:
                page = await session.list_tools(cursor=cursor)
                tools.extend(page.tools)
                cursor = page.nextCursor
                if not cursor:
                    break
            total = 0
            for tool in tools:
                size = len(json.dumps({"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema}))
                total += size
                print(f"{tool.name:40} {size:6,} characters")
            print(f"{'all tools':40} {total:6,} characters  ~{tokens(total):,} tokens per model call")
            if args.query and any(t.name == SEARCH_TOOL for t in tools):
                result = await session.call_tool(SEARCH_TOOL, {"query": args.query})
                found = result.structuredContent
                if not found:                                   # the gateway may send the result as JSON text
                    try:
                        found = json.loads(result.content[0].text)
                    except (IndexError, ValueError):
                        found = {}
                names = [t.get("name") for t in found.get("tools", [])] if isinstance(found, dict) else []
                print(f"\nSemantic search for {args.query!r}: {names or [c.text[:300] for c in result.content]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["spec", "live"])
    parser.add_argument("--gateway-url")
    parser.add_argument("--region")
    parser.add_argument("--query", help="live: a task to send to the gateway's semantic search tool")
    args = parser.parse_args()
    if args.command == "spec":
        cmd_spec(args)
    else:
        asyncio.run(_live(args))


if __name__ == "__main__":
    main()
