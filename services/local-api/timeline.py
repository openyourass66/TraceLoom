"""Query dates and direct entity relationships for the local timeline."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from memory_types import MemoryType
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from entries import (
    ENTRY_SUMMARY_COLUMNS,
    EVENT_DATE_PATTERN,
    VISIBLE_ENTRY,
    read_connection,
    row_to_entry,
)
from relationships import UUID_PATTERN
from search import _normalize

if TYPE_CHECKING:
    from entries import Workspace

# The stored ISO timestamp starts with the UTC creation day.
TIMELINE_DATE = "COALESCE(entries.event_date, substr(entries.created_at, 1, 10))"
TIMELINE_SOURCE = (
    "CASE WHEN entries.event_date IS NOT NULL THEN 'event' ELSE 'created' END"
)


class TimelineRequest(BaseModel):
    """The fixed, additive filters accepted by ``POST /timeline``."""

    model_config = ConfigDict(extra="forbid")

    memory_type: MemoryType | None = None
    kind: Literal["note", "journal", "memory"] | None = None
    entity_id: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    q: str | None = Field(default=None, max_length=256)
    tag: str | None = Field(default=None, max_length=64)
    category: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=30, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)

    @field_validator("entity_id")
    @classmethod
    def _validate_entity_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("entity_id must be a canonical UUID")
        return value

    @field_validator("date_from", "date_to")
    @classmethod
    def _validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if EVENT_DATE_PATTERN.fullmatch(value) is None:
            raise ValueError("date must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("date must be a valid date") from None
        return value

    @model_validator(mode="after")
    def _validate_date_range(self) -> "TimelineRequest":
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from must not be after date_to")
        return self


ENTITY_FILTER = """
    EXISTS (SELECT 1 FROM entities WHERE id = :entity_id AND archived_at IS NULL)
    AND EXISTS (
        SELECT 1 FROM relations r
        WHERE r.removed_at IS NULL AND (
            (r.from_kind = 'entry' AND r.from_id = entries.id
             AND r.to_kind = 'entity' AND r.to_id = :entity_id)
            OR
            (r.to_kind = 'entry' AND r.to_id = entries.id
             AND r.from_kind = 'entity' AND r.from_id = :entity_id)
        )
    )
"""


def create_timeline_router(workspace: Workspace) -> APIRouter:
    """Create the fixed timeline route for one workspace."""

    router = APIRouter()

    @router.post("/timeline")
    def timeline(payload: TimelineRequest) -> dict[str, Any]:
        clauses = ["entries.deleted_at IS NULL", VISIBLE_ENTRY]
        parameters: dict[str, Any] = {
            "limit": payload.limit + 1,
            "offset": payload.offset,
        }
        if payload.memory_type is not None:
            clauses.append("EXISTS (SELECT 1 FROM memory_types t WHERE t.entry_id = entries.id AND t.memory_type = :memory_type)")
            parameters["memory_type"] = payload.memory_type
        if payload.kind is not None:
            clauses.append("entries.kind = :kind")
            parameters["kind"] = payload.kind
        if payload.date_from is not None:
            clauses.append(f"{TIMELINE_DATE} >= :date_from")
            parameters["date_from"] = payload.date_from
        if payload.date_to is not None:
            clauses.append(f"{TIMELINE_DATE} <= :date_to")
            parameters["date_to"] = payload.date_to
        if payload.q:
            clauses.append(
                "EXISTS (SELECT 1 FROM entry_search s WHERE s.entry_id = entries.id "
                "AND (instr(s.title_norm, :q) > 0 OR instr(s.body_norm, :q) > 0))"
            )
            parameters["q"] = _normalize(payload.q)
        if payload.tag is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM entry_search s, json_each(s.tags_norm) AS tag_value "
                "WHERE s.entry_id = entries.id AND tag_value.value = :tag)"
            )
            parameters["tag"] = _normalize(payload.tag)
        if payload.category is not None:
            clauses.append(
                "(entries.category = :category OR EXISTS (SELECT 1 FROM entry_categories c "
                "WHERE c.entry_id = entries.id AND c.category = :category))"
            )
            parameters["category"] = payload.category
        if payload.entity_id is not None:
            clauses.append(ENTITY_FILTER)
            parameters["entity_id"] = payload.entity_id

        statement = (
            f"SELECT {ENTRY_SUMMARY_COLUMNS}, "
            "(SELECT memory_type FROM memory_types WHERE entry_id = entries.id) AS memory_type, "
            f"{TIMELINE_DATE} AS timeline_date, "
            f"{TIMELINE_SOURCE} AS date_source "
            "FROM entries "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY timeline_date DESC, entries.created_at DESC, entries.id ASC "
            "LIMIT :limit OFFSET :offset"
        )
        with read_connection(workspace) as connection:
            rows = connection.execute(statement, parameters).fetchall()
            note_ids = [
                str(row["id"]) for row in rows[: payload.limit] if row["kind"] == "note"
            ]
            materials: dict[str, Any] = {}
            if note_ids:
                from knowledge import material_details_map

                materials = material_details_map(connection, note_ids)

        results: list[dict[str, Any]] = []
        for row in rows[: payload.limit]:
            entry = row_to_entry(row)
            entry["timeline_date"] = row["timeline_date"]
            entry["date_source"] = row["date_source"]
            material = materials.get(entry["id"])
            if entry["kind"] == "note" and material is not None:
                entry["material"] = material
            results.append(entry)
        return {
            "results": results,
            "next_offset": (
                payload.offset + payload.limit if len(rows) > payload.limit else None
            ),
        }

    return router
