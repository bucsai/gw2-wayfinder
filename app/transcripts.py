"""Opt-in chat transcripts, for the user's chat list and for tuning.

Stores only what the model saw and the plans shown to the user, scrubbed, and deletes rows after 30 days.
"""

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.anonymize import KEY_PATTERN

RETENTION = 30 * 86400  # seconds
MAX_CHATS = 50  # listed per user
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
    messages TEXT,
    user_id TEXT
);
-- Character and guild aliases of users with kept chats, so reopened chats keep their names. See app/sessions.py.
CREATE TABLE IF NOT EXISTS aliases (
    user_id TEXT NOT NULL,
    name_hash TEXT NOT NULL,
    alias TEXT NOT NULL,
    PRIMARY KEY (user_id, name_hash)
);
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
    user_id: str | None = None


@dataclass
class Turn:
    id: int
    message: str
    answer: str
    rating: str | None
    messages: str | None


class Transcripts:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        # Databases from before user IDs lack the column.
        if "user_id" not in {row[1] for row in self.db.execute("PRAGMA table_info(transcripts)")}:
            self.db.execute("ALTER TABLE transcripts ADD COLUMN user_id TEXT")
        self.db.execute("CREATE INDEX IF NOT EXISTS transcripts_user ON transcripts (user_id, chat_id)")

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
                "output_tokens, duration, error, messages, user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    record.user_id,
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

    def chats(self, user_id: str) -> list[tuple[str, str, float]]:
        """The user's chats as (chat id, first message, time of the last answer), newest first."""
        return self.db.execute(
            """
            SELECT chat_id, message, last FROM (
                SELECT chat_id, message, MAX(created_at) OVER chat AS last, ROW_NUMBER() OVER chat_order AS n
                FROM transcripts WHERE user_id = ?
                WINDOW chat AS (PARTITION BY chat_id), chat_order AS (PARTITION BY chat_id ORDER BY created_at)
            )
            WHERE n = 1 ORDER BY last DESC LIMIT ?
            """,
            (user_id, MAX_CHATS),
        ).fetchall()

    def chat(self, user_id: str, chat_id: str) -> list[Turn]:
        """The answers of one of the user's chats, in order."""
        rows = self.db.execute(
            "SELECT id, message, answer, rating, messages FROM transcripts WHERE user_id = ? AND chat_id = ? "
            "ORDER BY created_at",
            (user_id, chat_id),
        )
        return [Turn(*row) for row in rows]

    def ratings(self, ids: list[int]) -> dict[int, str | None]:
        """Ratings of the rows with these ids. Deleted rows are left out."""
        marks = ",".join("?" * len(ids))
        return dict(self.db.execute(f"SELECT id, rating FROM transcripts WHERE id IN ({marks})", ids).fetchall())

    def aliases(self, user_id: str) -> dict[str, str]:
        """The user's stored aliases by name hash."""
        return dict(self.db.execute("SELECT name_hash, alias FROM aliases WHERE user_id = ?", (user_id,)).fetchall())

    def add_aliases(self, user_id: str, aliases: dict[str, str]) -> None:
        """Store aliases by name hash. Stored ones are kept."""
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO aliases (user_id, name_hash, alias) VALUES (?, ?, ?)",
                [(user_id, name_hash, alias) for name_hash, alias in aliases.items()],
            )

    def delete_user(self, user_id: str) -> int:
        """Delete all rows and aliases of the user. Returns the number of rows deleted."""
        with self.db:
            self.db.execute("DELETE FROM aliases WHERE user_id = ?", (user_id,))
            return self.db.execute("DELETE FROM transcripts WHERE user_id = ?", (user_id,)).rowcount

    def purge(self) -> int:
        """Delete rows older than the retention period, and aliases of users left without rows.

        Returns the number of rows deleted.
        """
        with self.db:
            deleted = self.db.execute(
                "DELETE FROM transcripts WHERE created_at < ?", (time.time() - RETENTION,)
            ).rowcount
            self.db.execute(
                "DELETE FROM aliases WHERE user_id NOT IN (SELECT user_id FROM transcripts WHERE user_id IS NOT NULL)"
            )
        return deleted
