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
from semantic_search import SIMILARITY_LIMIT, SemanticIndex, SemanticUnavailable


class EvolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str | None = Field(default=None, min_length=1, max_length=64)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=20, ge=1, le=SIMILARITY_LIMIT)
    cross_source: bool = False

    @model_validator(mode="after")
    def _cross_source_has_no_tag(self) -> "EvolutionRequest":
        if self.cross_source and self.tag is not None:
            raise ValueError("cross_source cannot be combined with tag")
        return self


_NEGATION = re.compile(r"不再|没有|并不|从不|不|没")
_PREDICATE = re.compile(r"喜欢|爱好|接受|同意|支持|参加|使用|居住|需要|计划|允许|愿意|擅长|习惯|喝|吃|去|想|有|是|在|会")
_AMOUNT = re.compile(
    r"(?<![\d.+\-])(\d+(?:\.\d+)?)(分钟|小时|公里|千米|公斤|千克|毫升|升|克|次|天|周|年|月|日|元|米|岁|%|本|页|人)")
_QUESTION = re.compile(r"[?？]|(?:吗|呢)[。.!！]?$")
_SYNONYMS = (("喜爱", "喜欢"), ("居住在", "住在"), ("打算", "计划"))
_PREDICATE_PAIRS = (("支持", "反对"), ("同意", "拒绝"), ("喜欢", "讨厌"))
_UNITS = {
    "米": ("length", Decimal(1)), "公里": ("length", Decimal(1000)), "千米": ("length", Decimal(1000)),
    "分钟": ("time", Decimal(1)), "小时": ("time", Decimal(60)),
    "克": ("mass", Decimal(1)), "千克": ("mass", Decimal(1000)), "公斤": ("mass", Decimal(1000)),
    "毫升": ("volume", Decimal(1)), "升": ("volume", Decimal(1000)),
}
_COMPARISON_LIMIT = 4096
_SIGNALS = ("same", "opposite", "quantity")
# The default page is 20 rows, so the cap covers a normal page while bounding
# model work for callers that request a larger page.
_SEMANTIC_DUPLICATE_SIMILARITY = 0.9
_SEMANTIC_CONFLICT_SIMILARITY = 0.85
_SEMANTIC_TEXT_LIMIT = 240
_semantic_index = SemanticIndex()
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
    text = re.sub(r"\s+", "", text).rstrip("。.!！")
    for source, target in _SYNONYMS:
        text = text.replace(source, target)
    return text


def _predicate_opposite(left: str, right: str) -> bool:
    """Swap one of two known opposing predicates only when everything else matches."""
    if _NEGATION.search(left) or _NEGATION.search(right):
        return False
    for first, second in _PREDICATE_PAIRS:
        for source, target, before, after in (
            (left, right, first, second),
            (right, left, first, second),
        ):
            if source.count(before) == 1 and target.count(after) == 1 and source.replace(before, after) == target:
                return True
    return False


def _quantity_signal(left: str, right: str) -> str | None:
    """Compare a single positive amount after converting known units to one base."""
    a, b = list(_AMOUNT.finditer(left)), list(_AMOUNT.finditer(right))
    if len(a) != len(b) or len(a) != 1:
        return None
    first, second = a[0], b[0]
    left_tail, right_tail = left[first.end():], right[second.end():]
    if left[:first.start()] != right[:second.start()] or left_tail != right_tail:
        return None
    amount_a, unit_a = Decimal(first.group(1)), first.group(2)
    amount_b, unit_b = Decimal(second.group(1)), second.group(2)
    spec_a, spec_b = _UNITS.get(unit_a), _UNITS.get(unit_b)
    if spec_a and spec_b:
        if spec_a[0] != spec_b[0]:
            return None
        return "same" if amount_a * spec_a[1] == amount_b * spec_b[1] else "quantity"
    if unit_a == unit_b:
        return "same" if amount_a == amount_b else "quantity"
    return None


def _signal(left: str, right: str) -> str:
    """Only flag a polarity or number change if the rest of the statement matches."""
    if not left or not right or max(len(left), len(right)) > _COMPARISON_LIMIT:
        return "different"
    left, right = _statement(left), _statement(right)
    if not left or not right:
        return "different"
    if _QUESTION.search(left) or _QUESTION.search(right):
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
    if _predicate_opposite(left, right):
        return "opposite"
    return _quantity_signal(left, right) or "different"


def _timing(anchor_date: str | None, row_date: str | None) -> str:
    if anchor_date and row_date:
        return "same_day" if row_date == anchor_date else "different_day"
    return "unknown"


