"""Entity and relationship persistence and fixed endpoints for 知迹.

Entities are the long-lived nouns of the workspace (people, projects, topics).
Relations connect either an entity or an entry to another entity or entry.  The
two endpoint kinds are polymorphic, so endpoint validity is checked in the
surrounding transaction instead of through a foreign key.

Relations are removed softly; the partial unique index only covers active
edges so the same pair may be linked again after an explicit removal.  For
``related`` edges the two endpoints are ordered by ``(kind, id)`` so the
reverse duplicate is stored identically and rejected by that index.

Relations retain the strictest level of either endpoint and their source.
Changes propagate in the same transaction, including to hidden edges.  Title,
version, range, and excerpt snapshots of a source are retained so an unchanged
source selection can still be edited after the original changed or was trashed.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from entries import VISIBLE_ENTRY, read_connection, utc_now, write_transaction
from relation_suggestions import Decision, SuggestRequest, suggest
from privacy import PrivacyLevel, entry_privacy, promote_relation_privacy, strongest_privacy
from memories import (
    MemorySourceRequest,
    _decorate_sources,
    _dump_sources,
    _load_sources,
    _resolve_source,
    _source_key,
    _source_privacy,
)

if TYPE_CHECKING:
    from entries import Workspace

ENTITY_KINDS = ("person", "project", "topic")
RELATION_ENDPOINT_KINDS = ("entry", "entity")
RELATION_TYPES = ("involves", "belongs_to", "related")
ENTRY_KINDS = ("note", "journal", "memory")
PROJECT_TOPIC_KINDS = ("project", "topic")

ENTITY_NAME_MAX_LENGTH = 150
ENTITY_DESCRIPTION_MAX_LENGTH = 2_000
ENTITY_QUERY_MAX_LENGTH = 150
RELATION_DESCRIPTION_MAX_LENGTH = 2_000

UUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)

# Each statement is executed separately so the caller owns the migration
# transaction.  No executescript is used.
RELATIONSHIP_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS entities (
        id TEXT PRIMARY KEY NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('person', 'project', 'topic')),
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
        archived_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS entities_list_index "
    "ON entities (archived_at, name, id)",
    """
    CREATE TABLE IF NOT EXISTS relations (
        id TEXT PRIMARY KEY NOT NULL,
        from_kind TEXT NOT NULL CHECK (from_kind IN ('entry', 'entity')),
        from_id TEXT NOT NULL,
        to_kind TEXT NOT NULL CHECK (to_kind IN ('entry', 'entity')),
        to_id TEXT NOT NULL,
        type TEXT NOT NULL CHECK (type IN ('involves', 'belongs_to', 'related')),
        description TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '[]',
        source_entry_id TEXT,
        is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        removed_at TEXT,
        CHECK (from_kind <> to_kind OR from_id <> to_id)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS relations_active_unique_index "
    "ON relations (from_kind, from_id, to_kind, to_id, type) "
    "WHERE removed_at IS NULL",
    "CREATE INDEX IF NOT EXISTS relations_from_index "
    "ON relations (from_kind, from_id, removed_at)",
    "CREATE INDEX IF NOT EXISTS relations_to_index "
    "ON relations (to_kind, to_id, removed_at)",
    "CREATE INDEX IF NOT EXISTS relations_source_index "
    "ON relations (source_entry_id)",
    """
    CREATE TRIGGER IF NOT EXISTS entities_promote_relation_privacy
    AFTER UPDATE OF is_private ON entities
    WHEN NEW.is_private = 1 AND OLD.is_private = 0
    BEGIN
        UPDATE relations SET is_private = 1
        WHERE (from_kind = 'entity' AND from_id = NEW.id)
           OR (to_kind = 'entity' AND to_id = NEW.id);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS entries_promote_relation_privacy
    AFTER UPDATE OF is_private ON entries
    WHEN NEW.is_private = 1 AND OLD.is_private = 0
    BEGIN
        UPDATE relations SET is_private = 1
        WHERE (from_kind = 'entry' AND from_id = NEW.id)
           OR (to_kind = 'entry' AND to_id = NEW.id)
           OR source_entry_id = NEW.id;
    END
    """,
)


