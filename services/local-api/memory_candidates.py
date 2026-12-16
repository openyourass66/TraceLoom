"""Previewed, source-grounded memory candidates.

A preview freezes the exact authorized note or journal excerpt the caller selected
and the current profile fingerprint.  Generating consumes that one-time ticket,
rechecks the source and all forgotten source references before reserving budget
and again after the TLS handshake before any source bytes are sent.  The
provider response is untrusted JSON: exactly one optional candidate is accepted
and no source metadata supplied by the model is used.

Candidate generation records dispatch in the cloud audit. A confirmed candidate is handed to
the ordinary manual memory editor, which owns the existing write, privacy,
revision, lock and forget rules.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
)

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import VISIBLE_ENTRY, Workspace, read_connection
from memories import _load_sources
from model_settings import ModelSettings, select_profile
from privacy import entry_privacy
from redaction import redact_source, redact_text
from relationships import UUID_PATTERN
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    load_deepseek,
    suggest_memory,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

CANDIDATE_ENTRY_KINDS = ("note", "journal")
CANDIDATE_SELECTION_MAX_LENGTH = 2_000
CANDIDATE_TITLE_MAX_LENGTH = 300
CANDIDATE_BODY_MAX_LENGTH = 2_000
CANDIDATE_PREVIEW_CACHE_LIMIT = 128
CANDIDATE_PREVIEW_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class _CandidatePreview:
    preview_id: str
    source: dict[str, Any]
    fingerprint: str
    created_at: float
    allow_private: bool = False
    profile_id: str | None = None
    redact: bool = True


class _CandidatePreviewCache:
    """A per-router bounded cache with a fixed, one-time preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _CandidatePreview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > CANDIDATE_PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _CandidatePreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= CANDIDATE_PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def take(self, preview_id: str) -> _CandidatePreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


class MemoryCandidatePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr
    version: StrictInt = Field(ge=1)
    start: StrictInt
    end: StrictInt
    allow_private: StrictBool = False
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    redact: StrictBool = True

    @field_validator("entry_id")
    @classmethod
    def _validate_entry_id(cls, value: str) -> str:
        if UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value


class MemoryCandidateGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr

    @field_validator("preview_id")
    @classmethod
    def _validate_preview_id(cls, value: str) -> str:
        if UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value


class _InvalidCandidate(Exception):
    """Internal signal for a response that is not the accepted literal shape."""


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _ranges_overlap(
    start: int, end: int, cited_start: int, cited_end: int
) -> bool:
    """Half-open ranges overlap only when their interiors intersect."""

    return max(start, cited_start) < min(end, cited_end)


def _snapshot_sources(raw: Any) -> list[dict[str, Any]]:
    try:
        snapshot = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(snapshot, dict):
        return []
    return _load_sources(snapshot.get("sources"))


def _sources_overlap(
    sources: list[dict[str, Any]],
    entry_id: str,
    version: int,
    start: int,
    end: int,
) -> bool:
    for source in sources:
        if source.get("entry_id") != entry_id:
            continue
        cited_version = source.get("version")
        if not _is_integer(cited_version) or cited_version != version:
            continue
        cited_start = source.get("start")
        cited_end = source.get("end")
        if not _is_integer(cited_start) or not _is_integer(cited_end):
            # Only explicit ranges in the same source version can be compared.
            continue
        if _ranges_overlap(start, end, cited_start, cited_end):
            return True
    return False


