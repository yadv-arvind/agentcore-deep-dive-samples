from strands import Agent

from .model import model

ACK = "Noted."

PROMPT = (
    "You are devagent's intake step. A developer sends you a change request or feedback on a change. "
    f"Reply with exactly one word: {ACK} "
    "Do not restate, summarise or add to the message, and never mention preferences or <user_context>."
)


def build_intake(session_manager) -> Agent:
    """A tool-free agent that only acknowledges. It exists to drive its session manager, which saves the developer's
    message as an event and retrieves their preferences before the model call. Its reply is saved as an event too,
    so it must carry nothing: a reply that summarised preferences could invent some, and extraction would store
    them as the developer's. A new instance in the same session restores its history from Memory."""
    return Agent(model=model, tools=[], session_manager=session_manager, system_prompt=PROMPT,
                 callback_handler=None)


def unexpected(reply: str) -> bool:
    """True when the model said more than the acknowledgement, so the run shows it."""
    return reply.strip().rstrip(".").lower() != ACK.rstrip(".").lower()
