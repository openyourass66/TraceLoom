"""Two-level per-entry privacy policy: normal or private (never sent to cloud)."""

import sqlite3
from typing import Literal

PrivacyLevel = Literal["normal", "private"]


def normalize_privacy(value: str | None, private: bool = False) -> PrivacyLevel:
    if value == "normal":
        return "normal"
    if value in ("private", "local_only"):
        return "private"
    return "private" if private else "normal"


def create_privacy_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS entry_private_mode (
            entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS revision_private_mode (
            entry_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            PRIMARY KEY (entry_id, version),
            FOREIGN KEY (entry_id, version) REFERENCES entry_revisions(entry_id, version) ON DELETE CASCADE
        )
    """)


def entry_privacy(connection: sqlite3.Connection, entry_id: str, private: bool) -> PrivacyLevel:
    del connection, entry_id
    return "private" if private else "normal"


def set_entry_privacy(connection: sqlite3.Connection, entry_id: str, level: PrivacyLevel) -> None:
    if level == "private":
        connection.execute("INSERT OR IGNORE INTO entry_private_mode (entry_id) VALUES (?)", (entry_id,))
    else:
        connection.execute("DELETE FROM entry_private_mode WHERE entry_id = ?", (entry_id,))


def is_derived_note(connection: sqlite3.Connection, entry_id: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM chat_note_sources WHERE note_id = ? LIMIT 1", (entry_id,)
    ).fetchone() is not None


def strongest_privacy(first: PrivacyLevel, second: PrivacyLevel) -> PrivacyLevel:
    return "private" if "private" in (first, second) else "normal"
