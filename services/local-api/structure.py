"""Preview and generate one structured extraction over a single entry excerpt.

The preview reads one non-private visible entry, keeps only its title and the
first fixed-length excerpt, and caches exactly what a later request may send.
Generation consumes that one-time ticket, revalidates the configured profile
and the source under the workspace lock, reserves the shared budget and only
then dispatches.

The provider response is untrusted text: it must be one literal JSON object
with only ``people``, ``events``, ``places`` and ``tasks``, every list bounded
and every item non-empty.  The extraction is returned to the caller and is
never written to the business database.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import EVENT_DATE_PATTERN, VISIBLE_ENTRY, Workspace, read_connection
from model_settings import ModelSettings, select_profile
from privacy import entry_privacy
from redaction import redact_text
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    load_deepseek,
    structure_extract,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

EXCERPT_LIMIT = 4_000
MAX_PEOPLE = 10
MAX_EVENTS = 10
MAX_PLACES = 5
MAX_TASKS = 5
MAX_ITEM_CHARACTERS = 120
PREVIEW_CACHE_LIMIT = 32
PREVIEW_TTL_SECONDS = 300.0
EXTRACTION_KINDS = frozenset({"note", "journal"})


@dataclass(frozen=True)
class _ExtractionPreview:
    preview_id: str
    entry_id: str
    version: int
    updated_at: str
    title: str
    excerpt: str
    fingerprint: str
    created_at: float
    profile_id: str | None
    redact: bool


class _ExtractionPreviewCache:
    """A per-router bounded cache with a fixed, one-time preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _ExtractionPreview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _ExtractionPreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def peek(self, preview_id: str) -> _ExtractionPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.get(preview_id)

    def pop(self, preview_id: str) -> _ExtractionPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


class StructurePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr = Field(max_length=36)
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    redact: StrictBool = True


class StructureGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr


class _InvalidResponse(Exception):
    """Internal signal for a response that is not the accepted literal shape."""


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _load_profile(load_cloud: Any, model_settings: ModelSettings | None,
                  profile_id: str | None) -> DeepSeekProfile:
    try:
        return select_profile(model_settings, "extraction", profile_id, load_cloud)
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


def _try_load_profile(load_cloud: Any, model_settings: ModelSettings | None,
                      profile_id: str | None) -> DeepSeekProfile | None:
    try:
        return select_profile(model_settings, "extraction", profile_id, load_cloud)
    except DeepSeekConfigError:
        return None


def _read_source(
    workspace: Workspace, entry_id: str
) -> tuple[dict[str, Any], bool]:
    """Return the snapshot and whether the entry is private."""

    with read_connection(workspace) as connection:
        row = connection.execute(
            "SELECT id, kind, title, body, version, is_private, updated_at "
            "FROM entries WHERE id = ? AND " + VISIBLE_ENTRY,
            (entry_id,),
        ).fetchone()
        if row is None or row["kind"] not in EXTRACTION_KINDS:
            _fail(404, "EXTRACTION_SOURCE_UNAVAILABLE")
        private = entry_privacy(connection, entry_id, bool(row["is_private"])) != "normal"
    body = str(row["body"])
    excerpt = body[:EXCERPT_LIMIT]
    return {
        "entry_id": str(row["id"]),
        "version": int(row["version"]),
        "updated_at": str(row["updated_at"]),
        "title": str(row["title"]),
        "excerpt": excerpt,
    }, private


def _display(preview: _ExtractionPreview) -> dict[str, Any]:
    return {
        "entry_id": preview.entry_id,
        "version": preview.version,
        "title": redact_text(preview.title, preview.redact),
        "excerpt": redact_text(preview.excerpt, preview.redact),
    }


def _check_source(workspace: Workspace, preview: _ExtractionPreview) -> dict[str, Any]:
    snapshot, private = _read_source(workspace, preview.entry_id)
    if private:
        _fail(403, "EXTRACTION_SOURCE_PRIVATE")
    if (
        snapshot["version"] != preview.version
        or snapshot["updated_at"] != preview.updated_at
        or snapshot["title"] != preview.title
        or snapshot["excerpt"] != preview.excerpt
    ):
        _fail(409, "EXTRACTION_SOURCE_CHANGED")
    return snapshot


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidResponse()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidResponse()


def _text_item(value: Any) -> str:
    if not isinstance(value, str):
        raise _InvalidResponse()
    text = value.strip()
    if not text or len(text) > MAX_ITEM_CHARACTERS:
        raise _InvalidResponse()
    return text


def _text_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise _InvalidResponse()
    return [_text_item(item) for item in value]


def _task_list(value: Any, limit: int) -> list[str]:
    """Tasks are usually strings, but a model may return event-shaped items."""

    if not isinstance(value, list) or len(value) > limit:
        raise _InvalidResponse()
    tasks: list[str] = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("text")
        tasks.append(_text_item(item))
    return tasks


def _events(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list) or len(value) > MAX_EVENTS:
        raise _InvalidResponse()
    events: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or "text" not in item:
            raise _InvalidResponse()
        day = item.get("date") or ""
        if not isinstance(day, str):
            raise _InvalidResponse()
        if day:
            if EVENT_DATE_PATTERN.fullmatch(day) is None:
                raise _InvalidResponse()
            try:
                date.fromisoformat(day)
            except ValueError:
                raise _InvalidResponse() from None
        events.append({"date": day, "text": _text_item(item["text"])})
    return events


