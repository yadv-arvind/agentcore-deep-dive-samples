from strands import tool

import memory
from agents.coder import coder


@tool
def implement_task(task_json: str) -> str:
    """Implement one task from the spec and return a summary including the final test result."""
    notes = memory.notes()
    # The notes are added here, in code, so they reach the coder even when the orchestrator leaves them out.
    return str(coder(f"{task_json}\n\nTask notes:\n{notes}" if notes else task_json))
