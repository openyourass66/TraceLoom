"""Read-only comparison of independent memories against one saved memory."""

import json
import re
import sqlite3
from decimal import Decimal
from itertools import islice
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from privacy import entry_privacy
from search import _normalize


class EvolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str | None = Field(default=None, min_length=1, max_length=64)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=20, ge=1, le=50)
    cross_source: bool = False

    @model_validator(mode="after")
    def _cross_source_has_no_tag(self) -> "EvolutionRequest":
        if self.cross_source and self.tag is not None:
            raise ValueError("cross_source cannot be combined with tag")
        return self


_NEGATION = re.compile(r"不再|没有|并不|从不|不|没")
_PREDICATE = re.compile(r"喜欢|爱好|接受|同意|支持|参加|使用|居住|需要|计划|允许|愿意|擅长|习惯|喝|吃|去|想|有|是|在|会")
_AMOUNT = re.compile(r"(?<![\d.+\-])\d+(?:\.\d+)?(?=分钟|小时|公里|千米|公斤|千克|毫升|次|天|周|年|月|日|元|米|岁|%|本|页|人)")
_COMPARISON_LIMIT = 4096
_SIGNALS = ("same", "opposite", "quantity")
_CROSS_SOURCE_SQL = """
    WITH originals AS MATERIALIZED (
        SELECT json_extract(src.value, '$.entry_id') AS id, e.deleted_at
        FROM memory_state a, json_each(a.sources) src
        JOIN entries e ON e.id = json_extract(src.value, '$.entry_id')
        WHERE a.entry_id = :anchor_id AND e.kind IN ('note', 'journal')
    )
    SELECT e.id, e.title, e.event_date, e.created_at, e.is_private,
           substr(e.body,1,4097) AS body, m.nature, m.locked, t.memory_type
    FROM entries e JOIN memory_state m ON m.entry_id=e.id
    LEFT JOIN memory_types t ON t.entry_id=e.id
    WHERE e.deleted_at IS NULL AND m.forgotten_at IS NULL
      AND (
          e.id = :anchor_id
          OR (
              EXISTS (SELECT 1 FROM originals WHERE deleted_at IS NULL)
              AND EXISTS (
                  SELECT 1 FROM json_each(m.sources) candidate_source
                  JOIN entries se ON se.id = json_extract(candidate_source.value, '$.entry_id')
                  WHERE se.deleted_at IS NULL AND se.kind IN ('note', 'journal')
              )
              AND NOT EXISTS (
                  SELECT 1 FROM json_each(m.sources) candidate_source
                  JOIN originals anchor_source
                    ON json_extract(candidate_source.value, '$.entry_id') = anchor_source.id
              )
          )
      )
    ORDER BY coalesce(e.event_date, substr(e.created_at,1,10)), e.created_at, e.id
"""


def _statement(text: str) -> str:
    return re.sub(r"\s+", "", text).rstrip("。.!！")


def _signal(left: str, right: str) -> str:
    """Only flag a polarity or number change if the rest of the statement matches."""
    if not left or not right or max(len(left), len(right)) > _COMPARISON_LIMIT:
        return "different"
    left, right = _statement(left), _statement(right)
    if not left or not right:
        return "different"
    if left == right:
        return "same"
    for negative, positive in ((left, right), (right, left)):
        markers = list(_NEGATION.finditer(negative))
        if len(markers) == 1 and not _NEGATION.search(positive):
            marker = markers[0]
            if (_PREDICATE.match(negative, marker.end())
                    and negative[:marker.start()] + negative[marker.end():] == positive):
                return "opposite"
    a, b = list(_AMOUNT.finditer(left)), list(_AMOUNT.finditer(right))
    if len(a) == len(b) == 1:
        first, second = a[0], b[0]
        if (left[:first.start()] == right[:second.start()] and left[first.end():] == right[second.end():]
                and Decimal(first.group()) != Decimal(second.group())):
            return "quantity"
    return "different"


def _timing(anchor_date: str | None, row_date: str | None) -> str:
    if anchor_date and row_date:
        return "same_day" if row_date == anchor_date else "different_day"
    return "unknown"


