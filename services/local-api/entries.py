"""SQLite persistence, schema migration, and entry endpoints for 知迹."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from markdown_projection import create_markdown_schema, queue_markdown_repair
from privacy import PrivacyLevel, create_privacy_schema, entry_privacy, set_entry_privacy, strongest_privacy
from search import rebuild_search_index, sync_search_entry

DATA_VERSION = 16
DATABASE_FILENAME = "zhiji.sqlite3"
ORIGINALS_DIRNAME = "originals"
STAGING_DIRNAME = "staging"
BACKUPS_DIRNAME = "backups"
TITLE_MAX_LENGTH = 300
BODY_MAX_LENGTH = 5_000_000
CATEGORY_MAX_LENGTH = 100
TAG_MAX_LENGTH = 64
MAX_TAGS = 50

EVENT_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ENTRY_SUMMARY_COLUMNS = (
    "id, kind, title, event_date, category, tags, is_private, "
    "version, created_at, updated_at, deleted_at"
)
ENTRY_COLUMNS = f"{ENTRY_SUMMARY_COLUMNS}, body"

SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE entries (
        id TEXT PRIMARY KEY NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('note', 'journal')),
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        event_date TEXT,
        category TEXT,
        tags TEXT NOT NULL DEFAULT '[]',
        is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
        version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        deleted_at TEXT,
        CHECK (kind <> 'journal' OR event_date IS NOT NULL)
    )
    """,
    "CREATE INDEX entries_order_index ON entries (deleted_at, updated_at DESC, id ASC)",
    """
    CREATE TABLE entry_originals (
        sha256 TEXT PRIMARY KEY NOT NULL,
        entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        media_type TEXT NOT NULL,
        byte_size INTEGER NOT NULL,
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX entry_originals_entry_index ON entry_originals (entry_id)",
)

ENTRY_REVISION_COLUMNS = "kind, title, body, event_date, category, tags, is_private"
ENTRY_REVISIONS_SCHEMA = """
    CREATE TABLE entry_revisions (
        entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        version INTEGER NOT NULL CHECK (version >= 1),
        kind TEXT NOT NULL CHECK (kind IN ('note', 'journal')),
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        event_date TEXT,
        category TEXT,
        tags TEXT NOT NULL,
        is_private INTEGER NOT NULL CHECK (is_private IN (0, 1)),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (entry_id, version),
        CHECK (kind <> 'journal' OR event_date IS NOT NULL)
    )
"""

REPORT_DECISIONS_SCHEMA = """
    CREATE TABLE report_decisions (
        fingerprint TEXT PRIMARY KEY NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('saved', 'ignored')),
        updated_at TEXT NOT NULL
    )
"""

ATTACHMENTS_SCHEMA = """
    CREATE TABLE entry_attachments (
        id TEXT PRIMARY KEY NOT NULL,
        entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        sha256 TEXT NOT NULL,
        name TEXT NOT NULL,
        media_type TEXT NOT NULL,
        byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
        relative_path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (entry_id, sha256)
    )
"""

CHAT_TURNS_SCHEMA = """
    CREATE TABLE chat_turns (
        thread_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        mode TEXT NOT NULL CHECK (mode IN ('plain', 'library')),
        question TEXT NOT NULL,
        answer TEXT NOT NULL,
        model TEXT NOT NULL,
        created_at TEXT NOT NULL,
        sources TEXT NOT NULL,
        paragraphs TEXT NOT NULL,
        PRIMARY KEY (thread_id, seq)
    )
"""


class WorkspaceError(Exception):
    """A startup failure that is reported only through a stable label."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.label = label


@dataclass
class Workspace:
    """Resolved data directory paths plus the single in-process write lock."""

    data_dir: Path
    database_path: Path
    originals_dir: Path
    staging_dir: Path
    backups_dir: Path
    lock: threading.RLock = field(default_factory=threading.RLock)

    def connect(self, *, foreign_keys: bool = True) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path, timeout=5.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON" if foreign_keys else "PRAGMA foreign_keys = OFF")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


