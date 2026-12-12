"""Local review reports built from already authorized AI organization results.

Reports never read entry bodies, never call a model, and never return content
from private entries or private results. A saved/ignored decision is bound to
a content fingerprint so any change to the report invalidates it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from entries import EVENT_DATE_PATTERN, Workspace, read_connection, utc_now, write_transaction
from search import _normalize

MAX_ITEMS = 100
MAX_TOPICS = 8
MAX_COMPARISONS = 5
MAX_QUERY_LENGTH = 128
FINGERPRINT_PATTERN = r"^[0-9a-f]{64}$"
REPORT_DATE = "COALESCE(e.event_date, substr(e.created_at, 1, 10))"
ITEM_FIELDS = (
    "entry_id", "version", "title", "day", "summary",
    "category", "keywords", "tags",
)

CANDIDATE_SQL = f"""
    SELECT e.id AS entry_id, e.version, e.title, e.updated_at, e.created_at,
           {REPORT_DATE} AS day, r.result
    FROM automatic_results r
    JOIN entries e ON e.id = r.entry_id
    WHERE r.status = 'ready'
      AND r.result IS NOT NULL AND trim(r.result) <> ''
      AND e.deleted_at IS NULL
      AND e.version = r.source_version
      AND e.is_private = 0
      AND r.is_private = 0
      AND {REPORT_DATE} BETWEEN :date_from AND :date_to
      AND NOT EXISTS (
          SELECT 1 FROM memory_state m
          WHERE m.entry_id = e.id AND m.forgotten_at IS NOT NULL
      )
    ORDER BY {REPORT_DATE} DESC, e.created_at DESC, e.id ASC
"""

ENTITY_NAMES_SQL = """
    SELECT CASE WHEN r.from_kind = 'entry' THEN r.from_id ELSE r.to_id END AS entry_id,
           en.name
    FROM relations r
    JOIN entities en ON en.id = CASE
        WHEN r.from_kind = 'entity' THEN r.from_id ELSE r.to_id
    END
    WHERE r.removed_at IS NULL
      AND r.is_private = 0 AND r.privacy_level = 'normal'
      AND en.archived_at IS NULL
      AND en.is_private = 0 AND en.privacy_level = 'normal'
      AND (
          (r.from_kind = 'entry' AND r.to_kind = 'entity' AND r.from_id IN (SELECT value FROM json_each(:ids)))
          OR
          (r.from_kind = 'entity' AND r.to_kind = 'entry' AND r.to_id IN (SELECT value FROM json_each(:ids)))
      )
