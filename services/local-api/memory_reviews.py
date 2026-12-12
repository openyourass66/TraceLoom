"""Local candidate review. Only explicit approval writes a searchable memory."""

import sqlite3
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from entries import Workspace, read_connection, utc_now, write_transaction
from privacy import entry_privacy
from search import _normalize
from memories import MemorySourceRequest, MemoryWrite, _source_key


def create_review_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE memory_reviews (
            id TEXT PRIMARY KEY NOT NULL,
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            start INTEGER NOT NULL,
            end INTEGER NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            is_private INTEGER NOT NULL CHECK(is_private IN (0,1)),
            created_at TEXT NOT NULL,
            UNIQUE(entry_id, version, start, end, title, body)
        )
    """)


class QueueItem(MemorySourceRequest):
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=2000)


class ReviewId(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=36, max_length=36)


def _source(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    from memory_candidates import _read_candidate_source

    return _read_candidate_source(connection, row["entry_id"], row["version"], row["start"], row["end"], True)


def consume_review(connection: sqlite3.Connection, payload: MemoryWrite, sources: list[dict]) -> dict:
    """Validate and consume inside the caller's write transaction, before saving its revision."""
    row = connection.execute("SELECT * FROM memory_reviews WHERE id = ?", (payload.review_id,)).fetchone()
    if not row:
        raise HTTPException(409, "REVIEW_UNAVAILABLE")
    if not payload.memory_type:
        raise HTTPException(422, "MEMORY_TYPE_REQUIRED")
    expected = _source_key(_source(connection, row))
    if not any(_source_key(source) == expected for source in sources):
        raise HTTPException(409, "REVIEW_SOURCE_MISMATCH")
    connection.execute("DELETE FROM memory_reviews WHERE id = ?", (row["id"],))
    return {"id": row["id"], "queued_at": row["created_at"], "source_id": row["entry_id"]}


def review_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/memory-candidates")

    @router.post("/queue")
    def queue(payload: QueueItem) -> dict[str, str]:
        from memory_candidates import _read_candidate_source

        title, body = payload.title.strip(), payload.body.strip()
        if not title or not body or payload.start is None or payload.end is None:
            raise HTTPException(422, "CANDIDATE_INVALID_RANGE")
        with write_transaction(workspace) as connection:
            _read_candidate_source(connection, payload.entry_id, payload.version, payload.start, payload.end, True)
            key = (payload.entry_id, payload.version, payload.start, payload.end, title, body)
            prior = connection.execute(
                "SELECT id FROM memory_reviews WHERE entry_id=? AND version=? AND start=? AND end=? "
                "AND title=? AND body=?", key,
            ).fetchone()
            if prior:
                return {"id": prior["id"]}
            review_id = str(uuid4())
            connection.execute(
                "INSERT INTO memory_reviews (id,entry_id,version,start,end,title,body,is_private,created_at) "
                "VALUES (?,?,?,?,?,?,?,(SELECT is_private FROM entries WHERE id=?),?)",
                (review_id, *key, payload.entry_id, utc_now()),
            )
            return {"id": review_id}

    @router.post("/reviews")
    def reviews() -> list[dict[str, Any]]:
        items = []
        with read_connection(workspace) as connection:
            for row in connection.execute("SELECT * FROM memory_reviews ORDER BY created_at, id"):
                item = {"id": row["id"], "created_at": row["created_at"]}
                try:
                    source = _source(connection, row)
                except HTTPException as error:
                    # Keep stale records dismissible without redisplaying restricted content.
                    item["blocked"] = error.detail
                else:
                    item.update(title=row["title"], body=row["body"], source=source, private=bool(row["is_private"]))
                items.append(item)
        return items

    @router.post("/compare")
    def compare(payload: ReviewId) -> list[dict[str, Any]]:
        with read_connection(workspace) as connection:
            review = connection.execute("SELECT * FROM memory_reviews WHERE id=?", (payload.id,)).fetchone()
            if review is None:
                raise HTTPException(409, "REVIEW_UNAVAILABLE")
            _source(connection, review)
            rows = connection.execute("""
                SELECT e.id, e.title, e.event_date, e.created_at, e.is_private, m.locked,
                       substr(e.body, 1, 200) AS excerpt, s.body_norm = :body AS same_body
                FROM entries e JOIN memory_state m ON m.entry_id=e.id
                JOIN entry_search s ON s.entry_id=e.id
                WHERE e.deleted_at IS NULL AND m.forgotten_at IS NULL
                  AND (s.title_norm = :title OR s.body_norm = :body)
                ORDER BY coalesce(e.event_date, substr(e.created_at,1,10)) DESC, e.created_at DESC, e.id
                LIMIT 20
            """, {"title": _normalize(review["title"]), "body": _normalize(review["body"])})
            return [
                {
                    "id": row["id"], "title": row["title"], "excerpt": row["excerpt"],
                    "event_date": row["event_date"], "created_at": row["created_at"],
                    "same_body": bool(row["same_body"]), "locked": bool(row["locked"]),
                    "privacy_level": entry_privacy(connection, row["id"], bool(row["is_private"])),
                }
                for row in rows
            ]

    @router.post("/dismiss")
    def dismiss(payload: ReviewId) -> dict[str, bool]:
        with write_transaction(workspace) as connection:
            deleted = connection.execute("DELETE FROM memory_reviews WHERE id=?", (payload.id,))
            return {"dismissed": bool(deleted.rowcount)}

    return router
