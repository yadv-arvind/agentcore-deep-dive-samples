import re

from strands import tool

import sandbox
from agents.reviewer import reviewer

MAX_FILE_CHARS = 8000
# Nova writes its reasoning in <thinking> tags before the answer, even when told not to show it.
REASONING = re.compile(r"<thinking>.*?</thinking>", re.DOTALL)


def verdict_only(reply: str) -> str:
    """The reviewer's answer without its reasoning, so a verdict is at the start, where callers look for APPROVE."""
    return REASONING.sub("", reply).strip()


def file_blocks(changed_files: str) -> str:
    """The current contents of the named files, read from the sandbox so the reviewer does not depend on finding them."""
    blocks = []
    for name in dict.fromkeys(n for n in re.split(r"[,\s]+", changed_files) if n and n != "none"):
        try:
            text = sandbox.active().read_file(name)
        except sandbox.SandboxError:
            blocks.append(f"File: {name}\n(not found in the repository)")
        else:
            blocks.append(f"File: {name}\n```\n{text[:MAX_FILE_CHARS]}\n```")
    return "\n\n".join(blocks)


@tool
def review_change(spec_json: str, changed_files: str) -> str:
    """Ask the reviewer whether the changed files satisfy the spec."""
    return verdict_only(str(reviewer(f"Spec:\n{spec_json}\n\nChanged files, with their current contents:\n{file_blocks(changed_files)}")))
