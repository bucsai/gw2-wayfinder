"""In-memory chat sessions. Nothing here is written to disk."""

import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai.messages import ModelMessage, TextPart, ToolReturnPart, UserPromptPart

from app import config
from app.anonymize import Pseudonymizer
from app.gw2 import GW2Client
from app.transcripts import Transcripts

SESSION_TTL = 3600
RATE_WINDOW = 600  # seconds
RATE_LIMITS = {"message": 20, "session": 5}  # per key per RATE_WINDOW
MAX_RUNS = 5  # answers running at once, across all keys
RUN_TIMEOUT = 300  # seconds; a run lock older than this is ignored in case it was never released


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def user_id(account_id: str) -> str:
    """Pseudonymous user ID for kept chats. The same for all keys of an account, and not linkable without the secret."""
    return hmac.new(config.USER_ID_SECRET.encode(), account_id.encode(), "sha256").hexdigest()


def name_hasher(user_id: str) -> Callable[[str, str], str]:
    """Hash of a character or guild name for stored aliases. Per user, so users sharing a guild can't be linked."""

    def name_hash(kind: str, name: str) -> str:
        message = f"{user_id}:{kind}:{name.lower()}".encode()
        return hmac.new(config.USER_ID_SECRET.encode(), message, "sha256").hexdigest()

    return name_hash


def new_chat_id() -> str:
    return secrets.token_hex(8)


@dataclass
class Session:
    key_hash: str
    account: str  # real account name, shown only to the user
    permissions: set[str]
    pseudo: Pseudonymizer
    guilds: dict[str, str]  # guild id -> real name
    user_id: str
    history: list = field(default_factory=list)
    kept: dict[int, int] = field(default_factory=dict)  # history index where a kept answer starts -> transcript id
    wiki_fetches: int = 0
    chat_id: str = field(default_factory=new_chat_id)
    last_used: float = field(default_factory=time.time)


async def load_session(gw2: GW2Client, key: str, transcripts: Transcripts | None = None) -> Session:
    """Validate the key and register all known names with a new pseudonymizer, reusing the user's stored aliases."""
    token = await gw2.get("/tokeninfo", key=key)
    permissions = set(token.get("permissions", []))
    account = await gw2.get("/account", key=key)
    uid = user_id(account["id"])
    pseudo = Pseudonymizer(transcripts.aliases(uid) if transcripts else {}, name_hasher(uid))
    pseudo.alias(account["name"], "account")
    if "characters" in permissions:
        for name in await gw2.get("/characters", key=key):
            pseudo.alias(name, "character")
    guilds = {}
    for guild_id in account.get("guilds", []):
        guild = await gw2.get(f"/guild/{guild_id}", key=key)
        guilds[guild_id] = guild["name"]
        pseudo.alias(guild["name"], "guild")
    return Session(key_hash(key), account["name"], permissions, pseudo, guilds, uid)


def plan_of(part) -> dict | None:
    """The legendary plan that a plan_legendary result carries for the page, if part is one."""
    if isinstance(part, ToolReturnPart) and isinstance(part.metadata, dict):
        return part.metadata.get("plan")
    return None


def plans_in(messages: list[ModelMessage]) -> list[dict]:
    return [plan for m in messages for p in m.parts if (plan := plan_of(p))]


def restore_plan(session: Session, plan: dict) -> dict[str, Any]:
    return json.loads(session.pseudo.restore(json.dumps(plan, ensure_ascii=False)))


def transcript(session: Session, ratings: dict[int, str | None]) -> list[dict]:
    """The chat so far as user and assistant turns, with real names restored. Tool calls are left out, except the
    plans of plan_legendary, which the page shows above the answer.

    Kept answers that still exist get their transcript id and their rating from ratings.
    """
    turns: list[dict] = []
    kept_id = None

    def answer() -> dict:
        if not turns or turns[-1]["role"] != "assistant":
            turns.append({"role": "assistant", "text": ""})
            if kept_id in ratings:
                turns[-1] |= {"transcript": kept_id, "rating": ratings[kept_id]}
        return turns[-1]

    for i, message in enumerate(session.history):
        for part in message.parts:
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                turns.append({"role": "user", "text": part.content})
                kept_id = session.kept.get(i)
            elif isinstance(part, TextPart) and part.content:
                # Text parts of one answer are joined the same way they are streamed.
                turn = answer()
                turn["text"] += ("\n\n" if turn["text"] else "") + part.content
            elif plan := plan_of(part):
                answer().setdefault("plans", []).append(restore_plan(session, plan))
    return [{**turn, "text": session.pseudo.restore(turn["text"])} for turn in turns]


class SessionStore:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.request_times: dict[tuple[str, str], list[float]] = {}  # (kind, key hash) -> times
        self.runs: dict[str, float] = {}  # key hash -> start time of its running answer

    def add(self, session: Session) -> str:
        self._prune()
        session_id = secrets.token_urlsafe(24)
        self.sessions[session_id] = session
        return session_id

    def get(self, session_id: str, key: str) -> Session | None:
        session = self.sessions.get(session_id)
        if not session or session.key_hash != key_hash(key) or time.time() - session.last_used > SESSION_TTL:
            return None
        session.last_used = time.time()
        return session

    def allow(self, kind: str, key: str) -> bool:
        """Count a request of this kind ("message" or "session") for the key, unless the key is over its limit."""
        now = time.time()
        slot = (kind, key_hash(key))
        times = [t for t in self.request_times.get(slot, []) if now - t < RATE_WINDOW]
        allowed = len(times) < RATE_LIMITS[kind]
        if allowed:
            times.append(now)
        self.request_times[slot] = times
        return allowed

    def running(self, key: str) -> bool:
        started = self.runs.get(key_hash(key))
        return started is not None and time.time() - started < RUN_TIMEOUT

    def server_busy(self) -> bool:
        now = time.time()
        self.runs = {k: t for k, t in self.runs.items() if now - t < RUN_TIMEOUT}
        return len(self.runs) >= MAX_RUNS

    def start_run(self, key: str) -> None:
        self.runs[key_hash(key)] = time.time()

    def end_run(self, key: str) -> None:
        self.runs.pop(key_hash(key), None)

    def _prune(self) -> None:
        now = time.time()
        self.sessions = {k: s for k, s in self.sessions.items() if now - s.last_used <= SESSION_TTL}
        self.request_times = {k: t for k, t in self.request_times.items() if t and now - t[-1] < RATE_WINDOW}