def _item(
    connection: sqlite3.Connection,
    memory_id: str,
    anchor: sqlite3.Row,
    base: str,
    row: sqlite3.Row,
) -> dict[str, Any]:
    return {
        "id": row["id"], "title": row["title"], "event_date": row["event_date"],
        "created_at": row["created_at"], "excerpt": row["body"][:240],
        "truncated": len(row["body"]) > 240,
        "nature": row["nature"], "memory_type": row["memory_type"], "locked": bool(row["locked"]),
        "privacy_level": entry_privacy(connection, row["id"], bool(row["is_private"])),
        "timing": _timing(anchor["event_date"], row["event_date"]),
        "signal": "anchor" if row["id"] == memory_id else _signal(base, _normalize(row["body"])),
    }


def _cross_source_evolution(
    connection: sqlite3.Connection,
    memory_id: str,
    anchor: sqlite3.Row,
    query: EvolutionRequest,
) -> dict[str, Any]:
    """Compare against every memory whose usable sources do not overlap the anchor."""
    rows = connection.execute(_CROSS_SOURCE_SQL, {"anchor_id": memory_id})
    base = _normalize(anchor["body"])
    matches = (
        row for row in rows
        if row["id"] == memory_id or _signal(base, _normalize(row["body"])) in _SIGNALS
    )
    page = list(islice(matches, query.offset, query.offset + query.limit + 1))
    return {
        "title": anchor["title"], "tags": json.loads(anchor["tags"]),
        "event_date": anchor["event_date"], "excerpt": anchor["body"][:240],
        "results": [_item(connection, memory_id, anchor, base, row) for row in page[:query.limit]],
        "next_offset": (
            query.offset + query.limit
            if len(page) > query.limit else None
        ),
    }


def evolution(connection: sqlite3.Connection, memory_id: str, query: EvolutionRequest) -> dict[str, Any]:
    anchor = connection.execute(
        "SELECT title, tags, event_date, substr(body,1,4097) AS body FROM entries WHERE id=?",
        (memory_id,),
    ).fetchone()
    if query.cross_source:
        return _cross_source_evolution(connection, memory_id, anchor, query)
    tags = json.loads(anchor["tags"])
    params: dict[str, Any] = {"limit": query.limit + 1, "offset": query.offset}
    if query.tag is None:
        predicate = "s.title_norm = :title"
        params["title"] = _normalize(anchor["title"])
    else:
        if query.tag not in tags:
            raise HTTPException(422, "MEMORY_TAG_INVALID")
        predicate = "EXISTS (SELECT 1 FROM json_each(s.tags_norm) WHERE value = :tag)"
        params["tag"] = _normalize(query.tag)

    rows = connection.execute(f"""
        WITH page AS MATERIALIZED (
            SELECT e.id, coalesce(e.event_date, substr(e.created_at,1,10)) AS day, e.created_at
            FROM entries e JOIN memory_state m ON m.entry_id=e.id
            JOIN entry_search s ON s.entry_id=e.id
            WHERE e.deleted_at IS NULL AND m.forgotten_at IS NULL AND ({predicate})
            ORDER BY day, e.created_at, e.id LIMIT :limit OFFSET :offset
        )
        SELECT e.id, e.title, e.event_date, e.created_at, e.is_private, substr(e.body,1,4097) AS body,
               m.nature, m.locked, t.memory_type
        FROM page p JOIN entries e ON e.id=p.id JOIN memory_state m ON m.entry_id=e.id
        LEFT JOIN memory_types t ON t.entry_id=e.id
        ORDER BY p.day, p.created_at, p.id
    """, params).fetchall()
    base = _normalize(anchor["body"])
    return {
        "title": anchor["title"], "tags": tags, "event_date": anchor["event_date"],
        "excerpt": anchor["body"][:240],
        "results": [_item(connection, memory_id, anchor, base, row) for row in rows[:query.limit]],
        "next_offset": query.offset + query.limit if len(rows) > query.limit else None,
    }
