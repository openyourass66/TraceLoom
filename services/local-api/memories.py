"""Long-term memory persistence, source tracking, and fixed endpoints for 知迹.

Memories are entries with ``kind = 'memory'``.  The authoritative content lives
in ``entries``; ``memory_state`` holds the memory-only metadata and the current
source snapshots, while ``memory_revisions`` keeps immutable content versions.
``memory_source_history`` is append-only and provides the reverse index used to
propagate source privacy to every memory that ever cited the source.

Source offsets are Python Unicode code points, so a range is exactly
``body[start:end]``. A source with both offsets null references the whole entry
by ID and version. Source status is never
persisted; it is derived from the current state of the original entry.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    model_validator,
)

from entries import (
    ENTRY_COLUMNS,
    EntryCreate,
    VersionRequest,
    _payload_values,
    read_connection,
    row_to_entry,
    utc_now,
    write_transaction,
)
from search import sync_search_entry

if TYPE_CHECKING:
    from entries import Workspace

MEMORY_KIND = "memory"
MEMORY_NATURES = ("fact", "opinion", "inference")
MEMORY_SOURCE_MAX_COUNT = 50
MEMORY_SOURCE_EXCERPT_MAX_LENGTH = 20_000
ORIGINAL_KINDS = ("note", "journal")

# Each statement is executed separately so the caller keeps control of the
# surrounding migration transaction.  No executescript is used.
MEMORY_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS memory_state (
        entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        nature TEXT NOT NULL CHECK (nature IN ('fact', 'opinion', 'inference')),
        locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
        forgotten_at TEXT,
        sources TEXT NOT NULL DEFAULT '[]'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_revisions (
        memory_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        version INTEGER NOT NULL CHECK (version >= 1),
        saved_at TEXT NOT NULL,
        snapshot TEXT NOT NULL,
        PRIMARY KEY (memory_id, version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_source_history (
        memory_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        source_id TEXT NOT NULL,
        PRIMARY KEY (memory_id, source_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS memory_source_history_source_index "
    "ON memory_source_history (source_id, memory_id)",
)

SOURCE_KEYS = ("entry_id", "version", "start", "end", "excerpt", "title")


def create_memory_schema(connection: sqlite3.Connection) -> None:
    """Create the memory tables and reverse source index without backfilling."""

    for statement in MEMORY_SCHEMA_STATEMENTS:
        connection.execute(statement)


class MemorySourceRequest(BaseModel):
    """One explicit source selection sent by a memory write request."""

    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr = Field(min_length=1)
    version: StrictInt = Field(ge=1)
    start: StrictInt | None = Field(default=None, ge=0)
    end: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _offsets_are_paired(self) -> "MemorySourceRequest":
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end must both be null or both be set")
        return self


class MemoryWrite(EntryCreate):
    """Create payload for a memory entry, including its sources."""

    kind: Literal["memory"]
    nature: Literal["fact", "opinion", "inference"]
    sources: list[MemorySourceRequest] = Field(
        min_length=1, max_length=MEMORY_SOURCE_MAX_COUNT
    )


class MemoryUpdate(MemoryWrite):
    expected_version: int = Field(ge=1)


class MemoryRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class MemoryRestoreRequest(VersionRequest):
    version: int = Field(ge=1)


class MemoryLockRequest(VersionRequest):
    locked: bool


def _not_found() -> None:
    raise HTTPException(status_code=404, detail="ENTRY_NOT_FOUND")


def _revision_not_found() -> None:
    raise HTTPException(status_code=404, detail="REVISION_NOT_FOUND")


def _state_conflict() -> None:
    raise HTTPException(status_code=409, detail="ENTRY_STATE_CONFLICT")


def _version_conflict() -> None:
    raise HTTPException(status_code=409, detail="VERSION_CONFLICT")


def _source_unavailable() -> None:
    raise HTTPException(status_code=422, detail="SOURCE_UNAVAILABLE")


def _source_changed() -> None:
    raise HTTPException(status_code=409, detail="SOURCE_CHANGED")


def _source_range_invalid() -> None:
    raise HTTPException(status_code=422, detail="SOURCE_RANGE_INVALID")


def _source_duplicate() -> None:
    raise HTTPException(status_code=422, detail="SOURCE_DUPLICATE")


def _dump_sources(sources: list[dict[str, Any]]) -> str:
    return json.dumps(sources, ensure_ascii=False, separators=(",", ":"))


def _dump_snapshot(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))


def _load_sources(raw: Any) -> list[dict[str, Any]]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _copy_source(source: dict[str, Any]) -> dict[str, Any]:
    return {key: source.get(key) for key in SOURCE_KEYS}


def _source_key(source: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    return (
        source.get("entry_id"),
        source.get("version"),
        source.get("start"),
        source.get("end"),
    )


def _source_snapshot(
    entry_id: str,
    version: int,
    start: int | None,
    end: int | None,
    excerpt: str | None,
    title: str,
) -> dict[str, Any]:
    return {
        "entry_id": entry_id,
        "version": version,
        "start": start,
        "end": end,
        "excerpt": excerpt,
        "title": title,
    }


def _load_state(
    connection: sqlite3.Connection,
    memory_id: str,
    *,
    allow_deleted: bool,
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT e.id, e.version, e.deleted_at, e.is_private, "
        "m.nature, m.locked, m.forgotten_at, m.sources "
        "FROM entries e LEFT JOIN memory_state m ON m.entry_id = e.id "
        "WHERE e.id = ?",
        (memory_id,),
    ).fetchone()
    if row is None or row["nature"] is None or row["forgotten_at"] is not None:
        _not_found()
    if not allow_deleted and row["deleted_at"] is not None:
        _state_conflict()
    return row


def _source_privacy(
    connection: sqlite3.Connection, entry_id: str
) -> bool:
    row = connection.execute(
        "SELECT is_private FROM entries WHERE id = ?", (entry_id,)
    ).fetchone()
    return bool(row is not None and row["is_private"])


def _resolve_source(
    connection: sqlite3.Connection,
    request: MemorySourceRequest,
    existing: dict[tuple[Any, Any, Any, Any], dict[str, Any]],
) -> tuple[dict[str, Any], bool]:
    """Return the source snapshot and whether its current entry is private.

    An identical source key already held by this memory is retained verbatim,
    even when the original entry has since changed or moved to the trash.  A
    new or changed selection is validated against the active original entry.
    """

    previous = existing.get(_source_key(request.model_dump()))
    if previous is not None:
        return _copy_source(previous), _source_privacy(connection, request.entry_id)

    row = connection.execute(
        "SELECT id, kind, title, body, version, is_private, deleted_at "
        "FROM entries WHERE id = ?",
        (request.entry_id,),
    ).fetchone()
    if (
        row is None
        or row["deleted_at"] is not None
        or row["kind"] not in ORIGINAL_KINDS
    ):
        _source_unavailable()
    if int(row["version"]) != request.version:
        _source_changed()

    if request.start is None:
        excerpt = None
    else:
        body = row["body"]
        start, end = request.start, request.end
        if (
            end is None
            or start >= end
            or end > len(body)
            or end - start > MEMORY_SOURCE_EXCERPT_MAX_LENGTH
        ):
            _source_range_invalid()
        excerpt = body[start:end]

    return (
        _source_snapshot(
            request.entry_id,
            request.version,
            request.start,
            request.end,
            excerpt,
            str(row["title"]),
        ),
        bool(row["is_private"]),
    )


def _resolve_sources(
    connection: sqlite3.Connection,
    requests: list[MemorySourceRequest],
    existing_sources: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    existing: dict[tuple[Any, Any, Any, Any], dict[str, Any]] = {}
    for source in existing_sources:
        existing[_source_key(source)] = source

    resolved: list[dict[str, Any]] = []
    seen_entry_ids: set[str] = set()
    any_private = False
    for request in requests:
        if request.entry_id in seen_entry_ids:
            _source_duplicate()
        seen_entry_ids.add(request.entry_id)
        snapshot, source_private = _resolve_source(connection, request, existing)
        resolved.append(snapshot)
        any_private = any_private or source_private
    return resolved, any_private


def _snapshot_from_payload(
    payload: MemoryWrite,
    sources: list[dict[str, Any]],
    private: bool,
) -> dict[str, Any]:
    return {
        "title": payload.title,
        "body": payload.body,
        "event_date": payload.event_date,
        "category": payload.category,
        "tags": list(payload.tags),
        "private": private,
        "nature": payload.nature,
        "sources": [_copy_source(source) for source in sources],
    }


def _snapshot_values(snapshot: dict[str, Any], private: bool) -> tuple[Any, ...]:
    tags = snapshot.get("tags")
    if not isinstance(tags, list):
        tags = []
    return (
        MEMORY_KIND,
        str(snapshot.get("title", "")),
        str(snapshot.get("body", "")),
        snapshot.get("event_date"),
        snapshot.get("category"),
        json.dumps(tags, ensure_ascii=False, separators=(",", ":")),
        1 if private else 0,
    )


def _saved_snapshot(
    values: tuple[Any, ...], nature: str, sources: list[dict[str, Any]]
) -> dict[str, Any]:
    _kind, title, body, event_date, category, tags, is_private = values
    return {
        "title": title,
        "body": body,
        "event_date": event_date,
        "category": category,
        "tags": json.loads(tags),
        "private": bool(is_private),
        "nature": nature,
        "sources": [_copy_source(source) for source in sources],
    }


def _save_revision(
    connection: sqlite3.Connection,
    memory_id: str,
    version: int,
    now: str,
    snapshot: dict[str, Any],
) -> None:
    connection.execute(
        "INSERT INTO memory_revisions (memory_id, version, saved_at, snapshot) "
        "VALUES (?, ?, ?, ?)",
        (memory_id, version, now, _dump_snapshot(snapshot)),
    )


def _register_sources(
    connection: sqlite3.Connection,
    memory_id: str,
    sources: list[dict[str, Any]],
) -> None:
    for source in sources:
        source_id = source.get("entry_id")
        if not isinstance(source_id, str) or not source_id:
            continue
        connection.execute(
            "INSERT OR IGNORE INTO memory_source_history (memory_id, source_id) "
            "VALUES (?, ?)",
            (memory_id, source_id),
        )


def _decorate_sources(
    connection: sqlite3.Connection, sources: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    decorated: list[dict[str, Any]] = []
    for source in sources:
        item = _copy_source(source)
        row = connection.execute(
            "SELECT kind, version, deleted_at FROM entries WHERE id = ?",
            (source.get("entry_id"),),
        ).fetchone()
        if (
            row is None
            or row["deleted_at"] is not None
            or row["kind"] not in ORIGINAL_KINDS
        ):
            item["current_version"] = None
            item["status"] = "unavailable"
        else:
            current_version = int(row["version"])
            item["current_version"] = current_version
            try:
                saved_version = int(source.get("version"))
            except (TypeError, ValueError):
                saved_version = -1
            item["status"] = (
                "current" if current_version == saved_version else "changed"
            )
        decorated.append(item)
    return decorated


def _memory_payload(
    connection: sqlite3.Connection, state: sqlite3.Row
) -> dict[str, Any]:
    return {
        "nature": state["nature"],
        "locked": bool(state["locked"]),
        "sources": _decorate_sources(connection, _load_sources(state["sources"])),
    }


def _entry_with_memory(
    connection: sqlite3.Connection, memory_id: str
) -> dict[str, Any]:
    row = connection.execute(
        f"SELECT {ENTRY_COLUMNS} FROM entries WHERE id = ?", (memory_id,)
    ).fetchone()
    if row is None:
        _not_found()
    state = connection.execute(
        "SELECT nature, locked, sources FROM memory_state WHERE entry_id = ?",
        (memory_id,),
    ).fetchone()
    if state is None:
        _not_found()
    entry = row_to_entry(row)
    entry["memory"] = _memory_payload(connection, state)
    return entry


def memory_details(
    connection: sqlite3.Connection, memory_id: str
) -> dict[str, Any]:
    """Return public memory metadata and dynamically decorated sources."""

    state = _load_state(connection, memory_id, allow_deleted=True)
    return _memory_payload(connection, state)


def export_memory_details(
    connection: sqlite3.Connection, memory_id: str
) -> dict[str, Any]:
    """Return memory metadata for export without any revision history."""

    state = _load_state(connection, memory_id, allow_deleted=True)
    return _memory_payload(connection, state)


def promote_source_privacy(
    connection: sqlite3.Connection, source_id: str, now: str
) -> int:
    """Upgrade every associated memory to private after a source becomes private.

    Privacy is one-way here: already-private memories are left untouched.  The
    entry version advances so an edit that started from an older version raises
    VERSION_CONFLICT, while content revisions and source snapshots are kept.
    """

    return connection.execute(
        "UPDATE entries SET is_private = 1, version = version + 1, updated_at = ? "
        "WHERE is_private = 0 AND id IN "
        "(SELECT memory_id FROM memory_source_history WHERE source_id = ?)",
        (now, source_id),
    ).rowcount


def create_memory_router(workspace: Workspace) -> APIRouter:
    """Create authenticated memory routes for one workspace."""

    router = APIRouter()

    @router.post("/memories", status_code=201)
    def create_memory(payload: MemoryWrite) -> dict[str, Any]:
        memory_id = str(uuid.uuid4())
        now = utc_now()
        try:
            with write_transaction(workspace) as connection:
                sources, inherited_private = _resolve_sources(
                    connection, payload.sources, []
                )
                private = bool(payload.private or inherited_private)
                values = _payload_values(
                    payload.model_copy(update={"private": private})
                )
                connection.execute(
                    "INSERT INTO entries "
                    "(id, kind, title, body, event_date, category, tags, "
                    "is_private, version, created_at, updated_at, deleted_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)",
                    (memory_id, *values, now, now),
                )
                connection.execute(
                    "INSERT INTO memory_state "
                    "(entry_id, nature, locked, forgotten_at, sources) "
                    "VALUES (?, ?, 0, NULL, ?)",
                    (memory_id, payload.nature, _dump_sources(sources)),
                )
                snapshot = _snapshot_from_payload(payload, sources, private)
                _save_revision(connection, memory_id, 1, now, snapshot)
                _register_sources(connection, memory_id, sources)
                sync_search_entry(connection, memory_id)
                return _entry_with_memory(connection, memory_id)
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None

    @router.put("/memories/{memory_id}")
    def update_memory(
        memory_id: str, payload: MemoryUpdate
    ) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                state = _load_state(connection, memory_id, allow_deleted=False)
                if int(state["version"]) != payload.expected_version:
                    _version_conflict()
                sources, inherited_private = _resolve_sources(
                    connection,
                    payload.sources,
                    _load_sources(state["sources"]),
                )
                private = bool(
                    payload.private or state["is_private"] or inherited_private
                )
                version = int(state["version"]) + 1
                now = utc_now()
                values = _payload_values(
                    payload.model_copy(update={"private": private})
                )
                connection.execute(
                    "UPDATE entries SET kind = ?, title = ?, body = ?, "
                    "event_date = ?, category = ?, tags = ?, is_private = ?, "
                    "version = ?, updated_at = ? WHERE id = ?",
                    (*values, version, now, memory_id),
                )
                connection.execute(
                    "UPDATE memory_state SET nature = ?, sources = ? "
                    "WHERE entry_id = ?",
                    (payload.nature, _dump_sources(sources), memory_id),
                )
                snapshot = _snapshot_from_payload(payload, sources, private)
                _save_revision(connection, memory_id, version, now, snapshot)
                _register_sources(connection, memory_id, sources)
                sync_search_entry(connection, memory_id)
                return _entry_with_memory(connection, memory_id)
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None

    @router.get("/memories/{memory_id}/history")
    def memory_history(memory_id: str) -> list[dict[str, Any]]:
        try:
            with read_connection(workspace) as connection:
                _load_state(connection, memory_id, allow_deleted=True)
                rows = connection.execute(
                    "SELECT version, saved_at FROM memory_revisions "
                    "WHERE memory_id = ? ORDER BY version DESC",
                    (memory_id,),
                ).fetchall()
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_READ_FAILED"
            ) from None
        return [
            {"version": int(row["version"]), "saved_at": row["saved_at"]}
            for row in rows
        ]

    @router.post("/memories/{memory_id}/revision")
    def read_revision(
        memory_id: str, payload: MemoryRevisionRequest
    ) -> dict[str, Any]:
        try:
            with read_connection(workspace) as connection:
                state = _load_state(connection, memory_id, allow_deleted=True)
                row = connection.execute(
                    "SELECT version, saved_at, snapshot FROM memory_revisions "
                    "WHERE memory_id = ? AND version = ?",
                    (memory_id, payload.version),
                ).fetchone()
                if row is None:
                    _revision_not_found()
                snapshot = json.loads(row["snapshot"])
                if not isinstance(snapshot, dict):
                    raise ValueError("snapshot must be an object")
                # Privacy is sticky: the current final value always wins over
                # the historical snapshot value.
                snapshot["private"] = bool(state["is_private"])
                snapshot["sources"] = _decorate_sources(
                    connection, _load_sources(snapshot.get("sources"))
                )
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=500, detail="MEMORY_READ_FAILED"
            ) from None
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_READ_FAILED"
            ) from None
        return {
            "version": int(row["version"]),
            "saved_at": row["saved_at"],
            "snapshot": snapshot,
        }

    @router.post("/memories/{memory_id}/restore-revision")
    def restore_revision(
        memory_id: str, payload: MemoryRestoreRequest
    ) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                state = _load_state(connection, memory_id, allow_deleted=False)
                if int(state["version"]) != payload.expected_version:
                    _version_conflict()
                row = connection.execute(
                    "SELECT version, saved_at, snapshot FROM memory_revisions "
                    "WHERE memory_id = ? AND version = ?",
                    (memory_id, payload.version),
                ).fetchone()
                if row is None:
                    _revision_not_found()
                snapshot = json.loads(row["snapshot"])
                if not isinstance(snapshot, dict):
                    raise ValueError("snapshot must be an object")
                sources = [
                    _copy_source(source)
                    for source in _load_sources(snapshot.get("sources"))
                ]
                source_private = any(
                    _source_privacy(connection, str(source.get("entry_id")))
                    for source in sources
                    if source.get("entry_id")
                )
                private = bool(
                    state["is_private"]
                    or snapshot.get("private")
                    or source_private
                )
                nature = snapshot.get("nature")
                if nature not in MEMORY_NATURES:
                    nature = state["nature"]
                values = _snapshot_values(snapshot, private)
                version = int(state["version"]) + 1
                now = utc_now()
                connection.execute(
                    "UPDATE entries SET kind = ?, title = ?, body = ?, "
                    "event_date = ?, category = ?, tags = ?, is_private = ?, "
                    "version = ?, updated_at = ? WHERE id = ?",
                    (*values, version, now, memory_id),
                )
                connection.execute(
                    "UPDATE memory_state SET nature = ?, sources = ? "
                    "WHERE entry_id = ?",
                    (nature, _dump_sources(sources), memory_id),
                )
                restored = _saved_snapshot(values, nature, sources)
                _save_revision(connection, memory_id, version, now, restored)
                _register_sources(connection, memory_id, sources)
                sync_search_entry(connection, memory_id)
                return _entry_with_memory(connection, memory_id)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None

    @router.post("/memories/{memory_id}/lock")
    def set_memory_lock(
        memory_id: str, payload: MemoryLockRequest
    ) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                state = _load_state(connection, memory_id, allow_deleted=False)
                if int(state["version"]) != payload.expected_version:
                    _version_conflict()
                now = utc_now()
                connection.execute(
                    "UPDATE entries SET version = version + 1, updated_at = ? "
                    "WHERE id = ?",
                    (now, memory_id),
                )
                connection.execute(
                    "UPDATE memory_state SET locked = ? WHERE entry_id = ?",
                    (1 if payload.locked else 0, memory_id),
                )
                # Locking is metadata only: no content revision is created.
                return _entry_with_memory(connection, memory_id)
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None

    @router.post("/memories/{memory_id}/forget")
    def forget_memory(
        memory_id: str, payload: VersionRequest
    ) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                state = _load_state(connection, memory_id, allow_deleted=True)
                if int(state["version"]) != payload.expected_version:
                    _version_conflict()
                now = utc_now()
                # Keep an existing trash timestamp; an active memory is trashed
                # by the same forget operation.
                connection.execute(
                    "UPDATE entries SET deleted_at = COALESCE(deleted_at, ?), "
                    "updated_at = ?, version = version + 1 WHERE id = ?",
                    (now, now, memory_id),
                )
                connection.execute(
                    "UPDATE memory_state SET forgotten_at = ? WHERE entry_id = ?",
                    (now, memory_id),
                )
                # The forgotten marker is authoritative; source snapshots and
                # append-only source history remain untouched.
                sync_search_entry(connection, memory_id)
                return {"forgotten": True}
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="MEMORY_WRITE_FAILED"
            ) from None

    return router
