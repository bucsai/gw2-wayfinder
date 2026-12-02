import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pydantic_ai.exceptions import ContentFilterError, UsageLimitExceeded
from pydantic_ai.messages import ModelMessagesTypeAdapter

from app import agent, config, icons
from app.cache import Cache
from app.gw2 import GW2Client, GW2Error
from app.sessions import (
    Session,
    SessionStore,
    load_session,
    new_chat_id,
    plans_in,
    restore_plan,
    transcript,
)
from app.tools import Deps
from app.tools.sources import build_rewards_index
from app.transcripts import Record, Transcripts
from app.wiki import WikiClient

log = logging.getLogger("wayfinder")
STATIC_DIR = Path(__file__).parent.parent / "static"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not config.USER_ID_SECRET:
        raise RuntimeError("USER_ID_SECRET is not set.")
    with Cache(config.DATA_DIR / "cache.db") as cache, Transcripts(config.DATA_DIR / "transcripts.db") as transcripts:
        purge = asyncio.create_task(_purge_daily(transcripts))
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": config.USER_AGENT}) as http:
            app.state.gw2 = GW2Client(http, cache)
            app.state.wiki = WikiClient(http, cache)
            app.state.sessions = SessionStore()
            app.state.transcripts = transcripts
            rewards = asyncio.create_task(_index_rewards_daily(app.state.gw2))
            yield
            rewards.cancel()
        purge.cancel()


async def _purge_daily(transcripts: Transcripts) -> None:
    while True:
        transcripts.purge()
        await asyncio.sleep(86400)


async def _index_rewards_daily(gw2: GW2Client) -> None:
    while True:
        try:
            await build_rewards_index(gw2)
        except Exception as e:
            log.error("Building the achievement reward index failed: %s", type(e).__name__)
        await asyncio.sleep(86400)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    # Pages, scripts and styles must change together, so browsers check for a newer version before using their copy.
    response.headers.setdefault("Cache-Control", "no-cache")
    return response


class SessionRequest(BaseModel):
    session_id: str


class ChatRequest(SessionRequest):
    message: str = Field(min_length=1, max_length=2000)
    record: bool = False  # the user opted in to keeping this answer as a transcript


class OpenChatRequest(SessionRequest):
    chat_id: str | None  # None starts a new chat


class RatingRequest(SessionRequest):
    transcript_id: int
    rating: Literal["up", "down"] | None


