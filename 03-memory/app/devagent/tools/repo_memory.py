"""The coder's tools for the repository's shared memory. They do nothing when memory is off."""
from strands import tool

import memory

MAX_LESSON_CHARS = 500


@tool
def recall_repo_conventions(topic: str) -> str:
    """Look up what devagent has learned about this repository's conventions and earlier attempts on a topic.

    Call this before writing code in an area the task notes do not cover.

    Args:
        topic: What you are about to change, for example "error handling in endpoints" or "test fixtures".
    """
    mem = memory.active()
    if mem is None:
        return "memory is off for this job"
    try:
        found = mem.recall_conventions(topic)
    except Exception as exc:                         # a memory failure must not stop the coder
        return f"error: {exc}"
    return "\n".join(f"- {text}" for text in found) or "nothing recorded"


@tool
def record_repo_lesson(lesson: str) -> str:
    """Save one durable lesson about this repository for every future job: a convention, a test quirk, or an
    approach that failed and why. Not for this task's progress, and not for anything already in the task notes.

    Args:
        lesson: One sentence, for example "Tests use FastAPI's TestClient and reset _items in each test".
    """
    mem = memory.active()
    if mem is None:
        return "memory is off for this job"
    lesson = lesson.strip()[:MAX_LESSON_CHARS]
    if not lesson:
        return "error: the lesson is empty"
    try:
        mem.record_lesson(lesson)
    except Exception as exc:
        return f"error: {exc}"
    return "recorded"