@contextmanager
def read_connection(workspace: Workspace) -> Iterator[sqlite3.Connection]:
    """Yield a per-request connection inside a read transaction."""

    connection = workspace.connect()
    try:
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


@contextmanager
def write_transaction(
    workspace: Workspace, *, foreign_keys: bool = True
) -> Iterator[sqlite3.Connection]:
    """Serialize writers in-process and commit or roll back one transaction."""

    with workspace.lock:
        connection = workspace.connect(foreign_keys=foreign_keys)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def open_workspace(data_dir: Path) -> Workspace:
    """Create or migrate the workspace database while the data lock is held."""

    workspace = Workspace(
        data_dir=data_dir,
        database_path=data_dir / DATABASE_FILENAME,
        originals_dir=data_dir / ORIGINALS_DIRNAME,
        staging_dir=data_dir / STAGING_DIRNAME,
        backups_dir=data_dir / BACKUPS_DIRNAME,
    )
    try:
        workspace.originals_dir.mkdir(parents=True, exist_ok=True)
        workspace.staging_dir.mkdir(parents=True, exist_ok=True)
        workspace.backups_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise WorkspaceError("E_DATA_DIR_UNAVAILABLE") from None
    try:
        _initialize_database(workspace)
        _clear_staging(workspace)
        with write_transaction(workspace) as connection:
            queue_markdown_repair(connection)
    except WorkspaceError:
        raise
    except (OSError, sqlite3.Error):
        raise WorkspaceError("E_DB_UNREADABLE") from None
    return workspace


def _initialize_database(workspace: Workspace) -> None:
    try:
        existing = workspace.database_path.stat().st_size > 0
    except FileNotFoundError:
        existing = False
    except OSError:
        raise WorkspaceError("E_DB_UNREADABLE") from None
    version = _read_user_version(workspace.database_path) if existing else 0
    if version not in range(DATA_VERSION + 1):
        raise WorkspaceError("E_DB_VERSION_UNSUPPORTED")
    if existing:
        if version == 0:
            _ensure_no_business_tables(workspace)
        else:
            _verify_schema(workspace, version)
        if version < DATA_VERSION:
            _publish_migration_backup(workspace, version + 1)

    _enable_wal(workspace)
    if version < DATA_VERSION:
        # Replacing the parent table requires foreign keys to be disabled on
        # this connection before BEGIN. Check all references before COMMIT.
        with write_transaction(workspace, foreign_keys=version >= 3) as connection:
            if version == 0:
                for statement in SCHEMA_V1:
                    connection.execute(statement)
            if version < 2:
                rebuild_search_index(connection)
            if version < 3:
                _migrate_memory_schema(connection)
            if version < 4:
                from relationships import create_relationship_schema

                create_relationship_schema(connection)
            if version < 5:
                connection.execute(ENTRY_REVISIONS_SCHEMA)
            if version < 6:
                connection.execute(ATTACHMENTS_SCHEMA)
            if version < 7:
                from organization import create_organization_schema

                create_organization_schema(connection)
            if version < 8:
                from cloud_audit import create_audit_schema

                create_audit_schema(connection)
            if version < 9:
                create_privacy_schema(connection)
            if version < 10:
                from auto_organizer import create_organizer_schema

                create_organizer_schema(connection)
            if version < 11:
                create_markdown_schema(connection)
            if version < 12:
                from relationships import migrate_relationship_privacy

                migrate_relationship_privacy(connection)
            if version < 13:
                from memory_types import create_memory_types

                from memory_reviews import create_review_schema

                create_memory_types(connection)
                create_review_schema(connection)
            if version < 14:
                from relation_suggestions import create_dismissals

                create_dismissals(connection)
            if version < 15:
                connection.execute(REPORT_DECISIONS_SCHEMA)
            if version < 16:
                connection.execute(CHAT_TURNS_SCHEMA)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise WorkspaceError("E_DB_UNREADABLE")
            connection.execute(f"PRAGMA user_version = {DATA_VERSION}")


