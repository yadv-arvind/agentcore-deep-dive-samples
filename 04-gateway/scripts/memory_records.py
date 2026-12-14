"""Look inside devagent's AgentCore Memory from your machine.

    list   Print the long-term records for each actor, by namespace, labelled with the strategy that wrote each.
    time   Write one event for a throwaway actor, then poll until a strategy has extracted a record from it,
           and print how long that took. Shows why a write-then-read test fails.

Run from 03-memory:
    uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py list --memory-id <id>
    uv run --no-project --with "bedrock-agentcore>=1.18.1" --with pyyaml python scripts/memory_records.py time --memory-id <id>

--memory-id defaults to MEMORY_DEVAGENT_MEMORY_ID. --actor defaults to the default developer and the repository
actor from app/devagent/resources.yaml, and can be repeated.
"""
import argparse
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
import yaml

RESOURCES = Path(__file__).resolve().parent.parent / "app" / "devagent" / "resources.yaml"


def repo_actor(repo: str) -> str:
    """The same rule as memory.repo_actor in the app."""
    return "repo:" + re.sub(r"[^a-zA-Z0-9_-]", "_", repo)


def clients(region: str):
    return boto3.client("bedrock-agentcore", region_name=region), boto3.client("bedrock-agentcore-control", region_name=region)


def strategies(control, memory_id: str) -> dict[str, str]:
    """{strategy ID: "name (TYPE)"}."""
    memory = control.get_memory(memoryId=memory_id)["memory"]
    return {s["strategyId"]: f"{s.get('name', '?')} ({s.get('type', '?')})" for s in memory.get("strategies", [])}


def records(data, memory_id: str, namespace_path: str) -> list[dict]:
    out, token = [], None
    while True:
        kwargs = {"memoryId": memory_id, "namespacePath": namespace_path, "maxResults": 100}
        if token:
            kwargs["nextToken"] = token
        page = data.list_memory_records(**kwargs)
        out.extend(page.get("memoryRecordSummaries", []))
        token = page.get("nextToken")
        if not token:
            return out


def cmd_list(args, res) -> None:
    data, control = clients(args.region)
    labels = strategies(control, args.memory_id)
    actors = args.actor or [res["default_developer"], repo_actor(res["repo"])]
    for actor in actors:
        print(f"\n=== actor {actor}")
        for key in ("preferences_namespace", "facts_namespace", "episodes_namespace"):
            path = res[key].format(actorId=actor)
            found = records(data, args.memory_id, path)
            print(f"\n  {path}  ({len(found)} records)")
            for record in sorted(found, key=lambda r: r["createdAt"]):
                text = (record.get("content") or {}).get("text", "").replace("\n", " ")
                label = labels.get(record["memoryStrategyId"], record["memoryStrategyId"])
                print(f"    [{label}] {record['createdAt']:%H:%M:%S} {text[:args.width]}")


def cmd_time(args, res) -> None:
    data, _ = clients(args.region)
    actor = f"probe-{uuid.uuid4().hex[:12]}"
    session = f"probe-{uuid.uuid4().hex}"
    statement = "I always want type hints on every new function, and I prefer pull requests that touch one file."
    data.create_event(memoryId=args.memory_id, actorId=actor, sessionId=session,
                      eventTimestamp=datetime.now(timezone.utc),
                      payload=[{"conversational": {"content": {"text": statement}, "role": "USER"}},
                               {"conversational": {"content": {"text": "Noted."}, "role": "ASSISTANT"}}])
    start = time.time()
    print(f"event written for actor {actor}")
    path = res["preferences_namespace"].format(actorId=actor)
    while time.time() - start < args.timeout:
        found = records(data, args.memory_id, path)
        elapsed = time.time() - start
        print(f"  {elapsed:5.1f}s  {len(found)} records in {path}")
        if found:
            for record in found:
                print(f"         {(record.get('content') or {}).get('text', '')[:args.width]}")
            print(f"extraction took about {elapsed:.0f} seconds")
            return
        time.sleep(args.interval)
    sys.exit(f"no record after {args.timeout} seconds")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "time"])
    parser.add_argument("--memory-id", default=os.environ.get("MEMORY_DEVAGENT_MEMORY_ID"))
    parser.add_argument("--region", default=os.environ.get("AWS_REGION") or boto3.Session().region_name)
    parser.add_argument("--actor", action="append", help="repeat for several actors")
    parser.add_argument("--width", type=int, default=160, help="characters of each record to print")
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()
    if not args.memory_id:
        sys.exit("Pass --memory-id or set MEMORY_DEVAGENT_MEMORY_ID. agentcore status prints the memory ID.")
    if not args.region:
        sys.exit("Pass --region or set AWS_REGION.")
    loaded = yaml.safe_load(RESOURCES.read_text())
    res = {**loaded["memory"], "repo": loaded["github"]["repo"]}
    {"list": cmd_list, "time": cmd_time}[args.command](args, res)


if __name__ == "__main__":
    main()
