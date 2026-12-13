"""Maintain the library's independently readable UTF-8 Markdown files."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import tempfile
import threading
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from entries import Workspace

MARKDOWN_DIR = "markdown"
QUEUE_BATCH_SIZE = 8


def _plain_path(path: Path, expected_type) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if reparse or not expected_type(info.st_mode):
        raise OSError("Unexpected Markdown projection path type")
    return True


def sync_markdown(data_dir: Path, entry_id: str, row: sqlite3.Row | None) -> None:
    """Atomically replace one body or remove its mirror after trashing."""
    if str(uuid.UUID(entry_id)) != entry_id:
        raise ValueError("Expected a canonical entry identifier")
    directory = data_dir / MARKDOWN_DIR
    if row is not None:
        directory.mkdir(exist_ok=True)
    if not _plain_path(directory, stat.S_ISDIR):
        return
    destination = directory / f"{entry_id}.md"
    exists = _plain_path(destination, stat.S_ISREG)
    if row is None:
        if exists:
            destination.unlink()
        return

    metadata = {
        "id": entry_id, "version": row["version"], "kind": row["kind"],
        "title": row["title"], "event_date": row["event_date"],
    }
    header = "\n".join(f"{name}: {json.dumps(value, ensure_ascii=False)}" for name, value in metadata.items())
    header = header.replace("\u0085", r"\u0085").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")
    content = f"---\n{header}\n---\n\n{row['body']}".encode("utf-8")
    if exists and destination.stat().st_size == len(content) and destination.read_bytes() == content:
        return

    staging = data_dir / "staging"
    if not _plain_path(staging, stat.S_ISDIR):
        raise OSError("Missing library staging directory")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=staging, prefix="markdown-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink()


def create_markdown_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE markdown_pending (
            entry_id TEXT PRIMARY KEY NOT NULL
        )
    """)
    for action, entry, condition in (
        ("INSERT", "NEW", "NEW.kind IN ('note', 'journal')"),
        ("UPDATE", "NEW", "OLD.kind IN ('note', 'journal') OR NEW.kind IN ('note', 'journal')"),
        ("DELETE", "OLD", "OLD.kind IN ('note', 'journal')"),
    ):
        connection.execute(f"""
            CREATE TRIGGER markdown_entry_{action.lower()} AFTER {action} ON entries
            WHEN {condition}
            BEGIN
                INSERT OR IGNORE INTO markdown_pending(entry_id) VALUES ({entry}.id);
            END
        """)
    queue_markdown_repair(connection)


def queue_markdown_repair(connection: sqlite3.Connection) -> None:
    connection.execute("""
        INSERT OR IGNORE INTO markdown_pending(entry_id)
        SELECT id FROM entries WHERE kind IN ('note', 'journal')
    """)


def discard_markdown_pending(connection: sqlite3.Connection) -> None:
    """Drop repair work when the workspace must not publish plaintext files."""
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'markdown_pending'"
    ).fetchone()
    # An unconditional DELETE also changes SQLite's file change counter on
    # an empty queue, forcing a full re-encryption after a no-op transaction.
    if row is not None and connection.execute("SELECT 1 FROM markdown_pending LIMIT 1").fetchone():
        connection.execute("DELETE FROM markdown_pending")


def drain_markdown(workspace: Workspace, *, after: str = "") -> str | None:
    """Process a bounded batch, preserving work that hits a filesystem error."""
    from entries import write_transaction

    if workspace.vault is not None:
        return None

    with write_transaction(workspace) as connection:
        rows = connection.execute(
            "SELECT entry_id FROM markdown_pending WHERE entry_id > ? ORDER BY entry_id LIMIT ?",
            (after, QUEUE_BATCH_SIZE),
        ).fetchall()
        for pending in rows:
            entry_id = pending["entry_id"]
            row = connection.execute(
                "SELECT version, kind, title, event_date, body FROM entries WHERE id = ? "
                "AND kind IN ('note', 'journal') AND deleted_at IS NULL", (entry_id,),
            ).fetchone()
            try:
                sync_markdown(workspace.data_dir, entry_id, row)
            except (OSError, ValueError):
                continue
            connection.execute("DELETE FROM markdown_pending WHERE entry_id = ?", (entry_id,))
    return rows[-1]["entry_id"] if len(rows) == QUEUE_BATCH_SIZE else None


@asynccontextmanager
async def maintain_markdown(workspace: Workspace):
    if workspace.vault is not None:
        # Encrypted workspaces must never project plaintext Markdown.  The
        # write path discards trigger-generated pending rows instead.
        yield
        return

    stop = threading.Event()

    def maintain() -> None:
        cursor = ""
        while not stop.is_set():
            try:
                cursor = drain_markdown(workspace, after=cursor) or ""
            except sqlite3.Error:
                cursor = ""
            stop.wait(0.05 if cursor else 1)

    worker = threading.Thread(target=maintain, name="workspace-markdown", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(worker.join, 0.5)