def _migrate_memory_schema(connection: sqlite3.Connection) -> None:
    from memories import create_memory_schema

    entry_schema = SCHEMA_V1[0].replace("CREATE TABLE entries", "CREATE TABLE entries_v3")
    entry_schema = entry_schema.replace("('note', 'journal')", "('note', 'journal', 'memory')")
    connection.execute(entry_schema)
    connection.execute(f"INSERT INTO entries_v3 ({ENTRY_COLUMNS}) SELECT {ENTRY_COLUMNS} FROM entries")
    connection.execute("DROP TABLE entries")
    connection.execute("ALTER TABLE entries_v3 RENAME TO entries")
    connection.execute(SCHEMA_V1[1])
    create_memory_schema(connection)


def _read_user_version(database_path: Path) -> int:
    try:
        uri = database_path.as_uri() + "?mode=ro"
        with contextlib.closing(
            sqlite3.connect(uri, uri=True, timeout=5.0)
        ) as connection:
            row = connection.execute("PRAGMA user_version").fetchone()
    except (ValueError, sqlite3.Error):
        raise WorkspaceError("E_DB_UNREADABLE") from None
    if not row:
        raise WorkspaceError("E_DB_UNREADABLE")
    try:
        return int(row[0])
    except (TypeError, ValueError):
        raise WorkspaceError("E_DB_UNREADABLE") from None


def _ensure_no_business_tables(workspace: Workspace) -> None:
    connection = workspace.connect()
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    except sqlite3.Error:
        raise WorkspaceError("E_DB_UNREADABLE") from None
    finally:
        connection.close()
    if rows:
        # A v0 database with unknown tables must never be overwritten.
        raise WorkspaceError("E_DB_VERSION_UNSUPPORTED")