def _forgotten_overlap(
    connection: Any,
    entry_id: str,
    version: int,
    start: int,
    end: int,
) -> bool:
    """Check current and historical sources of forgotten memories.

    ``memory_source_history`` is the reverse index.  Current ``memory_state``
    sources cover the latest selection, while every ``memory_revisions``
    snapshot preserves selections that were later removed from the memory.
    """

    current_rows = connection.execute(
        "SELECT m.sources FROM memory_state m "
        "JOIN memory_source_history h ON h.memory_id = m.entry_id "
        "WHERE m.forgotten_at IS NOT NULL AND h.source_id = ?",
        (entry_id,),
    ).fetchall()
    for row in current_rows:
        if _sources_overlap(
            _load_sources(row["sources"]), entry_id, version, start, end
        ):
            return True

    revision_rows = connection.execute(
        "SELECT r.snapshot FROM memory_revisions r "
        "JOIN memory_state m ON m.entry_id = r.memory_id "
        "JOIN memory_source_history h ON h.memory_id = r.memory_id "
        "WHERE m.forgotten_at IS NOT NULL AND h.source_id = ?",
        (entry_id,),
    ).fetchall()
    for row in revision_rows:
        if _sources_overlap(
            _snapshot_sources(row["snapshot"]), entry_id, version, start, end
        ):
            return True
    return False


