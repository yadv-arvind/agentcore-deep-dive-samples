"""The coder's tool for saving a lesson to the repository's shared memory. It does nothing when memory is off.

Looking lessons up is the recall_repo_conventions tool that memory.REPO_MEMORY, a Strands MemoryManager, adds.
"""
from strands import tool

import memory

MAX_LESSON_CHARS = 500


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
