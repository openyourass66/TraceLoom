"""Offline simulated summary previews, generation, and hard budget checks.

This module never contacts a network service and never accepts credentials.
The "provider" is a deterministic local rehearsal that receives the exact
title and excerpt shown in a preview, returns at most 400 characters taken from
that excerpt, and settles the reserved drill points.  Real entry text stays in
the workspace database; only request IDs, months, integer points, and statuses
are written to the separate summary usage ledger.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from entries import VISIBLE_ENTRY, Workspace, read_connection
from relationships import UUID_PATTERN
from summary_usage import (
    MONTHLY_LIMIT_MAX,
    SummaryBudgetExceeded,
    SummaryReservationConflict,
    SummaryReservationStateError,
    SummaryUsageError,
    SummaryUsageStore,
    SummaryUsageUnavailable,
)

SUMMARY_PROVIDER = "知迹模拟服务"
SUMMARY_MODEL = "本地摘要演练"
SUMMARY_ENTRY_KINDS = ("note", "journal")
SUMMARY_EXCERPT_MAX_LENGTH = 4_000
SUMMARY_OUTPUT_MAX_LENGTH = 400
SUMMARY_ESTIMATE_UNIT = 1_024
PREVIEW_CACHE_LIMIT = 128
PREVIEW_TTL_SECONDS = 300.0

GenerateCallable = Callable[[str, str], str]


@dataclass(frozen=True)
class _Preview:
    preview_id: str
    entry_id: str
    version: int
    title: str
    excerpt: str
    estimated_points: int
    created_at: float


class _PreviewCache:
    """A per-router bounded cache with a fixed preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _Preview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _Preview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def take(self, preview_id: str) -> _Preview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


class SummaryStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SummaryBudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_limit: StrictInt = Field(ge=0, le=MONTHLY_LIMIT_MAX)


class SummaryPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr
    version: StrictInt = Field(ge=1)

    @field_validator("entry_id")
    @classmethod
    def _validate_entry_id(cls, value: str) -> str:
        return _clean_uuid(value)


class SummaryGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr

    @field_validator("preview_id")
    @classmethod
    def _validate_preview_id(cls, value: str) -> str:
        return _clean_uuid(value)


def _clean_uuid(value: str) -> str:
    if UUID_PATTERN.fullmatch(value) is None:
        raise ValueError("must be a canonical UUID")
    return value


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def estimate_points(title: str, excerpt: str) -> int:
    """Return the integer drill-point ceiling shown in a preview."""

    return 1 + (len(title) + len(excerpt) + SUMMARY_ESTIMATE_UNIT - 1) // (
        SUMMARY_ESTIMATE_UNIT
    )


def simulate_summary(title: str, excerpt: str) -> str:
    """Return an offline, deterministic piece taken only from the excerpt."""

    del title
    return excerpt.strip()[:SUMMARY_OUTPUT_MAX_LENGTH]


def _source_payload(
    entry_id: str, version: int, title: str, excerpt: str
) -> dict[str, Any]:
    return {
        "entry_id": entry_id,
        "version": version,
        "title": title,
        "excerpt": excerpt,
        "start": 0,
        "end": len(excerpt),
        "current_version": version,
        "status": "current",
    }


def _read_source_row(connection: sqlite3.Connection, entry_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT id, kind, title, body, version, is_private, deleted_at "
        "FROM entries WHERE id = ? AND " + VISIBLE_ENTRY,
        (entry_id,),
    ).fetchone()
    if (
        row is None
        or row["kind"] not in SUMMARY_ENTRY_KINDS
        or row["deleted_at"] is not None
    ):
        _fail(404, "SUMMARY_SOURCE_UNAVAILABLE")
    if bool(row["is_private"]):
        _fail(403, "SUMMARY_SOURCE_PRIVATE")
    return row


