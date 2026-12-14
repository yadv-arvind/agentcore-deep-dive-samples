from strands import Agent

from .model import model

PROMPT = (
    "You report a coding job's outcome on the GitHub issue that asked for it. Call the comment tool exactly once, "
    "with the owner, repo and issue number you are given. Write the comment in Markdown for the developer who opened "
    "the issue: one line on the result, then the branch, the files changed, the test result and the CI result, then "
    "anything a person still needs to do. Use only the facts you are given; never invent a result. After the tool "
    "call, reply with one word: Done."
)


def build_reporter(tools: list) -> Agent:
    """An agent whose only tool is the gateway's Tracker___createIssueComment. A new one per job, because the
    gateway's tools work only while that job's MCP session is open."""
    return Agent(model=model, tools=tools, system_prompt=PROMPT, callback_handler=None)
