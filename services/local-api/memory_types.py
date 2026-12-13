"""Memory topics are independent of evidence nature and workspace categories."""

import sqlite3
from typing import Literal

MemoryType = Literal["person", "event", "idea", "state", "knowledge"]


def create_memory_types(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE memory_types (
            entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            memory_type TEXT NOT NULL CHECK (memory_type IN ('person','event','idea','state','knowledge'))
        )
    """)


def set_memory_type(connection: sqlite3.Connection, entry_id: str, topic: MemoryType | None) -> None:
    if topic is None:
        connection.execute("DELETE FROM memory_types WHERE entry_id = ?", (entry_id,))
    else:
        connection.execute(
            "INSERT INTO memory_types (entry_id, memory_type) VALUES (?, ?) "
            "ON CONFLICT(entry_id) DO UPDATE SET memory_type = excluded.memory_type",
            (entry_id, topic),
        )
