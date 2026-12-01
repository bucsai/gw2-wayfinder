import json
import time

from app.transcripts import Record, Transcripts, scrub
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
