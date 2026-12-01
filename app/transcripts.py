"""Opt-in chat transcripts for tuning. Stores only what the model saw, scrubbed, and deletes rows after 30 days."""

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.anonymize import KEY_PATTERN

RETENTION = 30 * 86400  # seconds
EMAIL_PATTERN = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    chat_id TEXT NOT NULL,
    model TEXT NOT NULL,
    message TEXT NOT NULL,
    answer TEXT NOT NULL,
    tools TEXT NOT NULL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    duration REAL NOT NULL,
    error TEXT,
    rating TEXT,
    messages TEXT
)
"""


def scrub(text: str) -> str:
    """Remove emails and API keys. Names are already aliased by the pseudonymizer."""
    return EMAIL_PATTERN.sub("[email]", KEY_PATTERN.sub("[redacted]", text))


@dataclass
class Record:
    """One answer, as the model saw it: pseudonymized, never restored."""

    chat_id: str
    model: str
    message: str
    answer: str = ""
    tools: list[str] = field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration: float = 0.0
    error: str | None = None
    messages: str | None = None  # this run's messages as JSON


class Transcripts:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Transcripts:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def add(self, record: Record) -> int:
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO transcripts (created_at, chat_id, model, message, answer, tools, input_tokens, "
                "output_tokens, duration, error, messages) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    time.time(),
                    record.chat_id,
                    record.model,
                    scrub(record.message),
                    scrub(record.answer),
                    json.dumps(record.tools),
                    record.input_tokens,
                    record.output_tokens,
                    record.duration,
                    record.error,
                    scrub(record.messages) if record.messages else None,
                ),
            )
        return cursor.lastrowid or 0

    def rate(self, row_id: int, chat_id: str, rating: str | None) -> bool:
        """Set or clear the rating of a row of this chat. Returns False if there is no such row."""
        with self.db:
            cursor = self.db.execute(
                "UPDATE transcripts SET rating = ? WHERE id = ? AND chat_id = ?", (rating, row_id, chat_id)
            )
        return cursor.rowcount == 1

    def purge(self) -> int:
        """Delete rows older than the retention period. Returns the number deleted."""
        with self.db:
            return self.db.execute("DELETE FROM transcripts WHERE created_at < ?", (time.time() - RETENTION,)).rowcount