def _preview_source(row: sqlite3.Row, requested_version: int) -> dict[str, Any]:
    version = int(row["version"])
    if version != requested_version:
        _fail(409, "SUMMARY_SOURCE_CHANGED")
    body = str(row["body"])
    excerpt = body[:SUMMARY_EXCERPT_MAX_LENGTH]
    if not excerpt.strip():
        _fail(422, "SUMMARY_SOURCE_EMPTY")
    return _source_payload(
        str(row["id"]), version, str(row["title"]), excerpt
    )


def create_summary_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    generate: GenerateCallable = simulate_summary,
) -> APIRouter:
    """Create the fixed summary routes for one workspace and one ledger."""

    router = APIRouter()
    usage_store = SummaryUsageStore(
        Path(usage_dir) if usage_dir is not None else workspace.data_dir
    )
    previews = _PreviewCache()

    def current_usage() -> dict[str, Any]:
        try:
            return usage_store.get_usage()
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")

    @router.post("/summary/status")
    def summary_status(
        _payload: SummaryStatusRequest | None = None,
    ) -> dict[str, Any]:
        return current_usage()

    @router.post("/summary/budget")
    def summary_budget(payload: SummaryBudgetRequest) -> dict[str, Any]:
        try:
            return usage_store.set_monthly_limit(payload.monthly_limit)
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")

    @router.post("/summary/preview")
    def summary_preview(payload: SummaryPreviewRequest) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            row = _read_source_row(connection, payload.entry_id)
            source = _preview_source(row, payload.version)
        points = estimate_points(source["title"], source["excerpt"])
        usage = current_usage()
        preview = _Preview(
            preview_id=str(uuid.uuid4()),
            entry_id=source["entry_id"],
            version=source["version"],
            title=source["title"],
            excerpt=source["excerpt"],
            estimated_points=points,
            created_at=time.monotonic(),
        )
        previews.add(preview)
        return {
            "preview_id": preview.preview_id,
            "provider": SUMMARY_PROVIDER,
            "model": SUMMARY_MODEL,
            "source": source,
            "estimated_points": points,
            "usage": usage,
        }

    @router.post("/summary/generate")
    def summary_generate(payload: SummaryGenerateRequest) -> dict[str, Any]:
        preview = previews.take(payload.preview_id)
        if preview is None:
            _fail(410, "SUMMARY_PREVIEW_EXPIRED")

        # Entry writes share this lock, including updates to source privacy.
        with workspace.lock:
            with read_connection(workspace) as connection:
                row = _read_source_row(connection, preview.entry_id)
                source = _preview_source(row, preview.version)
            if source["title"] != preview.title or source["excerpt"] != preview.excerpt:
                _fail(409, "SUMMARY_SOURCE_CHANGED")

            try:
                usage_store.reserve(preview.preview_id, preview.estimated_points)
            except SummaryBudgetExceeded:
                _fail(409, "SUMMARY_BUDGET_EXCEEDED")
            except SummaryReservationConflict:
                _fail(409, "SUMMARY_BUSY")
            except SummaryUsageUnavailable:
                _fail(409, "SUMMARY_USAGE_UNAVAILABLE")

            try:
                text = generate(preview.title, preview.excerpt)
                if not isinstance(text, str) or not text.strip() or len(text) > SUMMARY_OUTPUT_MAX_LENGTH:
                    raise ValueError("invalid simulated output")
            except TimeoutError:
                try:
                    usage_store.mark_uncertain(preview.preview_id)
                except SummaryUsageError:
                    # A committed reservation also counts against the budget.
                    pass
                _fail(409, "SUMMARY_UNCERTAIN")
            except Exception:
                try:
                    usage_store.release(preview.preview_id)
                except SummaryUsageError:
                    _fail(409, "SUMMARY_UNCERTAIN")
                _fail(409, "SUMMARY_FAILED")

            try:
                usage = usage_store.settle(preview.preview_id, preview.estimated_points)
            except (SummaryUsageUnavailable, SummaryReservationStateError):
                _fail(409, "SUMMARY_UNCERTAIN")

        return {"text": text, "source": source, "usage": usage}

    return router
