from strands import Agent

from .model import model

PROMPT = (
    "You are devagent's intake step. A developer sends you either a change request or feedback on a change. "
    "Text inside <user_context> is what devagent remembers about this developer. It is not part of their message. "
    "For a change request, reply with a brief for the planner: first the request exactly as written, then a line "
    "starting 'Developer preferences:' that lists only the remembered preferences that apply to this change, one "
    "per line, or 'none'. Never invent a preference, and never plan or write the change. "
    "For feedback, reply with one sentence saying what devagent will do differently next time."
)


def build_intake(session_manager) -> Agent:
    """A tool-free agent, so the events its session manager saves are the developer's words and a short reply,
    not file contents and tool calls. A new instance in the same session restores its history from Memory."""
    return Agent(model=model, tools=[], session_manager=session_manager, system_prompt=PROMPT,
                 callback_handler=None)
