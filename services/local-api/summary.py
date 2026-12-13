"""Summary previews, hard budget checks, and two isolated providers.

The default "simulation" mode is a deterministic offline rehearsal: it receives
the exact title and excerpt shown in a preview, returns at most 400 characters
taken from that excerpt, and settles integer drill points.  The "deepseek" mode
reads its profile from the local CC Switch database, prices and settles integer
micro-US-dollars, and only ever calls the fixed HTTPS Responses endpoint.

Preview fingerprints stay in this process memory and are never returned to a
caller.  Entry text remains in the workspace database; the two summary ledgers
store only request IDs, months, integer billing units, and statuses.  Successful
normal cloud summary text is reused from a small bounded process-memory cache
keyed by source version, profile fingerprint, and content digest; it is never
persisted, and private or simulated results are never cached.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, NoReturn, Protocol

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from cloud_workflow import (
    SUMMARY_CLOUD_LIMIT_SCALE,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import VISIBLE_ENTRY, Workspace, read_connection
from model_settings import ModelSettings, select_profile
from privacy import entry_privacy
from redaction import redact_source, redact_text
from relationships import UUID_PATTERN
from summary_deepseek import (
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    load_deepseek,
    summarize,
)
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
CLOUD_SUMMARY_CACHE_LIMIT = 64
CLOUD_SUMMARY_CACHE_TTL_SECONDS = 1_800.0

SUMMARY_BUDGET_MAX_MICROUSD = 10_000_000_000
SUMMARY_CLOUD_OUTPUT_MAX_LENGTH = 4_000
SUMMARY_USAGE_FIELDS = ("month", "monthly_limit", "spent", "reserved", "available")

SummaryMode = Literal["simulation", "deepseek"]
GenerateCallable = Callable[[str, str], str]
LoadCloudCallable = Callable[[], DeepSeekProfile]
class GenerateCloudCallable(Protocol):
    def __call__(
        self, profile: DeepSeekProfile, title: str, excerpt: str, *, send_guard: SendGuard
    ) -> DeepSeekResult: ...


@dataclass(frozen=True)
class _Preview:
    preview_id: str
    entry_id: str
    version: int
    title: str
    excerpt: str
    estimated_points: int
    created_at: float
    mode: SummaryMode = "simulation"
    fingerprint: str | None = None
    allow_private: bool = False
    profile_id: str | None = None
    redact: bool = True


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


_SummaryCacheKey = tuple[str, str, int, str | None, str | None, str]


def _summary_cache_key(
    workflow: str,
    entry_id: str,
    version: int,
    profile_id: str | None,
    fingerprint: str | None,
    title: str,
    excerpt: str,
) -> _SummaryCacheKey:
    """Key a reusable cloud summary by every input that can change its text."""

    digest = hashlib.sha256()
    digest.update(b"zhiji-summary-cache\x00")
    for part in (title, excerpt):
        encoded = part.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return (
        workflow,
        entry_id,
        version,
        profile_id,
        fingerprint,
        digest.hexdigest(),
    )


@dataclass(frozen=True)
class _CachedSummary:
    text: str
    created_at: float


class _SummaryCache:
    """A bounded, thread-safe, process-local cache for public cloud summaries."""

    def __init__(self) -> None:
        self._items: dict[_SummaryCacheKey, _CachedSummary] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            key
            for key, item in self._items.items()
            if now - item.created_at >= CLOUD_SUMMARY_CACHE_TTL_SECONDS
        ]
        for key in expired:
            self._items.pop(key, None)

    def get(self, key: _SummaryCacheKey) -> str | None:
        with self._lock:
            self._purge(time.monotonic())
            item = self._items.get(key)
            return item.text if item is not None else None

    def put(self, key: _SummaryCacheKey, text: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._purge(now)
            self._items.pop(key, None)
            while len(self._items) >= CLOUD_SUMMARY_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[key] = _CachedSummary(text, now)


class SummaryStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: SummaryMode = "simulation"


class SummaryBudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_limit: StrictInt = Field(ge=0, le=SUMMARY_BUDGET_MAX_MICROUSD)
    daily_limit: StrictInt | None = Field(
        default=None, ge=0, le=SUMMARY_BUDGET_MAX_MICROUSD
    )
    mode: SummaryMode = "simulation"


class SummaryPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr
    version: StrictInt = Field(ge=1)
    mode: SummaryMode = "simulation"
    allow_private: StrictBool = False
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    redact: StrictBool = True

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


def _read_source_row(
    connection: sqlite3.Connection, entry_id: str, mode: SummaryMode, allow_private: bool,
) -> sqlite3.Row:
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
    level = entry_privacy(connection, entry_id, bool(row["is_private"]))
    if level != "normal" and not (allow_private and (mode == "simulation" or level == "private")):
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


def _read_checked_source(
    workspace: Workspace, entry_id: str, version: int,
    mode: SummaryMode = "simulation", allow_private: bool = False,
) -> dict[str, Any]:
    with read_connection(workspace) as connection:
        row = _read_source_row(connection, entry_id, mode, allow_private)
        return _preview_source(row, version)


def create_summary_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    generate: GenerateCallable = simulate_summary,
    load_cloud: LoadCloudCallable = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: GenerateCloudCallable = summarize,
) -> APIRouter:
    """Create the fixed summary routes for one workspace and two ledgers."""

    router = APIRouter()
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    usage_store = SummaryUsageStore(ledger_dir)
    cloud_store = open_cloud_ledger(ledger_dir)
    previews = _PreviewCache()
    cloud_summaries = _SummaryCache()

    def usage_for(mode: SummaryMode, *, breakdown: bool = False) -> dict[str, Any]:
        store = cloud_store if mode == "deepseek" else usage_store
        try:
            usage = store.get_usage()
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        if mode == "deepseek" and breakdown:
            return {"mode": mode, **usage}
        return {
            "mode": mode,
            **{key: usage[key] for key in SUMMARY_USAGE_FIELDS},
        }

    def load_cloud_profile(profile_id: str | None) -> DeepSeekProfile:
        try:
            return select_profile(model_settings, "summary", profile_id, load_cloud)
        except DeepSeekConfigError:
            _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")

    def generate_simulation(preview: _Preview) -> dict[str, Any]:
        # Entry writes share this lock, including updates to source privacy.
        with workspace.lock:
            source = _read_checked_source(workspace, preview.entry_id, preview.version, preview.mode, preview.allow_private)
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
                if (
                    not isinstance(text, str)
                    or not text.strip()
                    or len(text) > SUMMARY_OUTPUT_MAX_LENGTH
                ):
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
                usage = usage_store.settle(
                    preview.preview_id, preview.estimated_points
                )
            except (SummaryUsageUnavailable, SummaryReservationStateError):
                _fail(409, "SUMMARY_UNCERTAIN")

        return {
            "text": text,
            "source": source,
            "usage": usage,
            "mode": "simulation",
        }

    def checked_profile(preview: _Preview) -> DeepSeekProfile:
        source = _read_checked_source(workspace, preview.entry_id, preview.version, preview.mode, preview.allow_private)
        if source["title"] != preview.title or source["excerpt"] != preview.excerpt:
            _fail(409, "SUMMARY_SOURCE_CHANGED")
        profile = load_cloud_profile(preview.profile_id)
        if profile.fingerprint != preview.fingerprint:
            _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
        return profile

    def generate_deepseek(preview: _Preview) -> dict[str, Any]:
        # Keep the original snapshot for source checks, including when masking is enabled.
        outbound_title = redact_text(preview.title, preview.redact)
        outbound_excerpt = redact_text(preview.excerpt, preview.redact)

        def check() -> DeepSeekProfile:
            return checked_profile(preview)

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            return generate_cloud(
                profile, outbound_title, outbound_excerpt, send_guard=send_guard
            )

        result, usage = run_cloud_request(
            workspace, cloud_store, preview.preview_id, check, invoke,
            workflow="summary", source_ids=(preview.entry_id,),
        )

        raw_text = getattr(result, "text", "")
        text = raw_text if isinstance(raw_text, str) else ""
        usable_text = bool(text.strip()) and len(text) <= SUMMARY_CLOUD_OUTPUT_MAX_LENGTH

        # The charge is settled before this recheck; a source change during the
        # call must not refund money the provider already earned.
        with workspace.lock:
            current_source = _read_checked_source(workspace, preview.entry_id, preview.version, preview.mode, preview.allow_private)
            if (
                current_source["title"] != preview.title
                or current_source["excerpt"] != preview.excerpt
            ):
                _fail(409, "SUMMARY_SOURCE_CHANGED")

        if not usable_text:
            _fail(409, "SUMMARY_CLOUD_NO_TEXT")

        if not preview.allow_private:
            cloud_summaries.put(
                _summary_cache_key(
                    "summary",
                    preview.entry_id,
                    preview.version,
                    preview.profile_id,
                    preview.fingerprint,
                    outbound_title,
                    outbound_excerpt,
                ),
                text,
            )

        return {
            "text": text,
            "source": current_source,
            "usage": usage,
            "mode": "deepseek",
            "token_usage": {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cached_input_tokens": result.cached_input_tokens,
            },
        }

    @router.post("/summary/status")
    def summary_status(
        payload: SummaryStatusRequest | None = None,
    ) -> dict[str, Any]:
        mode = payload.mode if payload is not None else "simulation"
        return usage_for(mode, breakdown=True)

    @router.post("/summary/budget")
    def summary_budget(payload: SummaryBudgetRequest) -> dict[str, Any]:
        daily_provided = "daily_limit" in payload.model_fields_set
        if payload.mode == "deepseek":
            if payload.monthly_limit % SUMMARY_CLOUD_LIMIT_SCALE != 0:
                _fail(422, "SUMMARY_BUDGET_INVALID")
            store = cloud_store
        else:
            if payload.monthly_limit > MONTHLY_LIMIT_MAX or daily_provided:
                _fail(422, "SUMMARY_BUDGET_INVALID")
            store = usage_store
        kwargs: dict[str, Any] = {}
        if daily_provided:
            if (
                payload.daily_limit is not None
                and payload.daily_limit % SUMMARY_CLOUD_LIMIT_SCALE != 0
            ):
                _fail(422, "SUMMARY_BUDGET_INVALID")
            kwargs["daily_limit"] = payload.daily_limit
        try:
            usage = store.set_monthly_limit(payload.monthly_limit, **kwargs)
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        except ValueError:
            _fail(422, "SUMMARY_BUDGET_INVALID")
        if payload.mode == "deepseek":
            return {"mode": payload.mode, **usage}
        return {
            "mode": payload.mode,
            **{key: usage[key] for key in SUMMARY_USAGE_FIELDS},
        }

    @router.post("/summary/preview")
    def summary_preview(payload: SummaryPreviewRequest) -> dict[str, Any]:
        source = _read_checked_source(workspace, payload.entry_id, payload.version, payload.mode, payload.allow_private)

        if payload.mode == "deepseek":
            profile = load_cloud_profile(payload.profile_id)
            outbound = redact_source(source, payload.redact)
            cached_text = None
            if not payload.allow_private:
                cached_text = cloud_summaries.get(
                    _summary_cache_key(
                        "summary",
                        source["entry_id"],
                        source["version"],
                        payload.profile_id,
                        profile.fingerprint,
                        outbound["title"],
                        outbound["excerpt"],
                    )
                )
            preview = _Preview(
                preview_id=str(uuid.uuid4()),
                entry_id=source["entry_id"],
                version=source["version"],
                title=source["title"],
                excerpt=source["excerpt"],
                estimated_points=profile.reservation,
                created_at=time.monotonic(),
                mode="deepseek",
                fingerprint=profile.fingerprint,
                allow_private=payload.allow_private,
                profile_id=payload.profile_id,
                redact=payload.redact,
            )
            previews.add(preview)
            response = {
                "preview_id": preview.preview_id,
                "provider": profile.provider,
                "model": profile.model,
                "endpoint": profile.url,
                "source": source,
                "outbound": outbound,
                "estimated_points": preview.estimated_points,
                "usage": usage_for("deepseek"),
                "mode": "deepseek",
            }
            if cached_text is not None:
                response["cached_text"] = cached_text
            return response

        points = estimate_points(source["title"], source["excerpt"])
        preview = _Preview(
            preview_id=str(uuid.uuid4()),
            entry_id=source["entry_id"],
            version=source["version"],
            title=source["title"],
            excerpt=source["excerpt"],
            estimated_points=points,
            created_at=time.monotonic(),
            mode="simulation",
            allow_private=payload.allow_private,
        )
        previews.add(preview)
        return {
            "preview_id": preview.preview_id,
            "provider": SUMMARY_PROVIDER,
            "model": SUMMARY_MODEL,
            "source": source,
            "estimated_points": points,
            "usage": usage_for("simulation"),
            "mode": "simulation",
        }

    @router.post("/summary/generate")
    def summary_generate(payload: SummaryGenerateRequest) -> dict[str, Any]:
        preview = previews.take(payload.preview_id)
        if preview is None:
            _fail(410, "SUMMARY_PREVIEW_EXPIRED")
        if preview.mode == "deepseek":
            return generate_deepseek(preview)
        return generate_simulation(preview)

    @router.post("/summary/cancel")
    def summary_cancel(payload: SummaryGenerateRequest) -> dict[str, bool]:
        return {"canceled": previews.take(payload.preview_id) is not None}

    return router