def create_relationship_schema(connection: sqlite3.Connection) -> None:
    """Create entity, relation, index, and privacy-trigger objects."""

    for statement in RELATIONSHIP_SCHEMA_STATEMENTS:
        connection.execute(statement)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def migrate_relationship_privacy(connection: sqlite3.Connection) -> None:
    # v4 triggers only observe boolean changes, missing private -> local_only.
    connection.execute("DROP TRIGGER IF EXISTS entities_promote_relation_privacy")
    connection.execute("DROP TRIGGER IF EXISTS entries_promote_relation_privacy")
    for table in ("entities", "relations"):
        connection.execute(
            f"ALTER TABLE {table} ADD COLUMN privacy_level TEXT NOT NULL DEFAULT 'normal' "
            "CHECK (privacy_level IN ('normal', 'private', 'local_only'))"
        )
        connection.execute(f"UPDATE {table} SET privacy_level = 'local_only' WHERE is_private = 1")


def _clean_uuid(value: str) -> str:
    if not isinstance(value, str) or UUID_PATTERN.fullmatch(value) is None:
        raise ValueError("must be a canonical UUID")
    return value


def _clean_name(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("name must not be empty")
    if len(cleaned) > ENTITY_NAME_MAX_LENGTH:
        raise ValueError("name is too long")
    return cleaned


def _clean_entity_description(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) > ENTITY_DESCRIPTION_MAX_LENGTH:
        raise ValueError("description is too long")
    return cleaned


def _clean_relation_description(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) > RELATION_DESCRIPTION_MAX_LENGTH:
        raise ValueError("description is too long")
    return cleaned


class _EntityFields(_StrictModel):
    name: str = Field(min_length=1)
    description: str = ""
    private: bool = False
    privacy_level: PrivacyLevel | None = None

    def level(self, current: PrivacyLevel = "normal") -> PrivacyLevel:
        if self.privacy_level is not None:
            return self.privacy_level
        if "private" not in self.model_fields_set:
            return current
        if not self.private:
            return "normal"
        return "private" if current == "private" else "local_only"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value)

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        return _clean_entity_description(value)


class EntityCreateRequest(_EntityFields):
    kind: Literal["person", "project", "topic"]


class EntityUpdateRequest(_EntityFields):
    id: str
    expected_version: int = Field(ge=1)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_uuid(value)


class EntityListRequest(_StrictModel):
    query: str | None = None
    archived: bool = False

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > ENTITY_QUERY_MAX_LENGTH:
            raise ValueError("query is too long")
        return cleaned


class EntityVersionRequest(_StrictModel):
    id: str
    expected_version: int = Field(ge=1)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_uuid(value)


class EndpointRequest(_StrictModel):
    kind: Literal["entry", "entity"]
    id: str

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_uuid(value)


class RelationListRequest(_StrictModel):
    endpoint: EndpointRequest


class RelationDraftRequest(_StrictModel):
    type: Literal["involves", "belongs_to", "related"]
    description: str = ""
    source: MemorySourceRequest | None = None

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        return _clean_relation_description(value)


class RelationCreateRequest(RelationDraftRequest):
    from_endpoint: EndpointRequest = Field(alias="from")
    to_endpoint: EndpointRequest = Field(alias="to")


class RelationUpdateRequest(RelationDraftRequest):
    id: str
    expected_version: int = Field(ge=1)
    reverse: bool = False

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_uuid(value)


def _endpoint_unavailable() -> None:
    raise HTTPException(status_code=422, detail="RELATION_ENDPOINT_UNAVAILABLE")


def _relation_type_invalid() -> None:
    raise HTTPException(status_code=422, detail="RELATION_TYPE_INVALID")


def _self_link() -> None:
    raise HTTPException(status_code=422, detail="RELATION_SELF_LINK")


def _relation_duplicate() -> None:
    raise HTTPException(status_code=409, detail="RELATION_DUPLICATE")


def _relation_not_found() -> None:
    raise HTTPException(status_code=404, detail="RELATION_NOT_FOUND")


def _entity_not_found() -> None:
    raise HTTPException(status_code=404, detail="ENTITY_NOT_FOUND")


def _version_conflict() -> None:
    raise HTTPException(status_code=409, detail="VERSION_CONFLICT")