"""


class ReportRequest(BaseModel):
    """The fixed request for an automatic-organization review report."""

    model_config = ConfigDict(extra="forbid")

    date_from: str
    date_to: str
    q: str = Field(default="", max_length=MAX_QUERY_LENGTH)
    action: Literal["view", "save", "ignore", "reset"] = "view"
    fingerprint: str | None = Field(default=None, pattern=FINGERPRINT_PATTERN)

    @field_validator("date_from", "date_to")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        if EVENT_DATE_PATTERN.fullmatch(value) is None:
            raise ValueError("date must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("date must be a valid date") from None
        return value

    @field_validator("q")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) > MAX_QUERY_LENGTH:
            raise ValueError("q is too long")
        return cleaned

    @model_validator(mode="after")
    def _validate_range_and_fingerprint(self) -> "ReportRequest":
        if self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        if self.action != "view" and self.fingerprint is None:
            raise ValueError("fingerprint is required for write actions")
        return self


def _labels(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    labels: list[str] = []
    seen: set[str] = set()
    for value in raw:
        if not isinstance(value, str):
            continue
        label = value.strip()
        key = _normalize(label)
        if label and key not in seen:
            seen.add(key)
            labels.append(label)
    return labels


def _candidate(row: sqlite3.Row, entity_names: list[str]) -> dict[str, Any] | None:
    try:
        result = json.loads(row["result"])
    except (TypeError, ValueError):
        return None
    if not isinstance(result, dict):
        return None
    summary = result.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return None
    category = result.get("category")
    if isinstance(category, str):
        category = category.strip() or None
    else:
        category = None
    return {
        "entry_id": row["entry_id"],
        "version": int(row["version"]),
        "title": row["title"],
        "day": row["day"],
        "summary": summary.strip(),
        "category": category,
        "keywords": _labels(result.get("keywords")),
        "tags": _labels(result.get("tags")),
        "_updated_at": row["updated_at"],
        "_result": row["result"],
        "_entity_names": entity_names,
    }


def _entity_names(connection: sqlite3.Connection, entry_ids: list[str]) -> dict[str, list[str]]:
    names: dict[str, list[str]] = {}
    if not entry_ids:
        return names
    rows = connection.execute(ENTITY_NAMES_SQL, {"ids": json.dumps(entry_ids)})
    for row in rows:
        labels = names.setdefault(row["entry_id"], [])
        name = str(row["name"]).strip()
        key = _normalize(name)
        if name and key not in {_normalize(label) for label in labels}:
            labels.append(name)
    return names


def _matches(candidate: dict[str, Any], query: str) -> bool:
    if not query:
        return True
    values = [
        candidate["title"], candidate["summary"], candidate["category"] or "",
        *candidate["keywords"], *candidate["tags"], *candidate["_entity_names"],
    ]
    return any(query in _normalize(value) for value in values if value)


def _item(candidate: dict[str, Any]) -> dict[str, Any]:
    return {key: candidate[key] for key in ITEM_FIELDS}


def _topic_summary(
    candidates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """CANDIDATE_SQL orders newest first, so each day is a contiguous group."""
    groups: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        seen: set[str] = set()
        for label in (*candidate["keywords"], *candidate["tags"]):
            key = _normalize(label)
            if not key or key in seen:
                continue
            seen.add(key)
            group = groups.get(key)
            if group is None:
                groups[key] = {
                    "name": label, "count": 1, "days": 1,
                    "first": candidate, "last": candidate,
                }
            else:
                group["count"] += 1
                if group["first"]["day"] != candidate["day"]:
                    group["days"] += 1
                group["first"] = candidate

    ordered = sorted(groups, key=lambda key: (-groups[key]["count"], key))
    topics = [
        {"name": groups[key]["name"], "count": groups[key]["count"]}
        for key in ordered[:MAX_TOPICS]
    ]
    comparisons = []
    for key in ordered:
        group = groups[key]
        if group["days"] > 1:
            comparisons.append({
                **group, "first": _item(group["first"]), "last": _item(group["last"]),
            })
            if len(comparisons) == MAX_COMPARISONS:
                break
    return topics, comparisons


def _fingerprint(payload: ReportRequest, query: str, candidates: list[dict[str, Any]]) -> str:
    content = {
        "scope": "automatic-organization-reports-v1",
        "date_from": payload.date_from,
        "date_to": payload.date_to,
        "q": query,
        "candidates": [
            {
                "entry_id": candidate["entry_id"],
                "version": candidate["version"],
                "updated_at": candidate["_updated_at"],
                "title": candidate["title"],
                "day": candidate["day"],
                "result": candidate["_result"],
            }
            for candidate in candidates
        ],
    }
    encoded = json.dumps(
        content, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _build(connection: sqlite3.Connection, payload: ReportRequest) -> dict[str, Any]:
    query = _normalize(payload.q)
    rows = connection.execute(
        CANDIDATE_SQL, {"date_from": payload.date_from, "date_to": payload.date_to}
    ).fetchall()
    names = _entity_names(connection, [row["entry_id"] for row in rows]) if query else {}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        candidate = _candidate(row, names.get(row["entry_id"], []))
        if candidate is not None and _matches(candidate, query):
            candidates.append(candidate)
    fingerprint = _fingerprint(payload, query, candidates)
    topics, comparisons = _topic_summary(candidates)
    items = [_item(candidate) for candidate in candidates[:MAX_ITEMS]]
    return {
        "fingerprint": fingerprint,
        "total": len(candidates),
        "topics": topics,
        "comparisons": comparisons,
        "items": items,
    }


def _with_status(report: dict[str, Any], status: str) -> dict[str, Any]:
    return {
        "fingerprint": report["fingerprint"],
        "status": status,
        "total": report["total"],
        "topics": report["topics"],
        "comparisons": report["comparisons"],
        "items": report["items"],
    }


def _decision(connection: sqlite3.Connection, fingerprint: str) -> str:
    row = connection.execute(
        "SELECT status FROM report_decisions WHERE fingerprint = ?", (fingerprint,)
    ).fetchone()
    return row["status"] if row is not None else "new"


def run_report(workspace: Workspace, payload: ReportRequest) -> dict[str, Any]:
    """Build a report or apply a save/ignore/reset decision under the writer lock."""

    if payload.action == "view":
        with read_connection(workspace) as connection:
            report = _build(connection, payload)
            return _with_status(report, _decision(connection, report["fingerprint"]))

    with write_transaction(workspace) as connection:
        report = _build(connection, payload)
        if report["fingerprint"] != payload.fingerprint:
            raise HTTPException(409, "REPORT_STALE")
        if report["total"] == 0:
            raise HTTPException(409, "REPORT_EMPTY")
        if payload.action == "reset":
            connection.execute(
                "DELETE FROM report_decisions WHERE fingerprint = ?",
                (report["fingerprint"],),
            )
            status = "new"
        else:
            status = "saved" if payload.action == "save" else "ignored"
            connection.execute(
                "INSERT INTO report_decisions (fingerprint, status, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(fingerprint) DO UPDATE SET "
                "status = excluded.status, updated_at = excluded.updated_at",
                (report["fingerprint"], status, utc_now()),
            )
        return _with_status(report, status)
