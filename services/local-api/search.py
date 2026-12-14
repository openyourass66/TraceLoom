"""Literal, Chinese-capable search over the SQLite workspace for 知迹.

The index is a derived, rebuildable projection of the authoritative ``entries``
table.  Query text, titles, bodies and tags are all normalized the same way
(NFKC + casefold) before being compared, so full/half width forms, case
variants and literal punctuation behave consistently.  FTS5 trigram handles
three-character-or-longer literal phrases; shorter queries use ``instr``.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from bisect import bisect_left
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from memory_types import MemoryType
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from entries import Workspace

SEARCH_TABLE = "entry_search"
SEARCH_FTS_TABLE = "entry_search_fts"
SEARCH_TRIGGERS = (
    "entry_search_ai",
    "entry_search_ad",
    "entry_search_au",
)
SNIPPET_LENGTH = 120
SNIPPET_LEAD = 16

DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# Each statement is executed separately; no executescript is used so the caller
# keeps control of the surrounding transaction.
SEARCH_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS entry_search (
        rowid INTEGER PRIMARY KEY,
        entry_id TEXT NOT NULL UNIQUE REFERENCES entries(id) ON DELETE CASCADE,
        title_norm TEXT NOT NULL,
        body_norm TEXT NOT NULL,
        tags_norm TEXT NOT NULL,
        has_nul INTEGER NOT NULL
    )
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS entry_search_fts USING fts5(
        title_norm,
        body_norm,
        content='entry_search',
        content_rowid='rowid',
        tokenize='trigram case_sensitive 1'
    )
    """,
    "CREATE INDEX IF NOT EXISTS entry_search_nul ON entry_search(has_nul) WHERE has_nul = 1",
    """
    CREATE TRIGGER IF NOT EXISTS entry_search_ai
    AFTER INSERT ON entry_search BEGIN
        INSERT INTO entry_search_fts(rowid, title_norm, body_norm)
        VALUES (new.rowid, new.title_norm, new.body_norm);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS entry_search_ad
    AFTER DELETE ON entry_search BEGIN
        INSERT INTO entry_search_fts(
            entry_search_fts, rowid, title_norm, body_norm
        ) VALUES (
            'delete', old.rowid, old.title_norm, old.body_norm
        );
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS entry_search_au
    AFTER UPDATE ON entry_search BEGIN
        INSERT INTO entry_search_fts(
            entry_search_fts, rowid, title_norm, body_norm
        ) VALUES (
            'delete', old.rowid, old.title_norm, old.body_norm
        );
        INSERT INTO entry_search_fts(rowid, title_norm, body_norm)
        VALUES (new.rowid, new.title_norm, new.body_norm);
    END
    """,
)


def _normalize(value: str) -> str:
    """Apply the single normalization rule used by the projection and queries."""

    return unicodedata.normalize("NFKC", value).casefold()


def _normalize_tags(raw_tags: Any) -> str:
    """Return a JSON array of normalized tags, matching the entries encoding."""

    try:
        tags = json.loads(raw_tags) if isinstance(raw_tags, str) else raw_tags
    except (TypeError, ValueError):
        tags = []
    if not isinstance(tags, list):
        tags = []
    normalized = [_normalize(str(tag)) for tag in tags]
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def _projection(row: sqlite3.Row) -> tuple[str, str, str, str, int]:
    title = _normalize(row["title"])
    annotation = row["annotation"] if "annotation" in row.keys() else ""
    body = _normalize(row["body"])
    if annotation:
        body = f"{body}\n{_normalize(annotation)}"
    return row["id"], title, body, _normalize_tags(row["tags"]), int("\0" in title or "\0" in body)


INSERT_PROJECTION = (
    "INSERT INTO entry_search (entry_id, title_norm, body_norm, tags_norm, has_nul) "
    "VALUES (?, ?, ?, ?, ?)"
)


def create_search_schema(connection: sqlite3.Connection) -> None:
    """Create the projection, FTS index and sync triggers without backfilling."""

    for statement in SEARCH_SCHEMA_STATEMENTS:
        connection.execute(statement)