def _endpoint_available_sql(kind_column: str, id_column: str) -> str:
    """SQL predicate proving one polymorphic endpoint is currently visible."""

    return (
        f"(({kind_column} = 'entry' AND EXISTS ("
        f"SELECT 1 FROM entries WHERE entries.id = {id_column} "
        f"AND entries.deleted_at IS NULL AND {VISIBLE_ENTRY})) OR "
        f"({kind_column} = 'entity' AND EXISTS ("
        f"SELECT 1 FROM entities WHERE entities.id = {id_column} "
        "AND entities.archived_at IS NULL)))"
    )


def _active_relation_sql() -> str:
    """One shared visibility predicate for listing, writes, and export."""

    return (
        "r.removed_at IS NULL AND "
        + _endpoint_available_sql("r.from_kind", "r.from_id")
        + " AND "
        + _endpoint_available_sql("r.to_kind", "r.to_id")
    )


def _row_to_entity(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "name": row["name"],
        "description": row["description"],
        "private": bool(row["is_private"]),
        "privacy_level": row["privacy_level"],
        "version": row["version"],
        "archived_at": row["archived_at"],
    }


def _load_entity(connection: sqlite3.Connection, entity_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT id, kind, name, description, is_private, privacy_level, version, archived_at "
        "FROM entities WHERE id = ?",
        (entity_id,),
    ).fetchone()
    if row is None:
        _entity_not_found()
    return row


def _endpoint_info(
    connection: sqlite3.Connection, kind: str, endpoint_id: str
) -> dict[str, Any]:
    """Load one visible endpoint, including its display label and privacy."""

    if kind == "entry":
        row = connection.execute(
            "SELECT id, kind, title, is_private FROM entries "
            "WHERE id = ? AND deleted_at IS NULL AND " + VISIBLE_ENTRY,
            (endpoint_id,),
        ).fetchone()
        if row is None or row["kind"] not in ENTRY_KINDS:
            _endpoint_unavailable()
        return {
            "kind": "entry",
            "id": row["id"],
            "label": row["title"],
            "item_kind": row["kind"],
            "privacy_level": entry_privacy(connection, endpoint_id, bool(row["is_private"])),
        }

    row = connection.execute(
        "SELECT id, kind, name, privacy_level, archived_at FROM entities "
        "WHERE id = ?",
        (endpoint_id,),
    ).fetchone()
    if row is None or row["archived_at"] is not None:
        _endpoint_unavailable()
    return {
        "kind": "entity",
        "id": row["id"],
        "label": row["name"],
        "item_kind": row["kind"],
        "privacy_level": row["privacy_level"],
    }


