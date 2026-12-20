"""User-created knowledge folders and journal-to-knowledge snapshots.

Knowledge folders intentionally live apart from external folder sources in
``knowledge.py``.  A knowledge entry has at most one folder, while tags remain
the many-topic mechanism.  A copied journal creates an independent note whose
source relation is versioned through the existing entry provenance tables.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from entries import (
    BODY_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    EntryCreate,
    Workspace,
    _regular_entry,
    _replace_entry,
    insert_entry,
    read_connection,
    trash_active_entry,
    utc_now,
    write_transaction,
)
from privacy import entry_privacy
from search import sync_search_entry

FOLDER_MAX_LENGTH = 100
MAX_FOLDER_DEPTH = 32

KNOWLEDGE_ORGANIZATION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS knowledge_folders (
        id TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL,
        parent_id TEXT REFERENCES knowledge_folders(id) ON DELETE RESTRICT,
        system_key TEXT UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (length(name) BETWEEN 1 AND 100),
        CHECK (system_key IS NULL OR system_key = 'inbox')
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS knowledge_folders_parent_name_index
    ON knowledge_folders (coalesce(parent_id, ''), name COLLATE NOCASE)
    """,
    "CREATE INDEX IF NOT EXISTS knowledge_folders_parent_index ON knowledge_folders (parent_id, name)",
    """
    CREATE TABLE IF NOT EXISTS knowledge_folder_entries (
        entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        folder_id TEXT NOT NULL REFERENCES knowledge_folders(id) ON DELETE RESTRICT,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS knowledge_folder_entries_folder_index ON knowledge_folder_entries (folder_id)",
    """
    CREATE TABLE IF NOT EXISTS knowledge_copy_sources (
        entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        source_entry_id TEXT NOT NULL REFERENCES entries(id),
        source_version INTEGER NOT NULL CHECK (source_version >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS knowledge_copy_sources_source_index ON knowledge_copy_sources (source_entry_id)",
)


def create_knowledge_organization_schema(connection: sqlite3.Connection) -> None:
    for statement in KNOWLEDGE_ORGANIZATION_SCHEMA:
        connection.execute(statement)


def _clean_name(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("folder name is required")
    if len(cleaned) > FOLDER_MAX_LENGTH:
        raise ValueError("folder name is too long")
    return cleaned


def _merge_category_tags(connection: sqlite3.Connection) -> None:
    """Convert legacy knowledge categories into tags without touching journals."""

    rows = connection.execute(
        "SELECT id, category, tags FROM entries WHERE kind = 'note'"
    ).fetchall()
    related: dict[str, list[str]] = {}
    for row in connection.execute(
        "SELECT c.entry_id, c.category FROM entry_categories c "
        "JOIN entries e ON e.id = c.entry_id WHERE e.kind = 'note' "
        "ORDER BY c.category"
    ):
        related.setdefault(str(row["entry_id"]), []).append(str(row["category"]))

    for row in rows:
        entry_id = str(row["id"])
        try:
            tags = json.loads(row["tags"]) if row["tags"] else []
        except (TypeError, ValueError):
            tags = []
        labels = [str(tag) for tag in tags if str(tag).strip()]
        if row["category"]:
            labels.append(str(row["category"]))
        labels.extend(related.get(entry_id, []))
        deduplicated = list(dict.fromkeys(label.strip()[:FOLDER_MAX_LENGTH] for label in labels if label.strip()))
        connection.execute(
            "UPDATE entries SET category = NULL, tags = ? WHERE id = ?",
            (json.dumps(deduplicated, ensure_ascii=False, separators=(",", ":")), entry_id),
        )
        connection.execute("DELETE FROM entry_categories WHERE entry_id = ?", (entry_id,))
        sync_search_entry(connection, entry_id)


def migrate_knowledge_organization(connection: sqlite3.Connection) -> None:
    """Create the v20 knowledge organization model and migrate v19 categories."""

    create_knowledge_organization_schema(connection)
    _merge_category_tags(connection)


def migrate_optional_folders(connection: sqlite3.Connection) -> None:
    """Remove the legacy inbox and reopen archived knowledge entries."""

    connection.execute(
        "UPDATE entry_organization SET archived = 0 WHERE archived = 1 "
        "AND entry_id IN (SELECT id FROM entries WHERE kind = 'note')"
    )
    inbox = connection.execute(
        "SELECT id FROM knowledge_folders WHERE system_key = 'inbox'"
    ).fetchone()
    if inbox is None:
        return

    inbox_id = inbox["id"]
    children = connection.execute(
        "SELECT id, name FROM knowledge_folders WHERE parent_id = ? ORDER BY name, id",
        (inbox_id,),
    ).fetchall()
    for child in children:
        name = child["name"]
        suffix_index = 2
        while connection.execute(
            "SELECT 1 FROM knowledge_folders WHERE (parent_id IS NULL OR parent_id = ?) "
            "AND id <> ? AND name = ? COLLATE NOCASE",
            (inbox_id, child["id"], name),
        ).fetchone():
            suffix = f" ({suffix_index})"
            name = child["name"][:FOLDER_MAX_LENGTH - len(suffix)] + suffix
            suffix_index += 1
        connection.execute(
            "UPDATE knowledge_folders SET parent_id = NULL, name = ? WHERE id = ?",
            (name, child["id"]),
        )
    connection.execute("DELETE FROM knowledge_folder_entries WHERE folder_id = ?", (inbox_id,))
    connection.execute("DELETE FROM knowledge_folders WHERE id = ?", (inbox_id,))


def _folder(connection: sqlite3.Connection, folder_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM knowledge_folders WHERE id = ?", (folder_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="KNOWLEDGE_FOLDER_NOT_FOUND")
    return row


def knowledge_folder_snapshot(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = connection.execute(
        "SELECT f.*, "
        "(SELECT COUNT(*) FROM knowledge_folder_entries a "
        "JOIN entries e ON e.id = a.entry_id "
        "WHERE a.folder_id = f.id AND e.deleted_at IS NULL) "
        "AS direct_count "
        "FROM knowledge_folders f ORDER BY f.name COLLATE NOCASE, f.id"
    ).fetchall()
    folders = [
        {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "parent_id": row["parent_id"],
            "system_key": row["system_key"],
            "direct_count": int(row["direct_count"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]
    children: dict[str | None, list[dict[str, Any]]] = {}
    for folder in folders:
        children.setdefault(folder["parent_id"], []).append(folder)

    def walk(parent_id: str | None, depth: int) -> int:
        total = 0
        for folder in children.get(parent_id, []):
            if depth > MAX_FOLDER_DEPTH:
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_DEPTH")
            folder["depth"] = depth
            descendant_total = walk(folder["id"], depth + 1)
            folder["total_count"] = folder["direct_count"] + descendant_total
            total += folder["total_count"]
        return total

    walk(None, 0)
    assignments = {
        str(row["entry_id"]): str(row["folder_id"])
        for row in connection.execute(
            "SELECT entry_id, folder_id FROM knowledge_folder_entries"
        )
    }
    return {
        "folders": folders,
        "assignments": assignments,
    }


def _descendant_ids(connection: sqlite3.Connection, folder_id: str) -> list[str]:
    rows = connection.execute(
        "WITH RECURSIVE descendants(id, depth) AS ("
        "SELECT id, 1 FROM knowledge_folders WHERE parent_id = ? "
        "UNION ALL SELECT f.id, d.depth + 1 FROM knowledge_folders f "
        "JOIN descendants d ON f.parent_id = d.id"
        ") SELECT id FROM descendants ORDER BY depth DESC",
        (folder_id,),
    ).fetchall()
    return [str(row["id"]) for row in rows]


class FolderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=FOLDER_MAX_LENGTH)
    parent_id: UUID | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return _clean_name(value)


class FolderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=FOLDER_MAX_LENGTH)
    parent_id: UUID | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        return _clean_name(value) if value is not None else None


class FolderAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[UUID] = Field(min_length=1, max_length=100)


class FolderTrash(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_count: int = Field(ge=0)
    subfolder_count: int = Field(ge=0)


class JournalCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    journal_id: UUID
    folder_id: UUID | None = None
    title: str = Field(default="", max_length=TITLE_MAX_LENGTH)
    include_summary: bool = False

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        return value.strip()


class JournalCopyRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    include_summary: bool = False


def _copy_title(source: sqlite3.Row, requested: str) -> str:
    if requested:
        return requested
    if str(source["title"]).strip():
        return str(source["title"]).strip()[:TITLE_MAX_LENGTH]
    day = str(source["event_date"] or source["created_at"] or "")[:10]
    return f"{day} 日记".strip()


def _latest_summary(
    connection: sqlite3.Connection, source_id: str, source_version: int
) -> str | None:
    row = connection.execute(
        "SELECT result FROM automatic_results WHERE entry_id = ? "
        "AND source_version = ? AND status = 'ready' AND result IS NOT NULL "
        "ORDER BY updated_at DESC, id LIMIT 1",
        (source_id, source_version),
    ).fetchone()
    if row is None or not row["result"]:
        return None
    try:
        result = json.loads(row["result"])
    except (TypeError, ValueError):
        return None
    summary = result.get("summary") if isinstance(result, dict) else None
    return summary.strip() if isinstance(summary, str) and summary.strip() else None


def _copy_body(
    source_body: str, summary: str | None, include_summary: bool
) -> str:
    if not include_summary or not summary:
        return source_body
    body = source_body.rstrip()
    separator = "\n\n---\n\n## AI 摘要\n\n" if body else "## AI 摘要\n\n"
    return (body + separator + summary)[:BODY_MAX_LENGTH]


def _copy_attachment_rows(
    connection: sqlite3.Connection, source_id: str, target_id: str
) -> None:
    now = utc_now()
    for row in connection.execute(
        "SELECT sha256, name, media_type, byte_size, relative_path "
        "FROM entry_attachments WHERE entry_id = ? ORDER BY created_at, id",
        (source_id,),
    ):
        connection.execute(
            "INSERT INTO entry_attachments "
            "(id, entry_id, sha256, name, media_type, byte_size, relative_path, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(entry_id, sha256) DO NOTHING",
            (
                str(uuid.uuid4()),
                target_id,
                str(row["sha256"]),
                str(row["name"]),
                str(row["media_type"]),
                int(row["byte_size"]),
                str(row["relative_path"]),
                now,
            ),
        )


def knowledge_copy_details(
    connection: sqlite3.Connection, entry_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT c.*, e.title AS source_title, e.event_date AS source_event_date, "
        "e.version AS current_version, e.deleted_at AS source_deleted_at "
        "FROM knowledge_copy_sources c JOIN entries e ON e.id = c.source_entry_id "
        "WHERE c.entry_id = ?",
        (entry_id,),
    ).fetchone()
    if row is None:
        return None
    if row["source_deleted_at"] is not None:
        status = "unavailable"
    elif int(row["current_version"]) != int(row["source_version"]):
        status = "changed"
    else:
        status = "current"
    return {
        "source_entry_id": str(row["source_entry_id"]),
        "source_title": str(row["source_title"]),
        "source_event_date": row["source_event_date"],
        "source_version": int(row["source_version"]),
        "current_version": int(row["current_version"]),
        "status": status,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def knowledge_copies_from(
    connection: sqlite3.Connection, source_id: str
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT c.entry_id, c.source_version, c.updated_at, "
        "e.title, e.version, e.deleted_at "
        "FROM knowledge_copy_sources c JOIN entries e ON e.id = c.entry_id "
        "WHERE c.source_entry_id = ? ORDER BY c.created_at, c.entry_id",
        (source_id,),
    ).fetchall()
    return [
        {
            "entry_id": str(row["entry_id"]),
            "title": str(row["title"]),
            "version": int(row["version"]),
            "source_version": int(row["source_version"]),
            "status": "unavailable" if row["deleted_at"] is not None else "current",
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


def create_knowledge_organization_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/knowledge")

    @router.get("/folders")
    def list_folders() -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            return knowledge_folder_snapshot(connection)

    @router.post("/folders", status_code=201)
    def create_folder(payload: FolderCreate) -> dict[str, Any]:
        now = utc_now()
        with write_transaction(workspace) as connection:
            parent_id = str(payload.parent_id) if payload.parent_id else None
            if parent_id is not None:
                _folder(connection, parent_id)
            folder_id = str(uuid.uuid4())
            try:
                connection.execute(
                    "INSERT INTO knowledge_folders "
                    "(id, name, parent_id, system_key, created_at, updated_at) "
                    "VALUES (?, ?, ?, NULL, ?, ?)",
                    (folder_id, payload.name, parent_id, now, now),
                )
            except sqlite3.IntegrityError:
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_EXISTS") from None
            return knowledge_folder_snapshot(connection)

    @router.patch("/folders/{folder_id}")
    def update_folder(folder_id: UUID, payload: FolderUpdate) -> dict[str, Any]:
        target_id = str(folder_id)
        with write_transaction(workspace) as connection:
            folder = _folder(connection, target_id)
            if folder["system_key"] is not None and (
                payload.name is not None or "parent_id" in payload.model_fields_set
            ):
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_SYSTEM")
            assignments: list[Any] = []
            clauses: list[str] = []
            if payload.name is not None:
                clauses.append("name = ?")
                assignments.append(payload.name)
            if "parent_id" in payload.model_fields_set:
                parent_id = str(payload.parent_id) if payload.parent_id else None
                if parent_id == target_id:
                    raise HTTPException(status_code=422, detail="KNOWLEDGE_FOLDER_CYCLE")
                if parent_id is not None:
                    _folder(connection, parent_id)
                    if parent_id in _descendant_ids(connection, target_id):
                        raise HTTPException(status_code=422, detail="KNOWLEDGE_FOLDER_CYCLE")
                clauses.append("parent_id = ?")
                assignments.append(parent_id)
            if not clauses:
                raise HTTPException(status_code=422, detail="VALIDATION_FAILED")
            clauses.append("updated_at = ?")
            assignments.append(utc_now())
            assignments.append(target_id)
            try:
                connection.execute(
                    f"UPDATE knowledge_folders SET {', '.join(clauses)} WHERE id = ?",
                    assignments,
                )
            except sqlite3.IntegrityError:
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_EXISTS") from None
            return knowledge_folder_snapshot(connection)

    @router.delete("/folders/{folder_id}")
    def delete_folder(folder_id: UUID) -> dict[str, Any]:
        target_id = str(folder_id)
        with write_transaction(workspace) as connection:
            folder = _folder(connection, target_id)
            if folder["system_key"] is not None:
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_SYSTEM")
            if connection.execute(
                "SELECT 1 FROM knowledge_folders WHERE parent_id = ? LIMIT 1",
                (target_id,),
            ).fetchone() or connection.execute(
                "SELECT 1 FROM knowledge_folder_entries WHERE folder_id = ? LIMIT 1",
                (target_id,),
            ).fetchone():
                raise HTTPException(status_code=409, detail="KNOWLEDGE_FOLDER_NOT_EMPTY")
            connection.execute("DELETE FROM knowledge_folders WHERE id = ?", (target_id,))
            return knowledge_folder_snapshot(connection)

    @router.post("/folders/{folder_id}/assign")
    def assign_entries(folder_id: UUID, payload: FolderAssignment) -> dict[str, Any]:
        return change_placement(payload, str(folder_id))

    @router.post("/folders/{folder_id}/dissolve")
    def dissolve_folder(folder_id: UUID) -> dict[str, Any]:
        target_id = str(folder_id)
        with write_transaction(workspace) as connection:
            folder = _folder(connection, target_id)
            try:
                connection.execute(
                    "UPDATE knowledge_folders SET parent_id = ?, updated_at = ? WHERE parent_id = ?",
                    (folder["parent_id"], utc_now(), target_id),
                )
            except sqlite3.IntegrityError as error:
                raise HTTPException(409, "KNOWLEDGE_FOLDER_EXISTS") from error
            connection.execute("DELETE FROM knowledge_folder_entries WHERE folder_id = ?", (target_id,))
            connection.execute("DELETE FROM knowledge_folders WHERE id = ?", (target_id,))
            return knowledge_folder_snapshot(connection)

    @router.post("/folders/{folder_id}/trash")
    def trash_folder(folder_id: UUID, payload: FolderTrash) -> dict[str, Any]:
        target_id = str(folder_id)
        with write_transaction(workspace) as connection:
            _folder(connection, target_id)
            descendants = _descendant_ids(connection, target_id)
            subtree = [*descendants, target_id]
            entries = connection.execute(
                "WITH RECURSIVE tree(id) AS (SELECT ? UNION ALL SELECT f.id "
                "FROM knowledge_folders f JOIN tree ON f.parent_id = tree.id) "
                "SELECT e.id, e.kind FROM tree JOIN knowledge_folder_entries a ON a.folder_id = tree.id "
                "JOIN entries e ON e.id = a.entry_id WHERE e.deleted_at IS NULL",
                (target_id,),
            ).fetchall()
            if len(descendants) != payload.subfolder_count or len(entries) != payload.entry_count:
                raise HTTPException(409, "KNOWLEDGE_FOLDER_CONTENT_CHANGED")
            now = utc_now()
            for entry in entries:
                trash_active_entry(connection, entry["id"], entry["kind"], now)
            connection.executemany(
                "DELETE FROM knowledge_folder_entries WHERE folder_id = ?", ((id_,) for id_ in subtree),
            )
            connection.executemany(
                "DELETE FROM knowledge_folders WHERE id = ?", ((id_,) for id_ in subtree),
            )
            return knowledge_folder_snapshot(connection)

    @router.post("/folders/unassign")
    def unassign_entries(payload: FolderAssignment) -> dict[str, Any]:
        return change_placement(payload, None)

    def change_placement(payload: FolderAssignment, target_id: str | None) -> dict[str, Any]:
        ids = list(dict.fromkeys(str(value) for value in payload.ids))
        with write_transaction(workspace) as connection:
            if target_id:
                _folder(connection, target_id)
            placeholders = ",".join("?" for _ in ids)
            rows = connection.execute(
                f"SELECT id, kind, deleted_at FROM entries WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            if len(rows) != len(ids) or any(
                row["kind"] != "note" or row["deleted_at"] is not None for row in rows
            ):
                raise HTTPException(status_code=422, detail="KNOWLEDGE_SCOPE_INVALID")
            if target_id is None:
                connection.execute(
                    f"DELETE FROM knowledge_folder_entries WHERE entry_id IN ({placeholders})", ids,
                )
            else:
                now = utc_now()
                connection.executemany(
                    "INSERT INTO knowledge_folder_entries (entry_id, folder_id, updated_at) "
                    "VALUES (?, ?, ?) ON CONFLICT(entry_id) DO UPDATE SET "
                    "folder_id = excluded.folder_id, updated_at = excluded.updated_at",
                    ((entry_id, target_id, now) for entry_id in ids),
                )
            return knowledge_folder_snapshot(connection)

    @router.post("/copies", status_code=201)
    def copy_journal(payload: JournalCopy) -> dict[str, Any]:
        source_id = str(payload.journal_id)
        with write_transaction(workspace) as connection:
            source = _regular_entry(connection, source_id)
            if source["kind"] != "journal" or source["deleted_at"] is not None:
                raise HTTPException(status_code=422, detail="JOURNAL_SCOPE_INVALID")
            folder_id = str(payload.folder_id) if payload.folder_id else None
            if folder_id:
                _folder(connection, folder_id)
            summary = (
                _latest_summary(connection, source_id, int(source["version"]))
                if payload.include_summary
                else None
            )
            privacy = entry_privacy(
                connection, source_id, bool(source["is_private"])
            )
            snapshot = {
                "entry_id": source_id,
                "version": int(source["version"]),
                "start": None,
                "end": None,
                "excerpt": str(source["body"])[:500] or None,
                "title": _copy_title(source, payload.title),
            }
            target = insert_entry(
                connection,
                EntryCreate(
                    kind="note",
                    title=_copy_title(source, payload.title),
                    body=_copy_body(
                        str(source["body"]), summary, payload.include_summary
                    ),
                    event_date=source["event_date"],
                    tags=[],
                    privacy_level=privacy,
                ),
                source_snapshots=(snapshot,),
            )
            target_id = str(target["id"])
            now = utc_now()
            connection.execute(
                "INSERT INTO knowledge_copy_sources "
                "(entry_id, source_entry_id, source_version, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (target_id, source_id, int(source["version"]), now, now),
            )
            if folder_id:
                connection.execute(
                    "INSERT INTO knowledge_folder_entries (entry_id, folder_id, updated_at) "
                    "VALUES (?, ?, ?)",
                    (target_id, folder_id, now),
                )
            _copy_attachment_rows(connection, source_id, target_id)
            from entries import _entry_source_references, _entry_with_privacy

            result = _entry_with_privacy(connection, _regular_entry(connection, target_id))
            result["source_references"] = _entry_source_references(connection, target_id)
            return result

    @router.post("/copies/{entry_id}/refresh")
    def refresh_copy(entry_id: str, payload: JournalCopyRefresh) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            target = _regular_entry(connection, entry_id)
            if target["kind"] != "note" or target["deleted_at"] is not None:
                raise HTTPException(status_code=422, detail="KNOWLEDGE_SCOPE_INVALID")
            copy = connection.execute(
                "SELECT source_entry_id FROM knowledge_copy_sources WHERE entry_id = ?",
                (entry_id,),
            ).fetchone()
            if copy is None:
                raise HTTPException(status_code=404, detail="KNOWLEDGE_COPY_NOT_FOUND")
            if int(target["version"]) != payload.expected_version:
                raise HTTPException(status_code=409, detail="VERSION_CONFLICT")
            source = _regular_entry(connection, str(copy["source_entry_id"]))
            if source["deleted_at"] is not None:
                raise HTTPException(status_code=409, detail="KNOWLEDGE_COPY_SOURCE_UNAVAILABLE")
            summary = (
                _latest_summary(connection, str(source["id"]), int(source["version"]))
                if payload.include_summary
                else None
            )
            replace = EntryCreate(
                kind="note",
                title=str(target["title"]),
                body=_copy_body(str(source["body"]), summary, payload.include_summary),
                event_date=source["event_date"],
                tags=json.loads(target["tags"]),
                privacy_level=entry_privacy(
                    connection, str(source["id"]), bool(source["is_private"])
                ),
            )
            updated = _replace_entry(connection, target, replace)
            now = utc_now()
            connection.execute(
                "UPDATE knowledge_copy_sources SET source_version = ?, updated_at = ? "
                "WHERE entry_id = ?",
                (int(source["version"]), now, entry_id),
            )
            connection.execute(
                "UPDATE chat_note_source_snapshots SET version = ?, excerpt = ?, title = ? "
                "WHERE note_id = ? AND source_id = ?",
                (
                    int(source["version"]),
                    str(source["body"])[:500] or None,
                    _copy_title(source, ""),
                    entry_id,
                    str(source["id"]),
                ),
            )
            _copy_attachment_rows(connection, str(source["id"]), entry_id)
            from entries import _entry_source_references, _entry_with_privacy

            result = _entry_with_privacy(connection, _regular_entry(connection, entry_id))
            result["source_references"] = _entry_source_references(connection, entry_id)
            return result

    return router
