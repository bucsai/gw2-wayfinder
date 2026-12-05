import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic_ai.exceptions import ContentFilterError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app import agent as agent_module
from app import config
from app.gw2 import BASE_URL, GW2Error
from app.sessions import user_id
from app.transcripts import Record
from app.wiki import API_URL as WIKI_API_URL
from tests import test_agent
from tests.test_agent import KEY, REAL_NAMES, gw2_api


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_ID_SECRET", "test-secret")
    with respx.mock:
        respx.route(host="testserver").pass_through()
        respx.route(url__startswith=BASE_URL).mock(side_effect=gw2_api)
        from app.main import app

        with TestClient(app) as client:
            yield client


async def reply(messages, info: AgentInfo):
    yield "Hello Character_A\nof Guild_A"


def test_session_and_chat_restore_real_names(client):
    response = client.post("/api/session", headers={"X-GW2-Key": KEY})
    assert response.status_code == 200
    assert response.json()["account"] == "Wanderer.1234"
    session_id = response.json()["session_id"]

    with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
        response = client.post(
            "/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi"}
        )
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events == [{"text": "Hello Zoe Lightfoot\n"}, {"text": "of Knights of Ascalon"}]
    assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")


def test_history_returns_chat_with_real_names(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
        client.post(
            "/api/chat",
            headers={"X-GW2-Key": KEY},
            json={"session_id": session_id, "message": "Where is Zoe Lightfoot?"},
        )

    response = client.post("/api/history", headers={"X-GW2-Key": KEY}, json={"session_id": session_id})
    assert response.json() == {
        "account": "Wanderer.1234",
        "messages": [
            {"role": "user", "text": "Where is Zoe Lightfoot?"},
            {"role": "assistant", "text": "Hello Zoe Lightfoot\nof Knights of Ascalon"},
        ],
    }
    response = client.post("/api/history", headers={"X-GW2-Key": "other"}, json={"session_id": session_id})
    assert response.status_code == 401


async def tool_reply(messages, info: AgentInfo):
    if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
        yield {0: DeltaToolCall("character_details", json.dumps({"character": "Character_A"}), tool_call_id="1")}
    else:
        yield "Character_A of Guild_A is a Ranger."


def chat_rows(client) -> list:
    return client.app.state.transcripts.db.execute(
        "SELECT chat_id, message, answer, tools, input_tokens, error, messages FROM transcripts"
    ).fetchall()


def test_chat_is_not_recorded_without_opt_in(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
        client.post("/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi"})
        client.post(
            "/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi", "record": False}
        )
    assert chat_rows(client) == []


def test_recorded_chat_has_no_real_names_or_key(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    message = f"What is Zoe Lightfoot of Knights of Ascalon? Mail wanderer@example.com, key {KEY}"
    with agent_module.agent.override(model=FunctionModel(stream_function=tool_reply)):
        response = client.post(
            "/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": message, "record": True}
        )
    assert "Zoe Lightfoot of Knights of Ascalon is a Ranger." in response.text

    [row] = chat_rows(client)
    chat_id, stored_message, answer, tools, input_tokens, error, messages = row
    assert len(chat_id) == 16
    assert stored_message == "What is Character_A of Guild_A? Mail [email], key [redacted]"
    assert answer == "Character_A of Guild_A is a Ranger."
    assert tools == '["character_details"]'
    assert input_tokens and error is None
    parts = [p for m in json.loads(messages) for p in m["parts"]]
    [tool_return] = [p for p in parts if p["part_kind"] == "tool-return"]
    assert "Ranger" in json.dumps(tool_return["content"])
    for name in REAL_NAMES:
        assert name.lower() not in repr(row).lower(), name


def chat_events(client, session_id: str, record: bool) -> list[dict]:
    with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
        response = client.post(
            "/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi", "record": record}
        )
    return [json.loads(line) for line in response.text.splitlines()]


def rate(client, session_id: str, transcript_id: int, rating: str | None, key: str = KEY):
    return client.post(
        "/api/rating",
        headers={"X-GW2-Key": key},
        json={"session_id": session_id, "transcript_id": transcript_id, "rating": rating},
    )


def stored_rating(client, transcript_id: int):
    db = client.app.state.transcripts.db
    return db.execute("SELECT rating FROM transcripts WHERE id = ?", (transcript_id,)).fetchone()[0]