def _polarity_remainders(left: str, right: str) -> tuple[str, str] | None:
    """Remove one explicit negation or known opposite predicate from each side.

    The returned pair keeps the original argument order.  ``None`` means the
    polarity is not explicit enough to call the difference a conflict.
    """

    left, right = _statement(left), _statement(right)
    for negative, positive, negative_left in ((left, right, True), (right, left, False)):
        markers = list(_NEGATION.finditer(negative))
        if len(markers) == 1 and not _NEGATION.search(positive):
            marker = markers[0]
            if _PREDICATE.match(negative, marker.end()):
                remainder = negative[:marker.start()] + negative[marker.end():]
                return (remainder, positive) if negative_left else (positive, remainder)
    if _NEGATION.search(left) or _NEGATION.search(right):
        return None
    matches: list[tuple[str, str]] = []
    for first, second in _PREDICATE_PAIRS:
        if (left.count(first) == 1 and right.count(second) == 1
                and first not in right and second not in left):
            matches.append((left.replace(first, ""), right.replace(second, "")))
        if (right.count(first) == 1 and left.count(second) == 1
                and first not in left and second not in right):
            matches.append((left.replace(second, ""), right.replace(first, "")))
    return matches[0] if len(matches) == 1 else None


def _apply_semantic_hints(
    base: str,
    anchor_type: str | None,
    page: list[tuple[dict[str, Any], sqlite3.Row]],
    index: SemanticIndex | None,
) -> None:
    """Add review-only hints for short, same-type statements.

    Deterministic signals are never replaced.  Only statements the lexical
    comparison could not classify are sent to the local model, and a high score
    means "possibly duplicate" or, with explicit opposite wording, "possibly
    conflicting"; neither is an automatic decision.
    """

    if index is None or anchor_type is None or not base or len(base) > _SEMANTIC_TEXT_LIMIT:
        return

    candidates: list[tuple[dict[str, Any], str]] = []
    for item, row in page:
        if item["signal"] != "different" or item["memory_type"] != anchor_type:
            continue
        body = _normalize(row["body"])
        if not body or len(body) > _SEMANTIC_TEXT_LIMIT:
            continue
        candidates.append((item, body))

    duplicates: list[tuple[dict[str, Any], str]] = []
    conflicts: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for item, body in candidates:
        remainders = _polarity_remainders(base, body)
        if remainders is not None and all(len(part) >= 2 for part in remainders):
            conflicts.setdefault(remainders[0], []).append((item, remainders[1]))
        else:
            duplicates.append((item, body))

    if duplicates:
        try:
            scores = index.similarities(base, [body for _, body in duplicates])
        except SemanticUnavailable:
            scores = []
        for (item, _), score in zip(duplicates, scores):
            if score >= _SEMANTIC_DUPLICATE_SIMILARITY:
                item["semantic_hint"] = "possible_duplicate"
                item["semantic_similarity"] = round(float(score), 4)

    for anchor_remainder, pairs in conflicts.items():
        try:
            scores = index.similarities(
                anchor_remainder, [remainder for _, remainder in pairs]
            )
        except SemanticUnavailable:
            continue
        for (item, _), score in zip(pairs, scores):
            if score >= _SEMANTIC_CONFLICT_SIMILARITY:
                item["semantic_hint"] = "possible_conflict"
                item["semantic_similarity"] = round(float(score), 4)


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
        "semantic_hint": None,
        "semantic_similarity": None,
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


def evolution(
    connection: sqlite3.Connection,
    memory_id: str,
    query: EvolutionRequest,
    semantic_index: SemanticIndex | None = None,
) -> dict[str, Any]:
    anchor = connection.execute(
        "SELECT e.title, e.tags, e.event_date, substr(e.body,1,4097) AS body, "
        "t.memory_type FROM entries e LEFT JOIN memory_types t ON t.entry_id=e.id "
        "WHERE e.id=?",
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
    page_rows = rows[:query.limit]
    results = [_item(connection, memory_id, anchor, base, row) for row in page_rows]
    _apply_semantic_hints(
        base,
        anchor["memory_type"],
        list(zip(results, page_rows)),
        _semantic_index if semantic_index is None else semantic_index,
    )
    return {
        "title": anchor["title"], "tags": tags, "event_date": anchor["event_date"],
        "excerpt": anchor["body"][:240],
        "results": results,
        "next_offset": query.offset + query.limit if len(rows) > query.limit else None,
    }