def _parse_extraction(text: Any) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "EXTRACTION_INVALID_RESPONSE")
    # A real model occasionally wraps the object in a Markdown fence even when
    # asked not to; strip a single outer fence before parsing.
    cleaned = text.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 3:
            cleaned = "\n".join(lines[1:-1])
    try:
        document = json.loads(
            cleaned,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError):
        # A model can wrap the object in prose despite the instructions; retry
        # with the outermost brace span before rejecting the answer.
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            _fail(409, "EXTRACTION_INVALID_RESPONSE")
        try:
            document = json.loads(
                cleaned[start : end + 1],
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except (_InvalidResponse, ValueError, RecursionError):
            _fail(409, "EXTRACTION_INVALID_RESPONSE")
    if not isinstance(document, dict):
        _fail(409, "EXTRACTION_INVALID_RESPONSE")
    if set(document) != {"people", "events", "places", "tasks"}:
        _fail(409, "EXTRACTION_INVALID_RESPONSE")
    try:
        return {
            "people": _text_list(document["people"], MAX_PEOPLE),
            "events": _events(document["events"]),
            "places": _text_list(document["places"], MAX_PLACES),
            "tasks": _task_list(document["tasks"], MAX_TASKS),
        }
    except _InvalidResponse:
        _fail(409, "EXTRACTION_INVALID_RESPONSE")


def create_structure_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = structure_extract,
) -> APIRouter:
    """Create the fixed structured-extraction routes for one workspace."""

    router = APIRouter(prefix="/automatic-organization")
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    cloud_store: SummaryUsageStore = open_cloud_ledger(ledger_dir)
    previews = _ExtractionPreviewCache()

    def preview_usage() -> dict[str, Any] | None:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            return None

    @router.post("/extraction/preview")
    def extraction_preview(payload: StructurePreviewRequest) -> dict[str, Any]:
        snapshot, private = _read_source(workspace, payload.entry_id)
        if private:
            _fail(403, "EXTRACTION_SOURCE_PRIVATE")
        if not snapshot["excerpt"].strip():
            _fail(422, "EXTRACTION_SOURCE_EMPTY")
        usage_snapshot = preview_usage()
        profile = _try_load_profile(load_cloud, model_settings, payload.profile_id)

        preview_id: str | None = None
        # Local content stays visible when the cloud is not configured or the
        # ledger cannot be read; only an issuable preview is cached.
        preview = _ExtractionPreview(
            preview_id=str(uuid.uuid4()),
            entry_id=snapshot["entry_id"],
            version=snapshot["version"],
            updated_at=snapshot["updated_at"],
            title=snapshot["title"],
            excerpt=snapshot["excerpt"],
            fingerprint=profile.fingerprint if profile is not None else "",
            created_at=time.monotonic(),
            profile_id=payload.profile_id,
            redact=payload.redact,
        )
        if profile is not None and usage_snapshot is not None:
            previews.add(preview)
            preview_id = preview.preview_id

        return {
            "preview_id": preview_id,
            **_display(preview),
            "provider": profile.provider if profile else SUMMARY_CLOUD_PROVIDER,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "endpoint": profile.url if profile else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": (
                profile.reservation if profile else RESERVATION_MICROUSD
            ),
            "usage": usage_snapshot,
            "configured": profile is not None,
        }

    @router.post("/extraction/generate")
    def extraction_generate(payload: StructureGenerateRequest) -> dict[str, Any]:
        # Preflight failures keep the preview alive so the user can fix a
        # rotated fingerprint without re-confirming.
        preview = previews.peek(payload.preview_id)
        if preview is None:
            _fail(410, "EXTRACTION_PREVIEW_EXPIRED")

        def check() -> DeepSeekProfile:
            profile = _load_profile(load_cloud, model_settings, preview.profile_id)
            if profile.fingerprint != preview.fingerprint:
                _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
            _check_source(workspace, preview)
            return profile

        check()
        if previews.pop(payload.preview_id) is None:
            _fail(410, "EXTRACTION_PREVIEW_EXPIRED")

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            return generate_cloud(
                profile,
                redact_text(preview.title, preview.redact),
                redact_text(preview.excerpt, preview.redact),
                send_guard=send_guard,
            )

        result, usage_snapshot = run_cloud_request(
            workspace,
            cloud_store,
            preview.preview_id,
            check,
            invoke,
            workflow="extraction",
            source_ids=(preview.entry_id,),
        )

        # The charge is already settled.  A source that changed while the
        # provider was answering must not be shown, but it is not refunded.
        with workspace.lock:
            _check_source(workspace, preview)

        raw = getattr(result, "text", None)
        if os.environ.get("ZHJI_DEBUG_RAW"):
            try:
                Path(workspace.data_dir, "extraction_debug.txt").write_text(
                    repr(raw), encoding="utf-8"
                )
            except OSError:
                pass
        extraction = _parse_extraction(raw)
        return {
            **extraction,
            "title": redact_text(preview.title, preview.redact),
            "version": preview.version,
            "usage": usage_snapshot,
        }

    return router
