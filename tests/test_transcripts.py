import json
import sqlite3
import time
from contextlib import closing

from app.transcripts import SCHEMA, Record, Transcripts, scrub
from tests.test_agent import KEY


def test_scrub_removes_emails_and_keys():
    text = f"Mail me at zoe.l+gw2@example.co.uk, my key is {KEY}. Character_A is fine."
    assert scrub(text) == "Mail me at [email], my key is [redacted]. Character_A is fine."


def test_add_scrubs_and_stores(tmp_path):
    with Transcripts(tmp_path / "transcripts.db") as transcripts:
        record = Record("chat1", "test-model", "hi from a@b.com", answer="Hello Character_A", tools=["wallet"])
        record.messages = json.dumps([{"content": f"key {KEY}"}])
        row_id = transcripts.add(record)
        row = transcripts.db.execute(
            "SELECT chat_id, message, answer, tools, messages, rating FROM transcripts WHERE id = ?", (row_id,)
        ).fetchone()
    messages = '[{"content": "key [redacted]"}]'
    assert row == ("chat1", "hi from [email]", "Hello Character_A", '["wallet"]', messages, None)


def test_purge_deletes_rows_after_30_days(monkeypatch):
    with Transcripts(":memory:") as transcripts:
        transcripts.add(Record("old", "m", "a"))
        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now + 29 * 86400)
        transcripts.add(Record("new", "m", "b"))
        assert transcripts.purge() == 0

        monkeypatch.setattr(time, "time", lambda: now + 31 * 86400)
        assert transcripts.purge() == 1
        assert transcripts.db.execute("SELECT chat_id FROM transcripts").fetchall() == [("new",)]


def test_chats_are_listed_per_user_newest_first(monkeypatch):
    now = time.time()
    with Transcripts(":memory:") as transcripts:
        for i, (chat_id, message, user_id) in enumerate(
            [("a", "first in a", "u1"), ("b", "only in b", "u1"), ("a", "second in a", "u1"), ("c", "x", "u2")]
        ):
            monkeypatch.setattr(time, "time", lambda i=i: now + i)
            transcripts.add(Record(chat_id, "m", message, user_id=user_id))
        assert transcripts.chats("u1") == [("a", "first in a", now + 2), ("b", "only in b", now + 1)]
        assert [t.message for t in transcripts.chat("u1", "a")] == ["first in a", "second in a"]
        assert transcripts.chat("u2", "a") == []
        assert transcripts.delete_user("u1") == 3
        assert transcripts.db.execute("SELECT chat_id FROM transcripts").fetchall() == [("c",)]


def test_user_id_column_is_added_to_old_databases(tmp_path):
    path = tmp_path / "transcripts.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA.replace(",\n    user_id TEXT", ""))
    with Transcripts(path) as transcripts:
        transcripts.add(Record("a", "m", "hi", user_id="u1"))
        assert transcripts.chats("u1")[0][:2] == ("a", "hi")


def test_aliases_are_kept_per_user_and_deleted_with_their_chats(monkeypatch):
    with Transcripts(":memory:") as transcripts:
        transcripts.add_aliases("u1", {"h1": "Character_A"})
        transcripts.add_aliases("u1", {"h1": "Character_B", "h2": "Guild_A"})
        transcripts.add_aliases("u2", {"h1": "Character_C"})
        assert transcripts.aliases("u1") == {"h1": "Character_A", "h2": "Guild_A"}

        transcripts.add(Record("a", "m", "hi", user_id="u1"))
        transcripts.purge()
        assert transcripts.aliases("u1") and not transcripts.aliases("u2")

        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now + 31 * 86400)
        transcripts.purge()
        assert not transcripts.aliases("u1")

        transcripts.add_aliases("u1", {"h1": "Character_A"})
        transcripts.delete_user("u1")
        assert not transcripts.aliases("u1")