def sync_search_entry(connection: sqlite3.Connection, entry_id: str) -> None:
    """Copy one entry into the projection or remove its stale projection row.

    This never changes the authoritative ``entries`` row.  It must run inside
    the caller's write transaction so the projection, FTS index and entry change
    commit or roll back together.
    """

    row = connection.execute(
        "SELECT id, title, body, tags, deleted_at, annotation FROM entries WHERE id = ?",
        (entry_id,),
    ).fetchone()
    if row is None or row["deleted_at"] is not None:
        connection.execute(
            "DELETE FROM entry_search WHERE entry_id = ?", (entry_id,)
        )
        return
    connection.execute(
        INSERT_PROJECTION + " "
        "ON CONFLICT(entry_id) DO UPDATE SET "
        "title_norm = excluded.title_norm, "
        "body_norm = excluded.body_norm, "
        "tags_norm = excluded.tags_norm, "
        "has_nul = excluded.has_nul "
        "WHERE title_norm <> excluded.title_norm OR body_norm <> excluded.body_norm "
        "OR tags_norm <> excluded.tags_norm",
        _projection(row),
    )


def rebuild_search_index(connection: sqlite3.Connection) -> int:
    """Recreate the derived search objects and backfill all active entries.

    Runs inside the caller's transaction and returns the number of entries that
    were indexed.  Existing projection/FTS state (including missed syncs or
    partial loss) is discarded first.
    """

    for trigger in SEARCH_TRIGGERS:
        connection.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    connection.execute(f"DROP TABLE IF EXISTS {SEARCH_FTS_TABLE}")
    connection.execute(f"DROP TABLE IF EXISTS {SEARCH_TABLE}")
    create_search_schema(connection)

    rows = connection.execute(
        "SELECT id, title, body, tags, annotation FROM entries WHERE deleted_at IS NULL"
    )
    return connection.executemany(INSERT_PROJECTION, map(_projection, rows)).rowcount


def _literal_fts_phrase(value: str) -> str:
    """Quote a literal string for an FTS5 phrase, escaping embedded quotes."""

    return '"' + value.replace('"', '""') + '"'


def _qualified_columns(columns: str, alias: str) -> str:
    return ", ".join(f"{alias}.{name.strip()}" for name in columns.split(","))


def _original_position(body: str, position: int) -> int:
    """Locate a search offset in the original Unicode text."""

    if position <= 0 or body.isascii():
        return max(0, position)
    upper = min(len(body), max(64, position + 16))
    while upper < len(body) and len(_normalize(body[:upper])) <= position:
        upper = min(len(body), upper * 2)
    return bisect_left(
        range(1, upper + 1), position + 1,
        key=lambda end: len(_normalize(body[:end])),
    )


