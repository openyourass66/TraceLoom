"""Per-entry consent policy. Legacy private entries remain local only."""

import sqlite3
from typing import Literal

PrivacyLevel = Literal["normal", "private", "local_only"]


def create_privacy_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE entry_private_mode (
            entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE
        )
    """)
    connection.execute("""
        CREATE TABLE revision_private_mode (
            entry_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            PRIMARY KEY (entry_id, version),
            FOREIGN KEY (entry_id, version) REFERENCES entry_revisions(entry_id, version) ON DELETE CASCADE
        )
    """)


def entry_privacy(connection: sqlite3.Connection, entry_id: str, private: bool) -> PrivacyLevel:
    if not private:
        return "normal"
    exists = connection.execute("SELECT 1 FROM entry_private_mode WHERE entry_id = ?", (entry_id,)).fetchone()
    return "private" if exists else "local_only"


def set_entry_privacy(connection: sqlite3.Connection, entry_id: str, level: PrivacyLevel) -> None:
    if level == "private":
        connection.execute("INSERT OR IGNORE INTO entry_private_mode (entry_id) VALUES (?)", (entry_id,))
    else:
        connection.execute("DELETE FROM entry_private_mode WHERE entry_id = ?", (entry_id,))

    promote_relation_privacy(connection, "entry", entry_id, level)


def promote_relation_privacy(
    connection: sqlite3.Connection, kind: Literal["entry", "entity"], item_id: str, level: PrivacyLevel
) -> None:
    """Tighten even hidden edges inside the same transaction as their endpoint."""
    if level == "normal":
        return
    connection.execute("""
        UPDATE relations SET is_private = 1, privacy_level = :level
        WHERE (privacy_level = 'normal' OR (privacy_level = 'private' AND :level = 'local_only'))
          AND ((from_kind = :kind AND from_id = :id)
            OR (to_kind = :kind AND to_id = :id)
            OR (:kind = 'entry' AND source_entry_id = :id))
    """, {"kind": kind, "id": item_id, "level": level})


def is_derived_note(connection: sqlite3.Connection, entry_id: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM chat_note_sources WHERE note_id = ? LIMIT 1", (entry_id,)
    ).fetchone() is not None


def strongest_privacy(first: PrivacyLevel, second: PrivacyLevel) -> PrivacyLevel:
    if "local_only" in (first, second):
        return "local_only"
    return "private" if "private" in (first, second) else "normal"