def test_recorded_answers_can_be_rated_by_their_session(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    other_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    events = chat_events(client, session_id, record=True)
    transcript_id = events[-1]["transcript"]

    assert rate(client, session_id, transcript_id, "up").json() == {"rating": "up"}
    assert stored_rating(client, transcript_id) == "up"
    assert rate(client, session_id, transcript_id, "down").status_code == 200
    assert stored_rating(client, transcript_id) == "down"
    assert rate(client, session_id, transcript_id, None).status_code == 200
    assert stored_rating(client, transcript_id) is None

    assert rate(client, other_id, transcript_id, "up").status_code == 404  # another chat
    assert rate(client, session_id, transcript_id, "up", key="other").status_code == 401
    assert rate(client, session_id, transcript_id, "great").status_code == 422
    assert stored_rating(client, transcript_id) is None


def test_unrecorded_answers_cannot_be_rated(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    events = chat_events(client, session_id, record=False)
    assert not any("transcript" in e for e in events)
    assert rate(client, session_id, 1, "up").status_code == 404


def test_failed_answer_is_recorded_with_error_type(client):
    async def broken(messages, info: AgentInfo):
        raise RuntimeError("boom")
        yield ""

    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    with agent_module.agent.override(model=FunctionModel(stream_function=broken)):
        response = client.post(
            "/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi", "record": True}
        )
    assert '"error"' in response.text
    [row] = chat_rows(client)
    assert row[5] == "RuntimeError" and row[6] is None


def post(client, path: str, session_id: str, **body):
    return client.post(path, headers={"X-GW2-Key": KEY}, json={"session_id": session_id, **body})


def say(client, session_id: str, message: str, record: bool = True) -> list[dict]:
    with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
        response = post(client, "/api/chat", session_id, message=message, record=record)
    return [json.loads(line) for line in response.text.splitlines()]


def test_kept_chats_can_be_listed_opened_and_deleted(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    say(client, session_id, "Where is Zoe Lightfoot?")
    first = post(client, "/api/chats", session_id).json()["current"]
    say(client, session_id, "And Bob Stone?")
    post(client, "/api/chats/open", session_id, chat_id=None)
    say(client, session_id, "Not kept", record=False)
    say(client, session_id, "Second chat")

    chats = post(client, "/api/chats", session_id).json()["chats"]
    assert [c["title"] for c in chats] == ["Second chat", "Where is Zoe Lightfoot?"]
    assert chats[1]["id"] == first

    # A new session, as after a reload: the old chat continues with its history.
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    messages = post(client, "/api/chats/open", session_id, chat_id=first).json()["messages"]
    assert [m["text"] for m in messages] == [
        "Where is Zoe Lightfoot?",
        "Hello Zoe Lightfoot\nof Knights of Ascalon",
        "And Bob Stone?",
        "Hello Zoe Lightfoot\nof Knights of Ascalon",
    ]
    assert messages[1]["transcript"] and messages[1]["rating"] is None
    assert rate(client, session_id, messages[1]["transcript"], "up").status_code == 200
    seen = []

    async def model(history, info: AgentInfo):
        seen.append(repr(history))
        yield "ok"

    with agent_module.agent.override(model=FunctionModel(stream_function=model)):
        post(client, "/api/chat", session_id, message="Third", record=True)
    assert "Character_B" in seen[0] and "Bob Stone" not in seen[0]
    assert len(client.app.state.transcripts.chat(client.app.state.sessions.sessions[session_id].user_id, first)) == 3

    assert post(client, "/api/chats/delete", session_id).json() == {"deleted": 4}
    assert post(client, "/api/chats", session_id).json()["chats"] == []
    assert post(client, "/api/chats/open", session_id, chat_id=first).status_code == 404


def test_history_includes_ratings_of_kept_answers(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    kept = say(client, session_id, "kept")[-1]["transcript"]
    say(client, session_id, "not kept", record=False)
    rate(client, session_id, kept, "up")

    def answers():
        messages = post(client, "/api/history", session_id).json()["messages"]
        return [{k: v for k, v in m.items() if k != "text"} for m in messages if m["role"] == "assistant"]

    assert answers() == [{"role": "assistant", "transcript": kept, "rating": "up"}, {"role": "assistant"}]
    chat_id = post(client, "/api/chats", session_id).json()["current"]
    post(client, "/api/chats/open", session_id, chat_id=None)
    post(client, "/api/chats/open", session_id, chat_id=chat_id)
    assert answers() == [{"role": "assistant", "transcript": kept, "rating": "up"}]
    post(client, "/api/chats/delete", session_id)
    assert answers() == []


def test_aliases_stay_when_characters_change(client, monkeypatch):
    def new_session() -> tuple[dict[str, str], str]:
        session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
        session = client.app.state.sessions.sessions[session_id]
        return session.pseudo.to_real, session_id

    to_real, session_id = new_session()
    assert to_real["Character_B"] == "Bob Stone"
    say(client, session_id, "kept")
    stored = client.app.state.transcripts.db.execute("SELECT name_hash, alias FROM aliases").fetchall()
    assert len(stored) == 3 and not any(name in repr(stored) for name in REAL_NAMES)

    # Zoe was deleted and Ann is new: Bob keeps his alias and Ann gets the next free one.
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/characters", ["Ann", "Bob Stone"])
    to_real, session_id = new_session()
    assert {a: r for a, r in to_real.items() if a.startswith("Character")} == {
        "Character_B": "Bob Stone",
        "Character_C": "Ann",
    }

    post(client, "/api/chats/delete", session_id)
    to_real, _ = new_session()
    assert to_real["Character_A"] == "Ann"


def test_chats_of_other_users_cannot_be_opened(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    client.app.state.transcripts.add(Record("other", "m", "hi", user_id="someone-else"))
    assert post(client, "/api/chats", session_id).json()["chats"] == []
    assert post(client, "/api/chats/open", session_id, chat_id="other").status_code == 404
    assert post(client, "/api/chats/delete", session_id).json() == {"deleted": 0}
    other_key = client.post("/api/chats", headers={"X-GW2-Key": "other"}, json={"session_id": session_id})
    assert other_key.status_code == 401


def test_user_id_depends_on_account_and_secret(monkeypatch):
    monkeypatch.setattr(config, "USER_ID_SECRET", "a")
    first = user_id("account-guid")
    assert first == user_id("account-guid") != user_id("other-guid")
    assert "account-guid" not in first
    monkeypatch.setattr(config, "USER_ID_SECRET", "b")
    assert user_id("account-guid") != first


def test_server_needs_user_id_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "USER_ID_SECRET", "")
    from app.main import app

    with pytest.raises(RuntimeError, match="USER_ID_SECRET"), TestClient(app):
        pass


def test_new_sessions_are_rate_limited(client):
    statuses = [client.post("/api/session", headers={"X-GW2-Key": KEY}).status_code for _ in range(6)]
    assert statuses == [200] * 5 + [429]


def test_one_answer_at_a_time_per_key(client):
    sessions = client.app.state.sessions
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    other_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]

    def chat(sid):
        with agent_module.agent.override(model=FunctionModel(stream_function=reply)):
            return client.post("/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": sid, "message": "hi"})

    sessions.start_run(KEY)
    assert chat(other_id).status_code == 409  # another session with the same key
    sessions.end_run(KEY)
    assert chat(session_id).status_code == 200
    assert not sessions.running(KEY)  # released when the stream ends


def test_server_wide_cap_on_running_answers(client):
    sessions = client.app.state.sessions
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    for i in range(5):
        sessions.start_run(f"other-key-{i}")
    response = client.post("/api/chat", headers={"X-GW2-Key": KEY}, json={"session_id": session_id, "message": "hi"})
    assert response.status_code == 503


def test_chat_requires_matching_key(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    response = client.post(
        "/api/chat", headers={"X-GW2-Key": "other"}, json={"session_id": session_id, "message": "hi"}
    )
    assert response.status_code == 401
    assert client.post("/api/chat", json={"session_id": session_id, "message": "hi"}).status_code == 422


def test_invalid_key_is_rejected(client):
    response = client.post("/api/session", headers={"X-GW2-Key": "bad"})
    assert response.status_code == 401


def test_static_page(client):
    assert "GW2 Wayfinder" in client.get("/").text
    assert "Privacy notice" in client.get("/privacy.html").text
    assert client.get("/app.js").headers["Cache-Control"] == "no-cache"


ICON_URL = "https://render.guildwars2.com/file/ABC/123.png"


def test_icons_are_fetched_once_and_cached(client, monkeypatch):
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/items", [{"id": 2, "name": "Mystic Coin", "icon": ICON_URL}])
    render = respx.get(ICON_URL).respond(200, content=b"png", headers={"Content-Type": "image/png"})
    for _ in range(2):
        response = client.get("/icons/item/2.png")
        assert response.status_code == 200
        assert response.content == b"png"
        assert response.headers["Content-Type"] == "image/png"
        assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert render.call_count == 1


def test_icon_misses_are_cached(client, monkeypatch):
    items = [{"id": 1, "name": "No icon"}, {"id": 2, "name": "Broken", "icon": ICON_URL}]
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/items", items)
    render = respx.get(ICON_URL).respond(500)
    for _ in range(2):
        assert client.get("/icons/item/1.png").status_code == 404
        assert client.get("/icons/item/2.png").status_code == 404
    assert render.call_count == 1


def test_icons_only_come_from_the_render_service(client, monkeypatch):
    other = "https://example.com/file/ABC/123.png"
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/items", [{"id": 2, "name": "Mystic Coin", "icon": other}])
    fetch = respx.get(other).respond(200, content=b"png", headers={"Content-Type": "image/png"})
    assert client.get("/icons/item/2.png").status_code == 404
    assert not fetch.called


def test_icon_route_accepts_only_known_kinds_and_ids(client):
    paths = ["/icons/guild/2.png", "/icons/item/abc.png", "/icons/item/0.png", "/icons/item/2", "/icons/item/Â².png"]
    paths += ["/icons/profession/2.png", "/icons/profession/warrior.png", "/icons/profession/War%20rior.png"]
    for path in paths:
        assert client.get(path).status_code == 404


WIKI_ICON_URL = "https://wiki.guildwars2.com/images/a/ab/Icon.png"


@pytest.fixture
def professions(monkeypatch):
    monkeypatch.setattr("app.wiki.MIN_INTERVAL", 0)
    warrior = {"id": "Warrior", "icon_big": ICON_URL, "specializations": [4, 18]}
    specs = [{"id": 4, "name": "Strength", "elite": False}, {"id": 18, "name": "Berserker", "elite": True}]
    specs[1]["profession_icon_big"] = ICON_URL
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/professions", [warrior])
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/specializations", specs)
    respx.get(ICON_URL).respond(200, content=b"api", headers={"Content-Type": "image/png"})
    respx.get(WIKI_ICON_URL).respond(200, content=b"wiki", headers={"Content-Type": "image/png"})


def test_profession_icons_come_from_the_wiki(client, professions):
    info = {"query": {"pages": [{"title": "File:A.png", "imageinfo": [{"url": WIKI_ICON_URL}]}]}}
    wiki = respx.get(WIKI_API_URL).respond(200, json=info)
    assert client.get("/icons/profession/Warrior.png").content == b"wiki"
    assert client.get("/icons/profession/Berserker.png").content == b"wiki"
    assert wiki.calls[0].request.url.params["titles"] == "File:Warrior tango icon 48px.png"
    assert wiki.calls[1].request.url.params["titles"] == "File:Berserker tango icon 48px.png"
    # Only professions and elite specializations from the API reach the wiki.
    assert client.get("/icons/profession/Strength.png").status_code == 404
    assert client.get("/icons/profession/Guardian.png").status_code == 404
    assert wiki.call_count == 2


def test_profession_icons_fall_back_to_the_api(client, professions):
    respx.get(WIKI_API_URL).respond(200, json={"query": {"pages": [{"title": "File:A.png", "missing": True}]}})
    assert client.get("/icons/profession/Warrior.png").content == b"api"
    assert client.get("/icons/profession/Berserker.png").content == b"api"


def test_discipline_icons_use_crafting_station_files(client, monkeypatch):
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/files", [{"id": "map_crafting_cook", "icon": ICON_URL}])
    respx.get(ICON_URL).respond(200, content=b"png", headers={"Content-Type": "image/png"})
    assert client.get("/icons/discipline/Chef.png").content == b"png"


def test_coin_icons(client, monkeypatch):
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/files", [{"id": "ui_coin_gold", "icon": ICON_URL}])
    respx.get(ICON_URL).respond(200, content=b"png", headers={"Content-Type": "image/png"})
    assert client.get("/icons/coin/gold.png").content == b"png"
    assert client.get("/icons/coin/platinum.png").status_code == 404


def test_profession_icons_retry_the_wiki_later(client, professions):
    respx.get(WIKI_API_URL).respond(503)
    assert client.get("/icons/profession/Warrior.png").content == b"api"
    cache = client.app.state.gw2.cache  # type: ignore[attr-defined]
    assert cache.db.execute("SELECT expires_at FROM cache WHERE key = 'icon:profession/Warrior'").fetchone()[0]


PLAN = {"tree": {"name": "Character_A's Helm"}}
RESTORED_PLAN = {"tree": {"name": "Zoe Lightfoot's Helm"}}


def plan_run() -> list:
    return [
        ModelRequest(parts=[UserPromptPart("plan it")]),
        ModelResponse(parts=[ToolCallPart("plan_legendary", {"item_id": 1}, tool_call_id="1")]),
        ModelRequest(parts=[ToolReturnPart("plan_legendary", "{}", tool_call_id="1", metadata={"plan": PLAN})]),
        ModelResponse(parts=[TextPart("Next steps")]),
    ]


def test_plans_are_streamed_with_real_names(client, monkeypatch):
    async def run(deps, message):
        yield "plan", PLAN
        yield "text", "Next steps"

    monkeypatch.setattr(agent_module, "run", run)
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    response = post(client, "/api/chat", session_id, message="plan it")
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"plan": RESTORED_PLAN},
        {"text": "Next steps"},
    ]