def _session(request: Request, session_id: str, key: str) -> Session:
    session = request.app.state.sessions.get(session_id, key.strip())
    if session is None:
        raise HTTPException(401, "Session expired.")
    return session


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/icons/{kind}/{icon_id}.png")
async def game_icon(request: Request, kind: str, icon_id: str):
    """Outside /api/ so a page with many icons stays clear of the rate limit."""
    id_ = icons.parse_id(kind, icon_id)
    if id_ is None:
        raise HTTPException(404)
    found = await icons.icon(request.app.state.gw2, request.app.state.wiki, kind, id_)
    if found is None:
        return Response(status_code=404, headers={"Cache-Control": "public, max-age=86400"})
    image, media_type = found
    return Response(image, media_type=media_type, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.post("/api/session")
async def create_session(request: Request, x_gw2_key: str = Header()):
    key = x_gw2_key.strip()
    # Checked before the key is validated: starting a session makes several GW2 API calls.
    if not request.app.state.sessions.allow("session", key):
        raise HTTPException(429, "Too many new chats. Try again in a few minutes.")
    try:
        session = await load_session(request.app.state.gw2, key, request.app.state.transcripts)
    except GW2Error:
        raise HTTPException(401, "The API key is invalid or lacks the account permission.") from None
    session_id = request.app.state.sessions.add(session)
    return {"session_id": session_id, "account": session.account, "permissions": sorted(session.permissions)}


@app.post("/api/history")
async def history(request: Request, body: SessionRequest, x_gw2_key: str = Header()):
    session = _session(request, body.session_id, x_gw2_key)
    ratings = request.app.state.transcripts.ratings(list(session.kept.values()))
    return {"account": session.account, "messages": transcript(session, ratings)}


@app.post("/api/chat")
async def chat(request: Request, body: ChatRequest, x_gw2_key: str = Header()):
    state = request.app.state
    key = x_gw2_key.strip()
    session = _session(request, body.session_id, key)
    sessions = state.sessions
    if sessions.running(key):
        raise HTTPException(409, "Wait for the current answer to finish.")
    if sessions.server_busy():
        raise HTTPException(503, "Wayfinder is busy right now. Try again in a minute.")
    if not sessions.allow("message", key):
        raise HTTPException(429, "Too many messages. Try again in a few minutes.")
    # Taken here, not in the stream, so a second request cannot slip in before the stream starts.
    sessions.start_run(key)
    deps = Deps(state.gw2, state.wiki, key, session)
    transcripts = state.transcripts if body.record else None
    return StreamingResponse(_stream(deps, body.message, sessions, transcripts), media_type="application/x-ndjson")


@app.post("/api/rating")
async def rate(request: Request, body: RatingRequest, x_gw2_key: str = Header()):
    session = _session(request, body.session_id, x_gw2_key)
    # Only rows of this session's chat can be rated.
    if not request.app.state.transcripts.rate(body.transcript_id, session.chat_id, body.rating):
        raise HTTPException(404, "Answer not found.")
    return {"rating": body.rating}


@app.post("/api/chats")
async def list_chats(request: Request, body: SessionRequest, x_gw2_key: str = Header()):
    """The user's kept chats. Only titles, so no old chat reaches the model unless the user opens it."""
    session = _session(request, body.session_id, x_gw2_key)
    chats = request.app.state.transcripts.chats(session.user_id)
    restore = session.pseudo.restore
    return {
        "current": session.chat_id,
        "chats": [{"id": chat_id, "title": restore(title)[:80], "time": last} for chat_id, title, last in chats],
    }


@app.post("/api/chats/open")
async def open_chat(request: Request, body: OpenChatRequest, x_gw2_key: str = Header()):
    """Continue a kept chat, or start a new one. The chat's messages become the model's history."""
    session = _session(request, body.session_id, x_gw2_key)
    if request.app.state.sessions.running(x_gw2_key.strip()):
        raise HTTPException(409, "Wait for the current answer to finish.")
    if body.chat_id is None:
        session.chat_id, session.history, session.kept = new_chat_id(), [], {}
        return {"messages": []}
    turns = request.app.state.transcripts.chat(session.user_id, body.chat_id)
    if not turns:
        raise HTTPException(404, "Chat not found.")
    session.chat_id, session.history, session.kept = body.chat_id, [], {}
    restore = session.pseudo.restore
    messages = []
    for t in turns:
        answer: dict = {"role": "assistant", "text": restore(t.answer), "transcript": t.id, "rating": t.rating}
        if t.messages:
            session.kept[len(session.history)] = t.id
            run = ModelMessagesTypeAdapter.validate_json(t.messages)
            session.history += run
            if plans := plans_in(run):
                answer["plans"] = [restore_plan(session, p) for p in plans]
        messages += [{"role": "user", "text": restore(t.message)}, answer]
    return {"messages": messages}


@app.post("/api/chats/delete")
async def delete_chats(request: Request, body: SessionRequest, x_gw2_key: str = Header()):
    """Delete all kept chats of the user and start a new chat."""
    session = _session(request, body.session_id, x_gw2_key)
    if request.app.state.sessions.running(x_gw2_key.strip()):
        raise HTTPException(409, "Wait for the current answer to finish.")
    deleted = request.app.state.transcripts.delete_user(session.user_id)
    session.chat_id, session.history, session.kept = new_chat_id(), [], {}
    return {"deleted": deleted}


async def _stream(deps: Deps, message: str, sessions: SessionStore, transcripts: Transcripts | None):
    """Stream NDJSON events. Text is sent per line so aliases can be restored to real names."""
    session = deps.session
    record = Record(session.chat_id, config.MODEL, session.pseudo.scrub(message), user_id=session.user_id)
    started = time.monotonic()
    run_start = len(session.history)
    buffer = ""
    try:
        async for kind, value in agent.run(deps, message):
            if kind == "tool":
                record.tools.append(value)
                yield _event(tool=value)
            elif kind == "plan":
                yield _event(plan=restore_plan(session, value))
            elif kind == "result":
                usage = value.usage
                record.input_tokens, record.output_tokens = usage.input_tokens, usage.output_tokens
                record.messages = value.new_messages_json().decode()
            else:
                record.answer += value
                buffer += value
                lines, newline, buffer = buffer.rpartition("\n")
                if newline:
                    yield _event(text=session.pseudo.restore(lines + newline))
        if buffer:
            yield _event(text=session.pseudo.restore(buffer))
    except ContentFilterError as e:
        record.error = type(e).__name__
        yield _event(error="Sorry, I can't help with that request.")
    except UsageLimitExceeded as e:
        record.error = type(e).__name__
        yield _event(error="That question needed too many steps. Try a narrower question.")
    except Exception as e:
        record.error = type(e).__name__
        # Log the type only. Messages can contain player data.
        log.error("Chat failed: %s", record.error)
        yield _event(error="Something went wrong. Please try again.")
    finally:
        # Saved here so an answer cut off by a disconnect is kept too.
        sessions.end_run(deps.key)
        row_id = None
        if transcripts:
            record.duration = time.monotonic() - started
            row_id = _save(transcripts, record, session)
    if row_id and record.messages:
        session.kept[run_start] = row_id
    if row_id:
        yield _event(transcript=row_id)  # lets the user rate this answer


def _save(transcripts: Transcripts, record: Record, session: Session) -> int | None:
    try:
        transcripts.add_aliases(session.user_id, session.pseudo.hashes)
        return transcripts.add(record)
    except Exception as e:
        log.error("Saving transcript failed: %s", type(e).__name__)
        return None


def _event(**data) -> str:
    return json.dumps(data, ensure_ascii=False) + "\n"


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
