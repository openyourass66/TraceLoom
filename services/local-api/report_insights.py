"""Preview and generate one audited AI review insight over ready summaries.

The preview reads the same ready, non-private organization results the local
report shows and never reads entry bodies.  It caches the exact summaries it
may send together with the current profile fingerprint.  Generation consumes
that one-time ticket, revalidates every source under the workspace lock,
reserves the shared budget and only then dispatches.

The provider response is untrusted text: it must be one literal JSON object
with only the fixed fields, and every insight, change and open loop must cite
a source that was actually sent.  Insights are returned to the caller and are
never written to the business database.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
    model_validator,
)

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import EVENT_DATE_PATTERN, Workspace, read_connection
from model_settings import ModelSettings, select_profile
from redaction import redact_text
from reports import MAX_QUERY_LENGTH, ReportRequest, load_candidates
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    load_deepseek,
    review_insights,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

MAX_SOURCES = 40
MAX_LIST_ITEMS = 4
MAX_THEMES = 5
MAX_FOCUS_CHARACTERS = 200
MAX_LINE_CHARACTERS = 120
PREVIEW_CACHE_LIMIT = 32
PREVIEW_TTL_SECONDS = 300.0
CITATION_PATTERN = re.compile(r"\[(\d{1,3})\]")
SECTIONS = ("insights", "changes", "open_loops")


@dataclass(frozen=True)
class _InsightPreview:
    preview_id: str
    payload: ReportRequest
    sources: tuple[dict[str, Any], ...]
    total: int
    fingerprint: str
    created_at: float
    profile_id: str | None
    redact: bool


class _InsightPreviewCache:
    """A per-router bounded cache with a fixed, one-time preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _InsightPreview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _InsightPreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def peek(self, preview_id: str) -> _InsightPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.get(preview_id)

    def pop(self, preview_id: str) -> _InsightPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


class InsightPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date_from: str
    date_to: str
    q: str = Field(default="", max_length=MAX_QUERY_LENGTH)
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    redact: StrictBool = True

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
    def _validate_range(self) -> "InsightPreviewRequest":
        if self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to")
        return self


class InsightGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr


class _InvalidResponse(Exception):
    """Internal signal for a response that is not the accepted literal shape."""


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _load_profile(load_cloud: Any) -> DeepSeekProfile:
    try:
        return load_cloud()
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


def _try_load_profile(load_cloud: Any) -> DeepSeekProfile | None:
    try:
        return load_cloud()
    except DeepSeekConfigError:
        return None


def _report_payload(payload: InsightPreviewRequest) -> ReportRequest:
    return ReportRequest(
        date_from=payload.date_from,
        date_to=payload.date_to,
        q=payload.q,
        action="view",
    )


def _snapshot(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "entry_id": candidate["entry_id"],
        "version": candidate["version"],
        "updated_at": candidate["_updated_at"],
        "day": candidate["day"],
        "title": candidate["title"],
        "summary": candidate["summary"],
        "category": candidate["category"],
        "keywords": list(candidate["keywords"]),
        "tags": list(candidate["tags"]),
    }


def _display_source(preview: _InsightPreview, index: int) -> dict[str, Any]:
    source = preview.sources[index - 1]
    return {
        "number": index,
        "entry_id": source["entry_id"],
        "day": source["day"],
        "title": redact_text(source["title"], preview.redact),
        "summary": redact_text(source["summary"], preview.redact),
        "category": source["category"],
        "keywords": list(source["keywords"]),
        "tags": list(source["tags"]),
    }


def _display_sources(preview: _InsightPreview) -> list[dict[str, Any]]:
    return [
        _display_source(preview, index)
        for index in range(1, len(preview.sources) + 1)
    ]


def _outgoing_sources(preview: _InsightPreview) -> list[dict[str, object]]:
    return [
        {
            "id": index,
            "day": source["day"],
            "title": redact_text(source["title"], preview.redact),
            "summary": redact_text(source["summary"], preview.redact),
            "keywords": list(source["keywords"]),
            "tags": list(source["tags"]),
            "category": source["category"],
        }
        for index, source in enumerate(preview.sources, start=1)
    ]


def _check_sources(workspace: Workspace, preview: _InsightPreview) -> None:
    with read_connection(workspace) as connection:
        current = {
            candidate["entry_id"]: candidate
            for candidate in load_candidates(connection, preview.payload)
        }
    for source in preview.sources:
        row = current.get(source["entry_id"])
        if (
            row is None
            or row["version"] != source["version"]
            or row["_updated_at"] != source["updated_at"]
            or row["title"] != source["title"]
            or row["day"] != source["day"]
        ):
            _fail(409, "REVIEW_INSIGHT_SOURCES_CHANGED")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidResponse()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidResponse()


def _line(
    value: Any, allowed: set[int], *, require_citation: bool
) -> dict[str, Any] | None:
    if not isinstance(value, str):
        raise _InvalidResponse()
    text = value.strip()
    if not text or len(text) > MAX_LINE_CHARACTERS:
        raise _InvalidResponse()
    numbers = [int(number) for number in CITATION_PATTERN.findall(text)]
    if require_citation and not numbers:
        _fail(422, "REVIEW_INSIGHT_CITATION_INVALID")
    for number in numbers:
        if number not in allowed:
            _fail(422, "REVIEW_INSIGHT_CITATION_INVALID")
    cleaned = CITATION_PATTERN.sub("", text).strip()
    if not cleaned:
        raise _InvalidResponse()
    if not require_citation:
        return {"text": cleaned, "sources": []}
    return {"text": cleaned, "sources": sorted(set(numbers))}