def _snippet(body: str, position: int) -> str:
    """Return a bounded excerpt from the source text."""
    if len(body) <= SNIPPET_LENGTH:
        return body
    start = max(0, _original_position(body, position) - SNIPPET_LEAD)
    end = start + SNIPPET_LENGTH
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str = Field(default="", max_length=256)
    memory_type: MemoryType | None = None
    kind: Literal["note", "journal", "memory"] | None = None
    date_from: str | None = None
    date_to: str | None = None
    tag: str | None = Field(default=None, max_length=64)
    category: str | None = Field(default=None, max_length=100)
    organization: Literal["active", "favorite", "archived"] | None = None
    related: bool = False
    semantic: bool = False
    limit: int = Field(default=30, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)

    @field_validator("date_from", "date_to")
    @classmethod
    def _validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if DATE_PATTERN.fullmatch(value) is None:
            raise ValueError("date must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("date must be a valid date") from None
        return value

    @model_validator(mode="after")
    def _validate_date_range(self) -> "SearchRequest":
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from must not be after date_to")
        if self.related and self.semantic:
            raise ValueError("semantic cannot be combined with related")
        return self


def create_search_router(workspace: Workspace) -> APIRouter:
    """Create authenticated search routes for one workspace."""

    from entries import (
        ENTRY_SUMMARY_COLUMNS,
        read_connection,
        row_to_entry,
        write_transaction,
    )

    router = APIRouter()
    summary_columns = _qualified_columns(ENTRY_SUMMARY_COLUMNS, "e")
    from semantic_search import SemanticIndex, SemanticUnavailable

    semantic_index = SemanticIndex()

    @router.post("/search")
    def search_entries(payload: SearchRequest) -> dict[str, Any]:
        query_norm = _normalize(payload.q)
        params: dict[str, Any] = {
            "q": query_norm,
            "limit": payload.limit + 1,
            "offset": payload.offset,
        }
        visible_clauses = ["e.deleted_at IS NULL"]
        filter_clauses: list[str] = []
        uses_fts = len(query_norm) >= 3 and "\0" not in query_norm
        if payload.memory_type is not None:
            filter_clauses.append("EXISTS (SELECT 1 FROM memory_types t WHERE t.entry_id = e.id AND t.memory_type = :memory_type)")
            params["memory_type"] = payload.memory_type
        if payload.kind is not None:
            filter_clauses.append("e.kind = :kind")
            params["kind"] = payload.kind
        if payload.date_from is not None:
            filter_clauses.append("e.event_date >= :date_from")
            params["date_from"] = payload.date_from
        if payload.date_to is not None:
            filter_clauses.append("e.event_date <= :date_to")
            params["date_to"] = payload.date_to
        if payload.tag is not None:
            filter_clauses.append(
                "EXISTS (SELECT 1 FROM json_each(s.tags_norm) AS tag_value "
                "WHERE tag_value.value = :tag)"
            )
            params["tag"] = _normalize(payload.tag)
        if payload.category is not None:
            filter_clauses.append(
                "(e.category = :category OR EXISTS (SELECT 1 FROM entry_categories c "
                "WHERE c.entry_id = e.id AND c.category = :category))"
            )
            params["category"] = payload.category
        if payload.organization in ("active", "favorite"):
            filter_clauses.append("NOT EXISTS (SELECT 1 FROM entry_organization o WHERE o.entry_id = e.id AND o.archived = 1)")
        if payload.organization == "favorite":
            filter_clauses.append("EXISTS (SELECT 1 FROM entry_organization o WHERE o.entry_id = e.id AND o.favorite = 1)")
        if payload.organization == "archived":
            filter_clauses.append("EXISTS (SELECT 1 FROM entry_organization o WHERE o.entry_id = e.id AND o.archived = 1)")
        if payload.semantic and query_norm:
            active_clauses = [
                *visible_clauses,
                "NOT EXISTS (SELECT 1 FROM memory_state m "
                "WHERE m.entry_id = e.id AND m.forgotten_at IS NOT NULL)",
            ]
            try:
                with read_connection(workspace) as connection:
                    active_versions = {
                        row["id"]: int(row["version"])
                        for row in connection.execute(
                            f"SELECT e.id, e.version FROM entries e "
                            f"WHERE {' AND '.join(active_clauses)}"
                        )
                    }
                    candidate_versions = {
                        row["id"]: int(row["version"])
                        for row in connection.execute(
                            f"SELECT e.id, e.version "
                            f"FROM {SEARCH_TABLE} s JOIN entries e ON e.id = s.entry_id "
                            f"WHERE {' AND '.join([*active_clauses, *filter_clauses])} "
                            "ORDER BY e.updated_at DESC, e.id ASC",
                            params,
                        )
                    }

                    def fetch_documents(
                        entry_ids: list[str] | tuple[str, ...],
                    ) -> list[tuple[str, int, str, str]]:
                        placeholders = ", ".join("?" for _ in entry_ids)
                        rows = connection.execute(
                            "SELECT e.id, e.version, e.title, "
                            f"substr(e.body, 1, 4096) AS body FROM entries e "
                            f"WHERE e.id IN ({placeholders})",
                            tuple(entry_ids),
                        )
                        return [
                            (row["id"], int(row["version"]), row["title"], row["body"])
                            for row in rows
                        ]

                    try:
                        ranked, done, total = semantic_index.rank(
                            payload.q,
                            active_versions,
                            candidate_versions,
                            fetch_documents,
                        )
                    except SemanticUnavailable:
                        raise HTTPException(
                            status_code=503,
                            detail="SEMANTIC_SEARCH_UNAVAILABLE",
                        ) from None
                    if ranked is None:
                        return {
                            "results": [],
                            "next_offset": None,
                            "indexing": {"done": done, "total": total},
                        }
                    page = ranked[
                        payload.offset : payload.offset + payload.limit
                    ]
                    if not page:
                        return {"results": [], "next_offset": None}
                    page_ids = [entry_id for entry_id, _ in page]
                    placeholders = ", ".join("?" for _ in page_ids)
                    rows = connection.execute(
                        f"SELECT {summary_columns}, "
                        "(SELECT memory_type FROM memory_types WHERE entry_id = e.id) AS memory_type, "
                        f"substr(e.body, 1, {SNIPPET_LENGTH + 1}) AS snippet_source "
                        "FROM entries e "
                        f"WHERE e.id IN ({placeholders})",
                        tuple(page_ids),
                    )
                    rows_by_id = {row["id"]: row for row in rows}
                    results: list[dict[str, Any]] = []
                    for entry_id, similarity in page:
                        row = rows_by_id.get(entry_id)
                        if row is None:
                            continue
                        entry = row_to_entry(row)
                        entry["snippet"] = _snippet(row["snippet_source"], 0)
                        entry["recall_reason"] = "semantic"
                        entry["similarity"] = round(float(similarity), 6)
                        results.append(entry)
                    next_offset = (
                        payload.offset + payload.limit
                        if payload.offset + payload.limit < len(ranked)
                        else None
                    )
                    return {"results": results, "next_offset": next_offset}
            except HTTPException:
                raise
            except sqlite3.Error:
                raise HTTPException(
                    status_code=500, detail="SEARCH_FAILED"
                ) from None
        literal_match = "(instr(title_norm, :q) > 0 OR instr(body_norm, :q) > 0)"
        if uses_fts:
            params["match"] = _literal_fts_phrase(query_norm)
            # SQLite's trigram tokenizer stops at an embedded NUL.
            source = (
                f"FROM (SELECT rowid FROM {SEARCH_FTS_TABLE} "
                f"WHERE {SEARCH_FTS_TABLE} MATCH :match UNION "
                f"SELECT rowid FROM {SEARCH_TABLE} WHERE has_nul = 1 AND {literal_match}) m "
                f"JOIN {SEARCH_TABLE} s ON s.rowid = m.rowid "
                "JOIN entries e ON e.id = s.entry_id"
            )
            direct_clauses = [*visible_clauses, *filter_clauses]
        else:
            source = (
                f"FROM {SEARCH_TABLE} s JOIN entries e ON e.id = s.entry_id"
            )
            direct_clauses = [*visible_clauses, *filter_clauses]
            if query_norm:
                direct_clauses.append(literal_match)

        if payload.related and query_norm:
            # Seeds are every direct query hit, before metadata filters, so an
            # associated entry can still match the requested filters.
            seed_clauses = [
                *visible_clauses,
                "NOT EXISTS (SELECT 1 FROM memory_state m "
                "WHERE m.entry_id = e.id AND m.forgotten_at IS NOT NULL)",
            ]
            if not uses_fts:
                seed_clauses.append(literal_match)
            seed_select = f"SELECT e.id AS id {source} WHERE {' AND '.join(seed_clauses)}"
            association_sql = (
                "SELECT id, 0 AS recall_rank, 'direct' AS recall_reason FROM seeds "
                "UNION ALL "
                "SELECT r.to_id AS id, 1 AS recall_rank, 'relation' AS recall_reason "
                "FROM seeds sd JOIN relations r "
                "ON r.from_kind = 'entry' AND r.from_id = sd.id "
                "WHERE r.removed_at IS NULL AND r.to_kind = 'entry' "
                "UNION ALL "
                "SELECT r.from_id AS id, 1 AS recall_rank, 'relation' AS recall_reason "
                "FROM seeds sd JOIN relations r "
                "ON r.to_kind = 'entry' AND r.to_id = sd.id "
                "WHERE r.removed_at IS NULL AND r.from_kind = 'entry' "
                "UNION ALL "
                "SELECT r.from_id AS id, 1 AS recall_rank, 'entity' AS recall_reason "
                "FROM entities en JOIN relations r "
                "ON r.to_kind = 'entity' AND r.to_id = en.id "
                "WHERE en.archived_at IS NULL AND r.removed_at IS NULL "
                "AND r.from_kind = 'entry' "
                "AND instr(zhiji_normalize(en.name), :q) > 0 "
                "UNION ALL "
                "SELECT r.to_id AS id, 1 AS recall_rank, 'entity' AS recall_reason "
                "FROM entities en JOIN relations r "
                "ON r.from_kind = 'entity' AND r.from_id = en.id "
                "WHERE en.archived_at IS NULL AND r.removed_at IS NULL "
                "AND r.to_kind = 'entry' "
                "AND instr(zhiji_normalize(en.name), :q) > 0 "
                "UNION ALL "
                "SELECT json_extract(src.value, '$.entry_id') AS id, "
                "1 AS recall_rank, 'source' AS recall_reason "
                "FROM seeds sd JOIN memory_state m ON m.entry_id = sd.id "
                "JOIN json_each(m.sources) AS src "
                "WHERE m.forgotten_at IS NULL "
                "AND json_extract(src.value, '$.entry_id') IS NOT NULL "
                "UNION ALL "
                "SELECT m.entry_id AS id, 1 AS recall_rank, 'source' AS recall_reason "
                "FROM memory_state m JOIN json_each(m.sources) AS src "
                "JOIN seeds sd ON sd.id = json_extract(src.value, '$.entry_id') "
                "WHERE m.forgotten_at IS NULL"
            )
            statement = (
                "WITH seeds AS MATERIALIZED ("
                f"{seed_select}), "
                "candidates AS MATERIALIZED ("
                "SELECT id, MIN(recall_rank) AS recall_rank, "
                "MIN(recall_reason) AS recall_reason "
                f"FROM ({association_sql}) GROUP BY id) "
                f"SELECT {summary_columns}, "
                "(SELECT memory_type FROM memory_types WHERE entry_id = e.id) AS memory_type, "
                "c.recall_reason AS recall_reason, "
                "CASE WHEN instr(s.title_norm, :q) > 0 THEN 0 "
                "ELSE instr(s.body_norm, :q) - 1 END AS body_position, "
                "CASE WHEN (c.recall_rank > 0 OR instr(s.title_norm, :q) > 0) AND s.has_nul = 0 "
                f"THEN substr(e.body, 1, {SNIPPET_LENGTH + 1}) ELSE e.body END AS snippet_source "
                "FROM candidates c JOIN entries e ON e.id = c.id "
                "JOIN entry_search s ON s.entry_id = e.id "
                f"WHERE {' AND '.join([*visible_clauses, *filter_clauses])} "
                "AND NOT EXISTS (SELECT 1 FROM memory_state m "
                "WHERE m.entry_id = e.id AND m.forgotten_at IS NOT NULL) "
                "ORDER BY c.recall_rank ASC, (instr(s.title_norm, :q) > 0) DESC, "
                "e.updated_at DESC, e.id ASC "
                "LIMIT :limit OFFSET :offset"
            )
        else:
            # Sort only the lightweight rows. Read excerpt sources for the selected page.
            statement = (
                "WITH hits AS MATERIALIZED ("
                "SELECT e.id AS id, s.rowid AS projection_id, e.updated_at AS updated_at, "
                "CASE WHEN :q <> '' AND instr(s.title_norm, :q) > 0 THEN 1 ELSE 0 END AS title_hit "
                f"{source} "
                f"WHERE {' AND '.join(direct_clauses)} "
                "ORDER BY title_hit DESC, e.updated_at DESC, e.id ASC "
                "LIMIT :limit OFFSET :offset) "
                f"SELECT {summary_columns}, "
                "(SELECT memory_type FROM memory_types WHERE entry_id = e.id) AS memory_type, "
                "'direct' AS recall_reason, "
                "CASE WHEN hits.title_hit = 1 OR :q = '' THEN 0 "
                "ELSE instr(s.body_norm, :q) - 1 END AS body_position, "
                "CASE WHEN (hits.title_hit = 1 OR :q = '') AND s.has_nul = 0 "
                f"THEN substr(e.body, 1, {SNIPPET_LENGTH + 1}) ELSE e.body END AS snippet_source "
                "FROM hits JOIN entries e ON e.id = hits.id "
                "JOIN entry_search s ON s.rowid = hits.projection_id "
                "ORDER BY hits.title_hit DESC, hits.updated_at DESC, hits.id ASC"
            )
        results: list[dict[str, Any]] = []
        has_more = False
        try:
            with read_connection(workspace) as connection:
                if payload.related and query_norm:
                    connection.create_function(
                        "zhiji_normalize", 1, _normalize, deterministic=True
                    )
                for row in connection.execute(statement, params):
                    if len(results) == payload.limit:
                        has_more = True
                        break
                    entry = row_to_entry(row)
                    entry["snippet"] = _snippet(row["snippet_source"], row["body_position"])
                    entry["recall_reason"] = row["recall_reason"]
                    results.append(entry)
        except sqlite3.Error:
            raise HTTPException(status_code=500, detail="SEARCH_FAILED") from None
        return {
            "results": results,
            "next_offset": (
                payload.offset + payload.limit if has_more else None
            ),
        }

    @router.post("/search/rebuild")
    def rebuild_search() -> dict[str, int]:
        try:
            with write_transaction(workspace) as connection:
                indexed = rebuild_search_index(connection)
        except sqlite3.Error:
            raise HTTPException(
                status_code=500, detail="SEARCH_REBUILD_FAILED"
            ) from None
        return {"indexed": indexed}

    return router