def _publish_migration_backup(workspace: Workspace, next_version: int) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = workspace.backups_dir / f"pre-v{next_version}-{stamp}.sqlite3"
    temp_path = workspace.backups_dir / f".pre-v{next_version}-{stamp}.tmp"
    try:
        source = workspace.connect()
        try:
            target = sqlite3.connect(temp_path, isolation_level=None)
            try:
                source.backup(target)
                check = target.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise WorkspaceError("E_DB_UNREADABLE")
            finally:
                target.close()
        finally:
            source.close()
        with open(temp_path, "r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(temp_path, final_path)
    except WorkspaceError:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise
    except (OSError, sqlite3.Error):
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise WorkspaceError("E_DB_UNREADABLE") from None


def _enable_wal(workspace: Workspace) -> None:
    connection = workspace.connect()
    try:
        row = connection.execute("PRAGMA journal_mode = WAL").fetchone()
    finally:
        connection.close()
    if not row or str(row[0]).lower() != "wal":
        raise WorkspaceError("E_DB_UNREADABLE")


def _verify_schema(workspace: Workspace, version: int) -> None:
    connection = workspace.connect()
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    except sqlite3.Error:
        raise WorkspaceError("E_DB_UNREADABLE") from None
    finally:
        connection.close()
    names = {row[0] for row in rows}
    required = {"entries", "entry_originals"}
    if version >= 3:
        required.update(("memory_state", "memory_revisions", "memory_source_history"))
    if version >= 4:
        required.update(("entities", "relations"))
    if version >= 5:
        required.add("entry_revisions")
    if version >= 6:
        required.add("entry_attachments")
    if version >= 7:
        required.update(("categories", "entry_categories", "entry_organization"))
    if version >= 8:
        required.update(("cloud_audit", "cloud_audit_sources"))
    if version >= 9:
        required.update(("entry_private_mode", "revision_private_mode"))
    if version >= 10:
        required.update(("automatic_consent", "automatic_results"))
    if version >= 11:
        required.add("markdown_pending")
    if version >= 13:
        required.update(("memory_types", "memory_reviews"))
    if version >= 14:
        required.add("relation_dismissals")
    if version >= 15:
        required.add("report_decisions")
    if version >= 16:
        required.add("chat_turns")
    if not required <= names:
        raise WorkspaceError("E_DB_UNREADABLE")


def _clear_staging(workspace: Workspace) -> None:
    """Remove uncommitted staging files only; originals are never touched."""

    try:
        staged_items = list(workspace.staging_dir.iterdir())
    except OSError:
        return
    for item in staged_items:
        try:
            if re.fullmatch(r"[0-9a-f]{32}\.part", item.name) and item.is_file():
                item.unlink()
        except OSError:
            continue


class EntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["note", "journal"]
    title: str = Field(min_length=1)
    body: str = Field(default="", max_length=BODY_MAX_LENGTH)
    event_date: str | None = None
    category: str | None = None
    tags: list[str] = Field(default_factory=list)
    private: bool = False
    privacy_level: PrivacyLevel | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be empty")
        if len(cleaned) > TITLE_MAX_LENGTH:
            raise ValueError("title is too long")
        return cleaned

    @field_validator("event_date")
    @classmethod
    def _clean_event_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if EVENT_DATE_PATTERN.fullmatch(cleaned) is None:
            raise ValueError("event_date must be YYYY-MM-DD")
        try:
            date.fromisoformat(cleaned)
        except ValueError:
            raise ValueError("event_date must be a valid date") from None
        return cleaned

    @field_validator("category")
    @classmethod
    def _clean_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > CATEGORY_MAX_LENGTH:
            raise ValueError("category is too long")
        return cleaned

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_TAGS:
            raise ValueError("too many tags")
        cleaned_tags: list[str] = []
        seen: set[str] = set()
        for tag in value:
            cleaned = str(tag).strip()
            if not cleaned:
                continue
            if len(cleaned) > TAG_MAX_LENGTH:
                raise ValueError("tag is too long")
            if cleaned in seen:
                continue
            seen.add(cleaned)
            cleaned_tags.append(cleaned)
        return cleaned_tags

    @model_validator(mode="after")
    def _journal_requires_date(self) -> "EntryCreate":
        if self.kind == "journal" and self.event_date is None:
            raise ValueError("journal entries require event_date")
        return self

    @model_validator(mode="after")
    def _apply_privacy_level(self) -> "EntryCreate":
        if self.privacy_level is not None:
            if self.kind == "memory":
                raise ValueError("memory privacy follows its sources")
            self.private = self.privacy_level != "normal"
        return self


class EntryUpdate(EntryCreate):
    expected_version: int = Field(ge=1)


class VersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class EntryRevisionRestore(VersionRequest):
    version: int = Field(ge=1)


def _dump_tags(tags: list[str]) -> str:
    return json.dumps(tags, ensure_ascii=False, separators=(",", ":"))


def row_to_entry(row: sqlite3.Row) -> dict[str, Any]:
    entry = {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "event_date": row["event_date"],
        "category": row["category"],
        "tags": json.loads(row["tags"]),
        "private": bool(row["is_private"]),
        "version": row["version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }
    if row["kind"] == "memory" and "memory_type" in row.keys():
        entry["memory_type"] = row["memory_type"]
    if "body" in row.keys():
        entry["body"] = row["body"]
    return entry


def _payload_values(payload: EntryCreate) -> tuple[Any, ...]:
    return (
        payload.kind,
        payload.title,
        payload.body,
        payload.event_date,
        payload.category,
        _dump_tags(payload.tags),
        1 if payload.private else 0,
    )


VISIBLE_ENTRY = (
    "NOT EXISTS (SELECT 1 FROM memory_state m "
    "WHERE m.entry_id = entries.id AND m.forgotten_at IS NOT NULL)"
)


def _load_state(
    connection: sqlite3.Connection, entry_id: str
) -> tuple[int, str | None, str]:
    row = connection.execute(
        f"SELECT version, deleted_at, kind FROM entries WHERE id = ? AND {VISIBLE_ENTRY}",
        (entry_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")
    return int(row["version"]), row["deleted_at"], row["kind"]


def _regular_entry(connection: sqlite3.Connection, entry_id: str) -> sqlite3.Row:
    row = connection.execute(
        f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ? AND {VISIBLE_ENTRY}", (entry_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")
    if row["kind"] == "memory":
        raise HTTPException(status_code=409, detail="MEMORY_EDITOR_REQUIRED")
    return row


def _save_current_revision(connection: sqlite3.Connection, entry_id: str) -> None:
    connection.execute(
        f"INSERT INTO entry_revisions (entry_id, version, {ENTRY_REVISION_COLUMNS}, updated_at) "
        f"SELECT id, version, {ENTRY_REVISION_COLUMNS}, updated_at FROM entries WHERE id = ?",
        (entry_id,),
    )
    connection.execute(
        "INSERT INTO revision_private_mode (entry_id, version) "
        "SELECT e.id, e.version FROM entries e JOIN entry_private_mode p ON p.entry_id = e.id WHERE e.id = ?",
        (entry_id,),
    )


def _find_revision(connection: sqlite3.Connection, entry_id: str, version: int) -> sqlite3.Row:
    revision = connection.execute(
        "SELECT r.*, EXISTS (SELECT 1 FROM revision_private_mode p WHERE p.entry_id = r.entry_id "
        "AND p.version = r.version) AS permits_consent "
        "FROM entry_revisions r WHERE r.entry_id = ? AND r.version = ?", (entry_id, version)
    ).fetchone()
    if revision is None:
        raise HTTPException(status_code=404, detail="ENTRY_REVISION_NOT_FOUND")
    return revision


def _revision_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "kind": row["kind"], "title": row["title"], "body": row["body"],
        "event_date": row["event_date"], "category": row["category"],
        "tags": json.loads(row["tags"]), "private": bool(row["is_private"]),
    }


def _historical_privacy(row: sqlite3.Row) -> PrivacyLevel:
    if not row["is_private"]:
        return "normal"
    return "private" if row["permits_consent"] else "local_only"


def _check_editable_version(current: sqlite3.Row, expected_version: int) -> None:
    if current["deleted_at"] is not None:
        raise HTTPException(status_code=409, detail="ENTRY_STATE_CONFLICT")
    if current["version"] != expected_version:
        raise HTTPException(status_code=409, detail="VERSION_CONFLICT")


def _replace_entry(
    connection: sqlite3.Connection, current: sqlite3.Row, payload: EntryCreate
) -> dict[str, Any]:
    from memories import promote_source_privacy

    entry_id = current["id"]
    now = utc_now()
    level = payload.privacy_level
    if level is None:
        if not payload.private:
            level = "normal"
        elif entry_privacy(connection, entry_id, bool(current["is_private"])) == "private":
            level = "private"
        else:
            level = "local_only"
    _save_current_revision(connection, entry_id)
    connection.execute(
        "UPDATE entries SET kind = ?, title = ?, body = ?, event_date = ?, "
        "category = ?, tags = ?, is_private = ?, version = version + 1, updated_at = ? "
        "WHERE id = ?",
        (*_payload_values(payload), now, entry_id),
    )
    set_entry_privacy(connection, entry_id, level)
    if payload.private:
        promote_source_privacy(connection, entry_id, now)
    sync_search_entry(connection, entry_id)
    return {**row_to_entry(_regular_entry(connection, entry_id)), "privacy_level": level}


def create_entry_router(workspace: Workspace) -> APIRouter:
    from memories import memory_details

    router = APIRouter()

    @router.get("/entries")
    def list_entries(deleted: bool = False, summary: bool = True) -> list[dict[str, Any]]:
        condition = "deleted_at IS NOT NULL" if deleted else "deleted_at IS NULL"
        columns = ENTRY_SUMMARY_COLUMNS if summary else ENTRY_COLUMNS
        statement = (
            f"SELECT {columns}, (SELECT memory_type FROM memory_types WHERE entry_id = entries.id) AS memory_type "
            f"FROM entries WHERE {condition} AND {VISIBLE_ENTRY} "
            "ORDER BY updated_at DESC, id ASC"
        )
        with read_connection(workspace) as connection:
            rows = connection.execute(statement).fetchall()
        return [row_to_entry(row) for row in rows]

    @router.get("/entries/{entry_id}")
    def get_entry(entry_id: str) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ? AND {VISIBLE_ENTRY}", (entry_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")
            entry = row_to_entry(row)
            if entry["kind"] == "memory":
                entry["memory"] = memory_details(connection, entry_id)
            entry["privacy_level"] = entry_privacy(connection, entry_id, entry["private"])
            return entry

    @router.post("/entries", status_code=201)
    def create_entry(payload: EntryCreate) -> dict[str, Any]:
        entry_id = str(uuid.uuid4())
        now = utc_now()
        level = payload.privacy_level or ("local_only" if payload.private else "normal")
        with write_transaction(workspace) as connection:
            connection.execute(
                "INSERT INTO entries "
                "(id, kind, title, body, event_date, category, tags, is_private, "
                "version, created_at, updated_at, deleted_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)",
                (entry_id, *_payload_values(payload), now, now),
            )
            sync_search_entry(connection, entry_id)
            set_entry_privacy(connection, entry_id, level)
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return {**row_to_entry(row), "privacy_level": level}

    @router.put("/entries/{entry_id}")
    def update_entry(entry_id: str, payload: EntryUpdate) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            current = _regular_entry(connection, entry_id)
            _check_editable_version(current, payload.expected_version)
            return _replace_entry(connection, current, payload)

    @router.get("/entries/{entry_id}/history")
    def entry_history(entry_id: str) -> list[dict[str, Any]]:
        with read_connection(workspace) as connection:
            current = _regular_entry(connection, entry_id)
            previous = connection.execute(
                "SELECT version, updated_at FROM entry_revisions "
                "WHERE entry_id = ? ORDER BY version DESC", (entry_id,)
            ).fetchall()
        return [{"version": row["version"], "saved_at": row["updated_at"]} for row in (current, *previous)]

    @router.get("/entries/{entry_id}/history/{version}")
    def entry_revision(entry_id: str, version: int) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            current = _regular_entry(connection, entry_id)
            row = current if version == current["version"] else _find_revision(connection, entry_id, version)
            snapshot = _revision_snapshot(row)
            level = entry_privacy(connection, entry_id, snapshot["private"]) if row is current else _historical_privacy(row)
            return {"version": version, "saved_at": row["updated_at"], "snapshot": {**snapshot, "privacy_level": level}}

    @router.post("/entries/{entry_id}/history/restore")
    def restore_entry_revision(entry_id: str, payload: EntryRevisionRestore) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            current = _regular_entry(connection, entry_id)
            _check_editable_version(current, payload.expected_version)
            revision = _find_revision(connection, entry_id, payload.version)
            snapshot = _revision_snapshot(revision)
            snapshot["privacy_level"] = strongest_privacy(
                entry_privacy(connection, entry_id, bool(current["is_private"])), _historical_privacy(revision),
            )
            return _replace_entry(connection, current, EntryCreate.model_validate(snapshot))

    @router.post("/entries/{entry_id}/trash")
    def trash_entry(entry_id: str, payload: VersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            version, deleted_at, kind = _load_state(connection, entry_id)
            if deleted_at is not None:
                raise HTTPException(
                    status_code=409, detail="ENTRY_STATE_CONFLICT"
                )
            if version != payload.expected_version:
                raise HTTPException(status_code=409, detail="VERSION_CONFLICT")
            if kind != "memory":
                _save_current_revision(connection, entry_id)
            now = utc_now()
            connection.execute(
                "UPDATE entries SET deleted_at = ?, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (now, now, entry_id),
            )
            sync_search_entry(connection, entry_id)
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    @router.post("/entries/{entry_id}/restore")
    def restore_entry(entry_id: str, payload: VersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            version, deleted_at, _ = _load_state(connection, entry_id)
            if deleted_at is None:
                raise HTTPException(
                    status_code=409, detail="ENTRY_STATE_CONFLICT"
                )
            if version != payload.expected_version:
                raise HTTPException(status_code=409, detail="VERSION_CONFLICT")
            now = utc_now()
            connection.execute(
                "UPDATE entries SET deleted_at = NULL, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (now, entry_id),
            )
            sync_search_entry(connection, entry_id)
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    return router