def _lines(
    value: Any, allowed: set[int], *, limit: int, require_citation: bool
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > limit:
        raise _InvalidResponse()
    return [
        _line(item, allowed, require_citation=require_citation) for item in value
    ]


def _parse_insights(text: Any, count: int) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    try:
        document = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (_InvalidResponse, ValueError, RecursionError):
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    if not isinstance(document, dict):
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    if set(document) != {"focus", "themes", *SECTIONS}:
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    focus = document["focus"]
    if not isinstance(focus, str) or not focus.strip():
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    cleaned_focus = CITATION_PATTERN.sub("", focus).strip()
    if not cleaned_focus or len(cleaned_focus) > MAX_FOCUS_CHARACTERS:
        _fail(409, "REVIEW_INSIGHT_INVALID_RESPONSE")
    allowed = set(range(1, count + 1))
    themes = [
        item["text"]
        for item in _lines(
            document["themes"], allowed, limit=MAX_THEMES, require_citation=False
        )
    ]
    insights = _lines(
        document["insights"], allowed, limit=MAX_LIST_ITEMS, require_citation=True
    )
    changes = _lines(
        document["changes"], allowed, limit=MAX_LIST_ITEMS, require_citation=True
    )
    open_loops = _lines(
        document["open_loops"], allowed, limit=MAX_LIST_ITEMS, require_citation=True
    )
    return {
        "focus": cleaned_focus,
        "themes": themes,
        "insights": insights,
        "changes": changes,
        "open_loops": open_loops,
    }


def create_report_insights_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = review_insights,
) -> APIRouter:
    """Create the fixed review-insight routes for one workspace and ledger."""

    router = APIRouter(prefix="/automatic-organization")
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    cloud_store: SummaryUsageStore = open_cloud_ledger(ledger_dir)
    previews = _InsightPreviewCache()

    def preview_usage() -> dict[str, Any] | None:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            return None

    @router.post("/report-insights/preview")
    def insight_preview(payload: InsightPreviewRequest) -> dict[str, Any]:
        report = _report_payload(payload)
        with read_connection(workspace) as connection:
            candidates = load_candidates(connection, report)
        sources = tuple(
            _snapshot(candidate) for candidate in candidates[:MAX_SOURCES]
        )
        usage_snapshot = preview_usage()
        profile = _try_load_profile(
            lambda: select_profile(model_settings, "review", payload.profile_id, load_cloud)
        )

        preview_id: str | None = None
        # Local sources stay visible even when the cloud is not configured or
        # the ledger cannot be read; only an issuable preview is cached.
        preview = _InsightPreview(
            preview_id=str(uuid.uuid4()),
            payload=report,
            sources=sources,
            total=len(candidates),
            fingerprint=profile.fingerprint if profile is not None else "",
            created_at=time.monotonic(),
            profile_id=payload.profile_id,
            redact=payload.redact,
        )
        if profile is not None and sources and usage_snapshot is not None:
            previews.add(preview)
            preview_id = preview.preview_id

        return {
            "preview_id": preview_id,
            "date_from": payload.date_from,
            "date_to": payload.date_to,
            "q": payload.q,
            "total": len(candidates),
            "omitted": max(0, len(candidates) - MAX_SOURCES),
            "sources": _display_sources(preview),
            "provider": profile.provider if profile else SUMMARY_CLOUD_PROVIDER,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "endpoint": profile.url if profile else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": (
                profile.reservation if profile else RESERVATION_MICROUSD
            ),
            "usage": usage_snapshot,
            "configured": profile is not None,
        }

    @router.post("/report-insights/generate")
    def insight_generate(payload: InsightGenerateRequest) -> dict[str, Any]:
        # Preflight failures keep the preview alive so the user can fix a
        # rotated fingerprint without re-confirming; only a preview that is
        # about to reach the cloud is consumed.
        preview = previews.peek(payload.preview_id)
        if preview is None:
            _fail(410, "REVIEW_INSIGHT_PREVIEW_EXPIRED")

        def check() -> DeepSeekProfile:
            profile = _load_profile(
                lambda: select_profile(
                    model_settings, "review", preview.profile_id, load_cloud
                )
            )
            if profile.fingerprint != preview.fingerprint:
                _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
            _check_sources(workspace, preview)
            return profile

        # Validate before consuming so a rotated fingerprint or a changed
        # source leaves the preview available for a retry.
        check()
        if previews.pop(payload.preview_id) is None:
            _fail(410, "REVIEW_INSIGHT_PREVIEW_EXPIRED")

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            return generate_cloud(
                profile,
                {"from": preview.payload.date_from, "to": preview.payload.date_to},
                _outgoing_sources(preview),
                send_guard=send_guard,
            )

        result, usage_snapshot = run_cloud_request(
            workspace,
            cloud_store,
            preview.preview_id,
            check,
            invoke,
            workflow="review",
            source_ids=tuple(source["entry_id"] for source in preview.sources),
        )

        # The actual charge is already settled.  A source that changed while
        # the provider was answering must not be shown, but it is not refunded.
        with workspace.lock:
            _check_sources(workspace, preview)

        insights = _parse_insights(getattr(result, "text", None), len(preview.sources))
        return {
            **insights,
            "total": preview.total,
            "omitted": max(0, preview.total - len(preview.sources)),
            "sources": _display_sources(preview),
            "usage": usage_snapshot,
        }

    return router