def _normalize_endpoints(
    from_info: dict[str, Any],
    to_info: dict[str, Any],
    relation_type: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the type-specific endpoint rule and canonicalize ``related``."""

    if relation_type == "involves":
        if from_info["kind"] != "entry" or to_info["kind"] != "entity":
            _relation_type_invalid()
        return from_info, to_info

    if relation_type == "belongs_to":
        if (
            to_info["kind"] != "entity"
            or to_info["item_kind"] not in PROJECT_TOPIC_KINDS
        ):
            _relation_type_invalid()
        return from_info, to_info

    from_key = (from_info["kind"], from_info["id"])
    to_key = (to_info["kind"], to_info["id"])
    if from_key > to_key:
        return to_info, from_info
    return from_info, to_info


def _load_relation_source(row: sqlite3.Row) -> dict[str, Any] | None:
    sources = _load_sources(row["source"])
    return sources[0] if sources else None


def _resolve_relation_source(
    connection: sqlite3.Connection,
    request: MemorySourceRequest | None,
    existing_sources: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, PrivacyLevel]:
    """Resolve at most one source snapshot, reusing the memory rules."""

    if request is None:
        return None, "normal"
    existing: dict[tuple[Any, Any, Any, Any], dict[str, Any]] = {}
    for source in existing_sources:
        existing[_source_key(source)] = source
    return _resolve_source(connection, request, existing)


def _relation_level(left: dict[str, Any], right: dict[str, Any], source: PrivacyLevel) -> PrivacyLevel:
    return strongest_privacy(strongest_privacy(left["privacy_level"], right["privacy_level"]), source)


def _ensure_unique_relation(
    connection: sqlite3.Connection,
    *,
    from_kind: str,
    from_id: str,
    to_kind: str,
    to_id: str,
    relation_type: str,
    exclude_id: str | None = None,
) -> None:
    statement = (
        "SELECT 1 FROM relations WHERE removed_at IS NULL "
        "AND from_kind = ? AND from_id = ? AND to_kind = ? AND to_id = ? "
        "AND type = ?"
    )
    parameters: list[Any] = [from_kind, from_id, to_kind, to_id, relation_type]
    if exclude_id is not None:
        statement += " AND id <> ?"
        parameters.append(exclude_id)
    if connection.execute(statement + " LIMIT 1", parameters).fetchone() is not None:
        _relation_duplicate()


def _load_active_relation(
    connection: sqlite3.Connection, relation_id: str
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT r.* FROM relations r WHERE r.id = ? AND " + _active_relation_sql(),
        (relation_id,),
    ).fetchone()
    if row is None:
        _relation_not_found()
    return row


def _named_endpoint(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": info["kind"],
        "id": info["id"],
        "label": info["label"],
        "item_kind": info["item_kind"],
    }


def _relation_payload(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> dict[str, Any]:
    from_info = _endpoint_info(connection, row["from_kind"], row["from_id"])
    to_info = _endpoint_info(connection, row["to_kind"], row["to_id"])

    stored_source = _load_relation_source(row)
    source = (
        _decorate_sources(connection, [stored_source])[0]
        if stored_source is not None
        else None
    )

    return {
        "id": row["id"],
        "from": _named_endpoint(from_info),
        "to": _named_endpoint(to_info),
        "type": row["type"],
        "description": row["description"],
        "source": source,
        "private": bool(row["is_private"]),
        "privacy_level": row["privacy_level"],
        "version": row["version"],
    }


def _active_relation_rows(
    connection: sqlite3.Connection, extra: str = "", parameters: tuple[Any, ...] = ()
) -> list[sqlite3.Row]:
    statement = (
        "SELECT r.* FROM relations r WHERE "
        + _active_relation_sql()
        + (f" AND {extra}" if extra else "")
        + " ORDER BY r.updated_at DESC, r.id ASC"
    )
    return connection.execute(statement, parameters).fetchall()


def export_relationship_data(
    connection: sqlite3.Connection,
) -> dict[str, list[dict[str, Any]]]:
    """Return active entities and relations plus source snapshots for export.

    Archived entities, trashed or forgotten entries, and soft-removed edges are
    never exported.  The entity and relation dictionaries use exactly the same
    shape as their API counterparts; each exported source adds ``relation_id``
    while retaining its derived ``current_version`` and ``status``.
    """

    entity_rows = connection.execute(
        "SELECT id, kind, name, description, is_private, privacy_level, version, archived_at "
        "FROM entities WHERE archived_at IS NULL ORDER BY created_at ASC, id ASC"
    ).fetchall()
    entities = [_row_to_entity(row) for row in entity_rows]

    relation_rows = connection.execute(
        "SELECT r.* FROM relations r WHERE "
        + _active_relation_sql()
        + " ORDER BY r.created_at ASC, r.id ASC"
    ).fetchall()

    relations: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for row in relation_rows:
        payload = _relation_payload(connection, row)
        relations.append(payload)
        if payload["source"] is not None:
            source = dict(payload["source"])
            source["relation_id"] = row["id"]
            sources.append(source)

    return {"entities": entities, "relations": relations, "sources": sources}


def _insert_entity(connection: sqlite3.Connection, payload: EntityCreateRequest) -> dict[str, Any]:
    entity_id = str(uuid.uuid4())
    level = payload.level()
    now = utc_now()
    connection.execute(
        "INSERT INTO entities "
        "(id, kind, name, description, is_private, privacy_level, version, archived_at, "
        "created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?, ?)",
        (
            entity_id,
            payload.kind,
            payload.name,
            payload.description,
            level != "normal",
            level,
            now,
            now,
        ),
    )
    row = _load_entity(connection, entity_id)
    return _row_to_entity(row)


def _insert_relation(connection: sqlite3.Connection, payload: RelationCreateRequest) -> dict[str, Any]:
    relation_id = str(uuid.uuid4())
    now = utc_now()
    from_info = _endpoint_info(
        connection,
        payload.from_endpoint.kind,
        payload.from_endpoint.id,
    )
    to_info = _endpoint_info(
        connection,
        payload.to_endpoint.kind,
        payload.to_endpoint.id,
    )
    if (
        from_info["kind"] == to_info["kind"]
        and from_info["id"] == to_info["id"]
    ):
        _self_link()
    from_info, to_info = _normalize_endpoints(
        from_info, to_info, payload.type
    )
    source, source_level = _resolve_relation_source(
        connection, payload.source, []
    )
    level = _relation_level(from_info, to_info, source_level)
    _ensure_unique_relation(
        connection,
        from_kind=from_info["kind"],
        from_id=from_info["id"],
        to_kind=to_info["kind"],
        to_id=to_info["id"],
        relation_type=payload.type,
    )
    connection.execute(
        "INSERT INTO relations "
        "(id, from_kind, from_id, to_kind, to_id, type, description, "
        "source, source_entry_id, is_private, privacy_level, version, created_at, "
        "updated_at, removed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL)",
        (
            relation_id,
            from_info["kind"],
            from_info["id"],
            to_info["kind"],
            to_info["id"],
            payload.type,
            payload.description,
            _dump_sources([source]) if source is not None else "[]",
            source.get("entry_id") if source is not None else None,
            level != "normal",
            level,
            now,
            now,
        ),
    )
    row = _load_active_relation(connection, relation_id)
    return _relation_payload(connection, row)


def create_relationship_router(workspace: Workspace) -> APIRouter:
    """Create the fixed, path-parameter-free relationship routes."""

    router = APIRouter(prefix="/relationships", tags=["relationships"])

    @router.post("/entity-list")
    def list_entities(payload: EntityListRequest) -> list[dict[str, Any]]:
        condition = "archived_at IS NOT NULL" if payload.archived else "archived_at IS NULL"
        parameters: list[Any] = []
        statement = (
            "SELECT id, kind, name, description, is_private, privacy_level, version, archived_at "
            "FROM entities WHERE " + condition
        )
        if payload.query:
            statement += " AND instr(lower(name), lower(?)) > 0"
            parameters.append(payload.query)
        statement += " ORDER BY name COLLATE NOCASE ASC, id ASC"
        with read_connection(workspace) as connection:
            rows = connection.execute(statement, parameters).fetchall()
        return [_row_to_entity(row) for row in rows]

    @router.post("/entity-create")
    def create_entity(payload: EntityCreateRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            return _insert_entity(connection, payload)

    @router.post("/entity-update")
    def update_entity(payload: EntityUpdateRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            row = _load_entity(connection, payload.id)
            if int(row["version"]) != payload.expected_version:
                _version_conflict()
            # Omitted optional fields keep their stored value; the UI always
            # sends the full draft, but this also makes partial edits safe.
            description = (
                payload.description
                if "description" in payload.model_fields_set
                else row["description"]
            )
            level = payload.level(row["privacy_level"])
            connection.execute(
                "UPDATE entities SET name = ?, description = ?, is_private = ?, privacy_level = ?, "
                "version = version + 1, updated_at = ? WHERE id = ?",
                (
                    payload.name,
                    description,
                    level != "normal",
                    level,
                    utc_now(),
                    payload.id,
                ),
            )
            promote_relation_privacy(connection, "entity", payload.id, level)
            row = _load_entity(connection, payload.id)
        return _row_to_entity(row)

    @router.post("/entity-archive")
    def archive_entity(payload: EntityVersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            row = _load_entity(connection, payload.id)
            if int(row["version"]) != payload.expected_version:
                _version_conflict()
            now = utc_now()
            connection.execute(
                "UPDATE entities SET archived_at = COALESCE(archived_at, ?), "
                "version = version + 1, updated_at = ? WHERE id = ?",
                (now, now, payload.id),
            )
            row = _load_entity(connection, payload.id)
        return _row_to_entity(row)

    @router.post("/entity-restore")
    def restore_entity(payload: EntityVersionRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            row = _load_entity(connection, payload.id)
            if int(row["version"]) != payload.expected_version:
                _version_conflict()
            now = utc_now()
            connection.execute(
                "UPDATE entities SET archived_at = NULL, version = version + 1, "
                "updated_at = ? WHERE id = ?",
                (now, payload.id),
            )
            row = _load_entity(connection, payload.id)
        return _row_to_entity(row)

    @router.post("/suggest")
    def suggestions(payload: SuggestRequest) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            return suggest(connection, payload.id)

    @router.post("/decide")
    def decide(payload: Decision) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            # Never trust a client-provided label, offset or target. Recompute under the writer lock.
            items = suggest(connection, payload.id)["items"]
            item = next((row for row in items if row["key"] == payload.key), None)
            if item is None:
                raise HTTPException(409, "SUGGESTION_CHANGED")
            if not payload.accept:
                connection.execute(
                    "INSERT INTO relation_dismissals(entry_id,fingerprint) VALUES (?,?)",
                    (payload.id, payload.key),
                )
                return {"accepted": False}
            kind = item["item_kind"]
            target_id = item["target_id"]
            if not target_id:
                entity = _insert_entity(connection, EntityCreateRequest(
                    kind=kind, name=item["label"], privacy_level=item["privacy_level"],
                ))
                target_id = entity["id"]
            request = RelationCreateRequest.model_validate({
                "from": {"kind": "entry", "id": payload.id},
                "to": {"kind": "entity" if kind in ENTITY_KINDS else "entry", "id": target_id},
                "type": payload.type, "description": payload.description, "source": item["source"],
            })
            return {"accepted": True, "relation": _insert_relation(connection, request)}

    @router.post("/list")
    def list_relations(payload: RelationListRequest) -> list[dict[str, Any]]:
        endpoint = payload.endpoint
        extra = "((r.from_kind = ? AND r.from_id = ?) OR (r.to_kind = ? AND r.to_id = ?))"
        parameters = (endpoint.kind, endpoint.id, endpoint.kind, endpoint.id)
        with read_connection(workspace) as connection:
            rows = _active_relation_rows(connection, extra, parameters)
            return [_relation_payload(connection, row) for row in rows]

    @router.post("/create")
    def create_relation(payload: RelationCreateRequest) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                return _insert_relation(connection, payload)
        except sqlite3.IntegrityError:
            _relation_duplicate()

    @router.post("/update")
    def update_relation(payload: RelationUpdateRequest) -> dict[str, Any]:
        try:
            with write_transaction(workspace) as connection:
                row = _load_active_relation(connection, payload.id)
                if int(row["version"]) != payload.expected_version:
                    _version_conflict()
                from_info = _endpoint_info(
                    connection, row["from_kind"], row["from_id"]
                )
                to_info = _endpoint_info(connection, row["to_kind"], row["to_id"])
                if payload.reverse:
                    from_info, to_info = to_info, from_info
                from_info, to_info = _normalize_endpoints(
                    from_info, to_info, payload.type
                )
                stored_source = _load_relation_source(row)
                if "source" in payload.model_fields_set:
                    source, source_level = _resolve_relation_source(
                        connection,
                        payload.source,
                        [stored_source] if stored_source is not None else [],
                    )
                else:
                    # Editing other fields never drops or revalidates the
                    # existing source snapshot.
                    source = stored_source
                    source_level = _source_privacy(connection, source["entry_id"]) if source else "normal"
                level = strongest_privacy(
                    row["privacy_level"], _relation_level(from_info, to_info, source_level)
                )
                _ensure_unique_relation(
                    connection,
                    from_kind=from_info["kind"],
                    from_id=from_info["id"],
                    to_kind=to_info["kind"],
                    to_id=to_info["id"],
                    relation_type=payload.type,
                    exclude_id=payload.id,
                )
                connection.execute(
                    "UPDATE relations SET from_kind = ?, from_id = ?, "
                    "to_kind = ?, to_id = ?, type = ?, description = ?, "
                    "source = ?, source_entry_id = ?, is_private = ?, privacy_level = ?, "
                    "version = version + 1, updated_at = ? WHERE id = ?",
                    (
                        from_info["kind"],
                        from_info["id"],
                        to_info["kind"],
                        to_info["id"],
                        payload.type,
                        payload.description,
                        _dump_sources([source]) if source is not None else "[]",
                        source.get("entry_id") if source is not None else None,
                        level != "normal",
                        level,
                        utc_now(),
                        payload.id,
                    ),
                )
                row = _load_active_relation(connection, payload.id)
                return _relation_payload(connection, row)
        except sqlite3.IntegrityError:
            _relation_duplicate()

    @router.post("/remove")
    def remove_relation(payload: EntityVersionRequest) -> None:
        with write_transaction(workspace) as connection:
            row = _load_active_relation(connection, payload.id)
            if int(row["version"]) != payload.expected_version:
                _version_conflict()
            now = utc_now()
            connection.execute(
                "UPDATE relations SET removed_at = ?, updated_at = ?, "
                "version = version + 1 WHERE id = ?",
                (now, now, payload.id),
            )
        return None

    return router
