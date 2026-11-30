"""AgentCore Memory for devagent, with two kinds of actor.

- The developer, whose actor ID is the developer's ID. The intake agent's session manager saves the developer's
  turns as events and, before each model call, retrieves that developer's preferences. Nobody else's job reads them.
- The repository, whose actor ID is repo:<owner>_<name>. Its conventions are shared by every developer who works
  on it. main.py recalls them before planning and records each job's outcome, and the coder records lessons
  through a tool.

Events are the only way in: strategies read them in the background and write long-term records into the
namespaces set in agentcore/agentcore.json, seconds to a minute later. A record written in this job is not
retrievable in this job.
"""
import re

from bedrock_agentcore.memory import MemoryClient
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig, RetrievalConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager

from settings import settings

# The service's patterns: an actor ID may contain one colon, a session ID may not contain any.
DEVELOPER_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
SESSION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}")


class MemoryOff(RuntimeError):
    """Memory is not configured, or a request to it failed."""


def repo_actor(repo: str) -> str:
    """repo:yadv-arvind_shop-api for yadv-arvind/shop-api. A slash would nest one repo's namespace inside another's."""
    return "repo:" + re.sub(r"[^a-zA-Z0-9_-]", "_", repo)


def check_developer(developer) -> str:
    if not isinstance(developer, str) or not DEVELOPER_ID.fullmatch(developer):
        raise ValueError('"developer" must be letters, digits, "-" and "_", starting with a letter or digit, '
                         "at most 64 characters")
    return developer


def _namespace(template: str, actor: str) -> str:
    return template.format(actorId=actor)


def _texts(records: list[dict]) -> list[str]:
    out = []
    for record in records:
        if record.get("score", 1.0) < settings.memory.relevance_score:
            continue
        text = (record.get("content") or {}).get("text", "").strip()
        if text:
            out.append(text)
    return out


class Memory:
    """One job's view of AgentCore Memory: a developer, a repository and the Runtime session ID."""

    def __init__(self, developer: str, session_id: str, repo: str | None = None):
        if not settings.memory_id:
            raise MemoryOff("MEMORY_DEVAGENT_MEMORY_ID is not set")
        if not SESSION_ID.fullmatch(session_id):
            raise MemoryOff(f"session ID {session_id!r} is not valid for Memory")
        self.memory_id = settings.memory_id
        self.developer = check_developer(developer)
        self.session_id = session_id
        self.repo = repo or settings.memory.repo
        self.repo_actor = repo_actor(self.repo)
        self.client = MemoryClient(region_name=settings.region)

    # ---- the developer: handled by the Strands session manager ----

    def session_manager(self) -> AgentCoreMemorySessionManager:
        """Saves every turn of the agent it is given as an event for the developer, and injects the developer's
        preferences and facts into each user message as <user_context>. Pass it as Agent(session_manager=...)."""
        top = RetrievalConfig(top_k=settings.memory.top_k, relevance_score=settings.memory.relevance_score)
        config = AgentCoreMemoryConfig(
            memory_id=self.memory_id,
            actor_id=self.developer,
            session_id=self.session_id,
            retrieval_config={
                settings.memory.preferences_namespace: top,
                settings.memory.facts_namespace: top,
            },
        )
        return AgentCoreMemorySessionManager(agentcore_memory_config=config, region_name=settings.region)

    # ---- the repository: explicit calls ----

    def recall(self, actor: str, template: str, query: str) -> list[str]:
        records = self.client.retrieve_memories(
            memory_id=self.memory_id,
            namespace_path=_namespace(template, actor),
            query=query,
            top_k=settings.memory.top_k,
        )
        return _texts(records)

    def recall_conventions(self, query: str) -> list[str]:
        """The repository's facts and the reflections on earlier attempts, most relevant first."""
        facts = self.recall(self.repo_actor, settings.memory.facts_namespace, query)
        episodes = self.recall(self.repo_actor, settings.memory.episodes_namespace, query)
        return list(dict.fromkeys(facts + episodes))

    def _event(self, actor: str, messages: list[tuple[str, str]]) -> None:
        self.client.create_event(memory_id=self.memory_id, actor_id=actor, session_id=self.session_id,
                                 messages=messages)

    def record_lesson(self, lesson: str) -> None:
        self._event(self.repo_actor, [
            (f"What should devagent remember about the repository {self.repo}?", "USER"),
            (lesson, "ASSISTANT"),
        ])

    def record_feedback(self, text: str) -> None:
        """Feedback about the repository from a developer. It becomes a repo convention, visible to everyone."""
        self._event(self.repo_actor, [(f"Feedback from {self.developer} on a change to {self.repo}: {text}", "USER")])

    def record_episode(self, change: str, outcome: str) -> None:
        """What the job changed and how it went. The episodic strategy reflects on these across jobs.

        change is the spec's task titles, never the developer's request: a request can carry a personal
        preference, such as "I always want type hints", and anything written here is shared with every developer.
        """
        self._event(self.repo_actor, [
            (f"Change to {self.repo}: {change}", "USER"),
            (outcome, "ASSISTANT"),
        ])


# The job that is running, for the coder's tools. One job runs per session at a time.
_active: Memory | None = None
_notes = {"text": ""}


def activate(memory: Memory | None, notes: str = "") -> None:
    global _active
    _active = memory
    _notes["text"] = notes


def active() -> Memory | None:
    return _active


def notes() -> str:
    """The preferences and conventions recalled for this job, appended to every coder task."""
    return _notes["text"]


def injected_context(messages: list[dict], tag: str = "user_context") -> list[str]:
    """The records the session manager injected into the latest user message, one per line."""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        for block in message.get("content") or []:
            text = block.get("text", "") if isinstance(block, dict) else ""
            if text.startswith(f"<{tag}>"):
                inner = text[len(tag) + 2:].removesuffix(f"</{tag}>")
                return [line.strip() for line in inner.splitlines() if line.strip()]
        return []
    return []
