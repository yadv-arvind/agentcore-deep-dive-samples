import json

from strands import Agent
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from .model import model

PROMPT = (
    "You report a coding job's outcome on the GitHub issue that asked for it. Call the comment tool exactly once, "
    "with the owner, repo and issue number you are given. Write the comment in Markdown for the developer who opened "
    "the issue: one line on the result, then the branch, the files changed, the test result and the CI result, then "
    "anything a person still needs to do. Use only the facts you are given; never invent a result. After the tool "
    "call, reply with one word: Done."
)


class CommentBodyAsJson(HookProvider):
    """Wrap the comment text as {"body": ...} just before the tool runs.

    The gateway sends a request-body field named `body` as the whole request, not as a field inside it, and GitHub's
    comment field has that name. So plain text is refused with "Problems parsing JSON".
    """

    def register_hooks(self, registry: HookRegistry) -> None:
        registry.add_callback(BeforeToolCallEvent, self.wrap)

    def wrap(self, event: BeforeToolCallEvent) -> None:
        arguments = event.tool_use.get("input")
        if isinstance(arguments, dict) and isinstance(arguments.get("body"), str):
            event.tool_use["input"] = {**arguments, "body": json.dumps({"body": arguments["body"]})}


def build_reporter(tools: list) -> Agent:
    """An agent whose only tool is the gateway's Tracker___createIssueComment. A new one per job, because the
    gateway's tools work only while that job's MCP session is open."""
    return Agent(model=model, tools=tools, system_prompt=PROMPT, callback_handler=None, hooks=[CommentBodyAsJson()])