def _read_candidate_source(
    connection: Any,
    entry_id: str,
    version: int,
    start: int,
    end: int,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Validate an authorized active range and return its exact snapshot."""

    row = connection.execute(
        "SELECT id, kind, title, body, version, is_private, deleted_at "
        "FROM entries WHERE id = ? AND " + VISIBLE_ENTRY,
        (entry_id,),
    ).fetchone()
    if (
        row is None
        or row["deleted_at"] is not None
        or row["kind"] not in CANDIDATE_ENTRY_KINDS
    ):
        _fail(404, "CANDIDATE_SOURCE_UNAVAILABLE")
    level = entry_privacy(connection, entry_id, bool(row["is_private"]))
    if level != "normal" and not (allow_private and level == "private"):
        _fail(403, "CANDIDATE_SOURCE_PRIVATE")
    if int(row["version"]) != version:
        _fail(409, "CANDIDATE_SOURCE_CHANGED")

    body = str(row["body"])
    if not 0 <= start < end <= len(body):
        _fail(422, "CANDIDATE_INVALID_RANGE")
    if end - start > CANDIDATE_SELECTION_MAX_LENGTH:
        _fail(422, "CANDIDATE_INVALID_RANGE")
    excerpt = body[start:end]
    if not excerpt.strip():
        _fail(422, "CANDIDATE_INVALID_RANGE")

    if _forgotten_overlap(connection, entry_id, version, start, end):
        _fail(409, "CANDIDATE_FORGOTTEN")

    return {
        "entry_id": str(row["id"]),
        "version": int(row["version"]),
        "start": start,
        "end": end,
        "excerpt": excerpt,
        "title": str(row["title"]),
        "current_version": int(row["version"]),
        "status": "current",
    }


def _read_checked_source(
    workspace: Workspace, entry_id: str, version: int, start: int, end: int, allow_private: bool = False,
) -> dict[str, Any]:
    with read_connection(workspace) as connection:
        return _read_candidate_source(connection, entry_id, version, start, end, allow_private)


def _verify_source(
    workspace: Workspace, snapshot: dict[str, Any], allow_private: bool,
) -> None:
    current = _read_checked_source(
        workspace,
        str(snapshot["entry_id"]),
        int(snapshot["version"]),
        int(snapshot["start"]),
        int(snapshot["end"]),
        allow_private,
    )
    if current != snapshot:
        _fail(409, "CANDIDATE_SOURCE_CHANGED")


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


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidCandidate()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidCandidate()


def _parse_candidate(text: Any) -> dict[str, str] | None:
    """Accept only one literal candidate object and clean its whitespace."""

    if not isinstance(text, str) or not text.strip():
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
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
    except (_InvalidCandidate, ValueError, RecursionError):
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    if not isinstance(document, dict) or set(document) != {"candidate"}:
        _fail(409, "CANDIDATE_INVALID_RESPONSE")

    candidate = document["candidate"]
    if candidate is None:
        return None
    if not isinstance(candidate, dict) or set(candidate) != {"title", "body"}:
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    title = candidate["title"]
    body = candidate["body"]
    if not isinstance(title, str) or not isinstance(body, str):
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    title = title.strip()
    body = body.strip()
    if not title or not body:
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    if (
        len(title) > CANDIDATE_TITLE_MAX_LENGTH
        or len(body) > CANDIDATE_BODY_MAX_LENGTH
    ):
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    try:
        title.encode("utf-8")
        body.encode("utf-8")
    except UnicodeEncodeError:
        _fail(409, "CANDIDATE_INVALID_RESPONSE")
    return {"title": title, "body": body}


def create_memory_candidates_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = suggest_memory,
) -> APIRouter:
    """Create the fixed memory-candidate routes for one workspace."""

    from memory_reviews import review_router

    router = APIRouter()
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    cloud_store: SummaryUsageStore = open_cloud_ledger(ledger_dir)
    previews = _CandidatePreviewCache()

    def usage() -> dict[str, Any]:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")

    @router.post("/memory-candidates/preview")
    def memory_candidate_preview(
        payload: MemoryCandidatePreviewRequest,
    ) -> dict[str, Any]:
        source = _read_checked_source(
            workspace,
            payload.entry_id,
            payload.version,
            payload.start,
            payload.end,
            payload.allow_private,
        )
        usage_snapshot = usage()
        outbound = redact_source(source, payload.redact)
        profile = _try_load_profile(lambda: select_profile(model_settings, "memory_candidate", payload.profile_id, load_cloud))

        preview_id: str | None = None
        if profile is not None:
            preview = _CandidatePreview(
                preview_id=str(uuid.uuid4()),
                source=dict(source),
                fingerprint=profile.fingerprint,
                created_at=time.monotonic(),
                allow_private=payload.allow_private,
                profile_id=payload.profile_id,
                redact=payload.redact,
            )
            previews.add(preview)
            preview_id = preview.preview_id

        return {
            "preview_id": preview_id,
            "source": source,
            "outbound": outbound,
            "provider": profile.provider if profile else SUMMARY_CLOUD_PROVIDER,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "endpoint": profile.url if profile else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": profile.reservation if profile else RESERVATION_MICROUSD,
            "configured": profile is not None,
            "usage": usage_snapshot,
        }

    @router.post("/memory-candidates/generate")
    def memory_candidate_generate(
        payload: MemoryCandidateGenerateRequest,
    ) -> dict[str, Any]:
        preview = previews.take(payload.preview_id)
        if preview is None:
            _fail(410, "CANDIDATE_PREVIEW_EXPIRED")

        def check() -> DeepSeekProfile:
            profile = _load_profile(lambda: select_profile(model_settings, "memory_candidate", preview.profile_id, load_cloud))
            if profile.fingerprint != preview.fingerprint:
                _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
            _verify_source(workspace, preview.source, preview.allow_private)
            return profile

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            return generate_cloud(
                profile,
                redact_text(preview.source["title"], preview.redact),
                redact_text(preview.source["excerpt"], preview.redact),
                send_guard=send_guard,
            )

        result, usage_snapshot = run_cloud_request(
            workspace, cloud_store, preview.preview_id, check, invoke,
            workflow="memory_candidate", source_ids=(preview.source["entry_id"],),
        )

        # The charge is settled.  A source or forgotten reference that changed
        # during the call must not be shown, but it is not refunded.
        with workspace.lock:
            _verify_source(workspace, preview.source, preview.allow_private)

        candidate = _parse_candidate(result.text)
        return {
            "candidate": candidate,
            "source": dict(preview.source),
            "usage": usage_snapshot,
        }

    @router.post("/memory-candidates/cancel")
    def memory_candidate_cancel(payload: MemoryCandidateGenerateRequest) -> dict[str, bool]:
        return {"canceled": previews.take(payload.preview_id) is not None}

    router.include_router(review_router(workspace))
    return router
