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

DATA_VERSION = 1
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

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path, timeout=5.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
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
def write_transaction(workspace: Workspace) -> Iterator[sqlite3.Connection]:
    """Serialize writers in-process and commit or roll back one transaction."""

    with workspace.lock:
        connection = workspace.connect()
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
    except WorkspaceError:
        raise
    except (OSError, sqlite3.Error):
        raise WorkspaceError("E_DB_UNREADABLE") from None
    return workspace


def _initialize_database(workspace: Workspace) -> None:
    if not workspace.database_path.exists():
        _create_database(workspace)
        _enable_wal(workspace)
        return
    try:
        empty = workspace.database_path.stat().st_size == 0
    except OSError:
        raise WorkspaceError("E_DB_UNREADABLE") from None
    if empty:
        _create_database(workspace)
        _enable_wal(workspace)
        return
    version = _read_user_version(workspace.database_path)
    if version not in (0, DATA_VERSION):
        raise WorkspaceError("E_DB_VERSION_UNSUPPORTED")
    if version < DATA_VERSION:
        _upgrade_from_v0(workspace)
    _enable_wal(workspace)
    _verify_schema(workspace)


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


def _create_database(workspace: Workspace) -> None:
    connection = workspace.connect()
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA_V1:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {DATA_VERSION}")
            connection.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()


def _upgrade_from_v0(workspace: Workspace) -> None:
    _ensure_no_business_tables(workspace)
    _publish_v0_backup(workspace)
    connection = workspace.connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA_V1:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {DATA_VERSION}")
            connection.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()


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


def _publish_v0_backup(workspace: Workspace) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = workspace.backups_dir / f"pre-v1-{stamp}.sqlite3"
    temp_path = workspace.backups_dir / f".pre-v1-{stamp}.tmp"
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


def _verify_schema(workspace: Workspace) -> None:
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
    if not {"entries", "entry_originals"} <= names:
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


class EntryUpdate(EntryCreate):
    expected_version: int = Field(ge=1)


class VersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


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


def _load_state(
    connection: sqlite3.Connection, entry_id: str
) -> tuple[int, str | None]:
    row = connection.execute(
        "SELECT version, deleted_at FROM entries WHERE id = ?", (entry_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")
    return int(row["version"]), row["deleted_at"]


def create_entry_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()

    @router.get("/entries")
    def list_entries(deleted: bool = False, summary: bool = True) -> list[dict[str, Any]]:
        condition = "deleted_at IS NOT NULL" if deleted else "deleted_at IS NULL"
        columns = ENTRY_SUMMARY_COLUMNS if summary else ENTRY_COLUMNS
        statement = (
            f"SELECT {columns} FROM entries WHERE {condition} "
            "ORDER BY updated_at DESC, id ASC"
        )
        with read_connection(workspace) as connection:
            rows = connection.execute(statement).fetchall()
        return [row_to_entry(row) for row in rows]

    @router.get("/entries/{entry_id}")
    def get_entry(entry_id: str) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")
        return row_to_entry(row)

    @router.post("/entries", status_code=201)
    def create_entry(payload: EntryCreate) -> dict[str, Any]:
        entry_id = str(uuid.uuid4())
        now = utc_now()
        with write_transaction(workspace) as connection:
            connection.execute(
                "INSERT INTO entries "
                "(id, kind, title, body, event_date, category, tags, is_private, "
                "version, created_at, updated_at, deleted_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)",
                (entry_id, *_payload_values(payload), now, now),
            )
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    @router.put("/entries/{entry_id}")
    def update_entry(entry_id: str, payload: EntryUpdate) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            version, deleted_at = _load_state(connection, entry_id)
            if deleted_at is not None:
                raise HTTPException(
                    status_code=409, detail="ENTRY_STATE_CONFLICT"
                )
            if version != payload.expected_version:
                raise HTTPException(status_code=409, detail="VERSION_CONFLICT")
            now = utc_now()
            next_version = version + 1
            connection.execute(
                "UPDATE entries SET kind = ?, title = ?, body = ?, event_date = ?, "
                "category = ?, tags = ?, is_private = ?, version = ?, updated_at = ? "
                "WHERE id = ?",
                (*_payload_values(payload), next_version, now, entry_id),
            )
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    @router.post("/entries/{entry_id}/trash")
    def trash_entry(entry_id: str, payload: VersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            version, deleted_at = _load_state(connection, entry_id)
            if deleted_at is not None:
                raise HTTPException(
                    status_code=409, detail="ENTRY_STATE_CONFLICT"
                )
            if version != payload.expected_version:
                raise HTTPException(status_code=409, detail="VERSION_CONFLICT")
            now = utc_now()
            connection.execute(
                "UPDATE entries SET deleted_at = ?, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (now, now, entry_id),
            )
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    @router.post("/entries/{entry_id}/restore")
    def restore_entry(entry_id: str, payload: VersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            version, deleted_at = _load_state(connection, entry_id)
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
            row = connection.execute(
                f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return row_to_entry(row)

    return router