def test_plans_show_again_in_history_and_kept_chats(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    session = client.app.state.sessions.sessions[session_id]
    session.history = plan_run()
    answer = {"role": "assistant", "text": "Next steps", "plans": [RESTORED_PLAN]}
    assert post(client, "/api/history", session_id).json()["messages"][1] == answer

    messages = ModelMessagesTypeAdapter.dump_json(plan_run()).decode()
    record = Record("chat1", "model", "plan it", "Next steps", messages=messages, user_id=session.user_id)
    client.app.state.transcripts.add(record)
    [_, reopened] = post(client, "/api/chats/open", session_id, chat_id="chat1").json()["messages"]
    assert reopened["plans"] == [RESTORED_PLAN]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ContentFilterError("blocked"), "Sorry, I can't help with that request."),
        (UsageLimitExceeded("too many requests"), "That question needed too many steps. Try a narrower question."),
    ],
)
def test_model_errors_are_explained_to_the_user(client, error, message):
    async def failing(messages, info: AgentInfo):
        raise error
        yield ""

    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    with agent_module.agent.override(model=FunctionModel(stream_function=failing)):
        response = post(client, "/api/chat", session_id, message="hi")
    assert json.loads(response.text.splitlines()[-1]) == {"error": message}


def test_messages_are_rate_limited(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    while client.app.state.sessions.allow("message", KEY):
        pass
    assert post(client, "/api/chat", session_id, message="hi").status_code == 429


def test_chats_cannot_change_while_an_answer_runs(client):
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    client.app.state.sessions.start_run(KEY)
    assert post(client, "/api/chats/open", session_id, chat_id=None).status_code == 409
    assert post(client, "/api/chats/delete", session_id).status_code == 409


def test_answer_is_sent_when_saving_the_transcript_fails(client, monkeypatch, caplog):
    def fail(record):
        raise RuntimeError("Zoe Lightfoot")

    monkeypatch.setattr(client.app.state.transcripts, "add", fail)
    session_id = client.post("/api/session", headers={"X-GW2-Key": KEY}).json()["session_id"]
    events = say(client, session_id, "hi")
    assert "".join(e.get("text", "") for e in events) == "Hello Zoe Lightfoot\nof Knights of Ascalon"
    assert not any("transcript" in e or "error" in e for e in events)
    assert "RuntimeError" in caplog.text and "Zoe" not in caplog.text


def test_icons_are_missing_when_the_api_fails(client, monkeypatch):
    async def api_down(*args, **kwargs):
        raise GW2Error("GW2 API returned HTTP 503.")

    gw2 = client.app.state.gw2
    monkeypatch.setattr(gw2, "get_cached", api_down)
    monkeypatch.setattr(gw2, "get_many", api_down)
    assert client.get("/icons/profession/Warrior.png").status_code == 404
    assert client.get("/icons/item/2.png").status_code == 404


def test_icons_are_missing_when_the_download_fails(client, monkeypatch):
    monkeypatch.setitem(test_agent.RESPONSES, "/v2/items", [{"id": 3, "name": "Mystic Coin", "icon": ICON_URL}])
    respx.get(ICON_URL).mock(side_effect=httpx.ConnectError("down"))
    assert client.get("/icons/item/3.png").status_code == 404
