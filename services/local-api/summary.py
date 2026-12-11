"""Summary previews, hard budget checks, and two isolated providers.

The default "simulation" mode is a deterministic offline rehearsal: it receives
the exact title and excerpt shown in a preview, returns at most 400 characters
taken from that excerpt, and settles integer drill points.  The "deepseek" mode
reads its profile from the local CC Switch database, prices and settles integer
micro-US-dollars, and only ever calls the fixed HTTPS Responses endpoint.

Preview fingerprints stay in this process memory and are never returned to a
caller.  Entry text remains in the workspace database; the two summary ledgers
store only request IDs, months, integer billing units, and statuses.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, NoReturn, Protocol

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from entries import VISIBLE_ENTRY, Workspace, read_connection
from relationships import UUID_PATTERN
from summary_deepseek import (
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekRejected,
    DeepSeekResult,
    DeepSeekUncertain,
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

SUMMARY_CLOUD_PROVIDER = "DeepSeek"
SUMMARY_CLOUD_ENDPOINT = "https://api.deepseek.com/responses"
SUMMARY_CLOUD_LEDGER_FILENAME = "summary-deepseek-usage.sqlite3"
SUMMARY_CLOUD_LIMIT_SCALE = 10_000
SUMMARY_BUDGET_MAX_MICROUSD = 10_000_000_000
SUMMARY_CLOUD_OUTPUT_MAX_LENGTH = 4_000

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

    mode: SummaryMode = "simulation"


class SummaryBudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_limit: StrictInt = Field(ge=0, le=SUMMARY_BUDGET_MAX_MICROUSD)
    mode: SummaryMode = "simulation"


class SummaryPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr
    version: StrictInt = Field(ge=1)
    mode: SummaryMode = "simulation"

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


def _cloud_rejection_label(error: DeepSeekRejected) -> str:
    """Use the provider module's stable rejection label when it supplies one."""

    label = getattr(error, "code", None)
    if isinstance(label, str) and label:
        return label
    return "SUMMARY_CLOUD_REJECTED"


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


def _read_checked_source(
    workspace: Workspace, entry_id: str, version: int
) -> dict[str, Any]:
    with read_connection(workspace) as connection:
        row = _read_source_row(connection, entry_id)
        return _preview_source(row, version)


def create_summary_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    generate: GenerateCallable = simulate_summary,
    load_cloud: LoadCloudCallable = load_deepseek,
    generate_cloud: GenerateCloudCallable = summarize,
) -> APIRouter:
    """Create the fixed summary routes for one workspace and two ledgers."""

    router = APIRouter()
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    usage_store = SummaryUsageStore(ledger_dir)
    cloud_store = SummaryUsageStore(
        ledger_dir,
        filename=SUMMARY_CLOUD_LEDGER_FILENAME,
        limit_scale=SUMMARY_CLOUD_LIMIT_SCALE,
    )
    previews = _PreviewCache()

    def usage_for(mode: SummaryMode) -> dict[str, Any]:
        store = cloud_store if mode == "deepseek" else usage_store
        try:
            usage = store.get_usage()
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        return {"mode": mode, **usage}

    def load_cloud_profile() -> DeepSeekProfile:
        try:
            return load_cloud()
        except DeepSeekConfigError:
            _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")

    def keep_uncertain(preview_id: str) -> None:
        try:
            cloud_store.mark_uncertain(preview_id)
        except SummaryUsageError:
            # A committed reservation still counts against the budget.
            pass

    def settle_cloud(preview_id: str, points: int) -> dict[str, Any]:
        try:
            return cloud_store.settle(preview_id, points)
        except (SummaryUsageUnavailable, SummaryReservationStateError):
            _fail(409, "SUMMARY_UNCERTAIN")

    def generate_simulation(preview: _Preview) -> dict[str, Any]:
        # Entry writes share this lock, including updates to source privacy.
        with workspace.lock:
            source = _read_checked_source(
                workspace, preview.entry_id, preview.version
            )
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
        source = _read_checked_source(workspace, preview.entry_id, preview.version)
        if source["title"] != preview.title or source["excerpt"] != preview.excerpt:
            _fail(409, "SUMMARY_SOURCE_CHANGED")
        profile = load_cloud_profile()
        if profile.fingerprint != preview.fingerprint:
            _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
        return profile

    def release_cloud(preview_id: str) -> None:
        try:
            cloud_store.release(preview_id)
        except SummaryUsageError:
            _fail(409, "SUMMARY_UNCERTAIN")

    def generate_deepseek(preview: _Preview) -> dict[str, Any]:
        with workspace.lock:
            profile = checked_profile(preview)
            try:
                cloud_store.reserve(preview.preview_id, RESERVATION_MICROUSD)
            except SummaryBudgetExceeded:
                _fail(409, "SUMMARY_BUDGET_EXCEEDED")
            except SummaryReservationConflict:
                _fail(409, "SUMMARY_BUSY")
            except SummaryUsageUnavailable:
                _fail(409, "SUMMARY_USAGE_UNAVAILABLE")

        @contextmanager
        def guard_dispatch() -> Iterator[None]:
            with workspace.lock:
                checked_profile(preview)
                yield

        try:
            result = generate_cloud(
                profile, preview.title, preview.excerpt, send_guard=guard_dispatch
            )
        except HTTPException:
            release_cloud(preview.preview_id)
            raise
        except DeepSeekRejected as error:
            release_cloud(preview.preview_id)
            _fail(409, _cloud_rejection_label(error))
        except DeepSeekUncertain:
            keep_uncertain(preview.preview_id)
            _fail(409, "SUMMARY_UNCERTAIN")
        except Exception:
            keep_uncertain(preview.preview_id)
            _fail(409, "SUMMARY_UNCERTAIN")

        estimated = result.estimated_microusd
        if (
            isinstance(estimated, bool)
            or not isinstance(estimated, int)
            or not 0 <= estimated <= RESERVATION_MICROUSD
        ):
            keep_uncertain(preview.preview_id)
            _fail(409, "SUMMARY_UNCERTAIN")

        text = result.text if isinstance(result.text, str) else ""
        usable_text = bool(text.strip()) and len(text) <= SUMMARY_CLOUD_OUTPUT_MAX_LENGTH

        # Settle the actual charge first; a source change during the call must
        # not refund money the provider already earned.
        with workspace.lock:
            source_failure: HTTPException | None = None
            current_source: dict[str, Any] | None = None
            try:
                current_source = _read_checked_source(
                    workspace, preview.entry_id, preview.version
                )
                if (
                    current_source["title"] != preview.title
                    or current_source["excerpt"] != preview.excerpt
                ):
                    _fail(409, "SUMMARY_SOURCE_CHANGED")
            except HTTPException as error:
                source_failure = error
            usage = settle_cloud(preview.preview_id, estimated)
            if source_failure is not None:
                raise source_failure

        if not usable_text or current_source is None:
            _fail(409, "SUMMARY_CLOUD_NO_TEXT")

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
        return usage_for(payload.mode if payload is not None else "simulation")

    @router.post("/summary/budget")
    def summary_budget(payload: SummaryBudgetRequest) -> dict[str, Any]:
        if payload.mode == "deepseek":
            if payload.monthly_limit % SUMMARY_CLOUD_LIMIT_SCALE != 0:
                _fail(422, "SUMMARY_BUDGET_INVALID")
            store = cloud_store
        else:
            if payload.monthly_limit > MONTHLY_LIMIT_MAX:
                _fail(422, "SUMMARY_BUDGET_INVALID")
            store = usage_store
        try:
            usage = store.set_monthly_limit(payload.monthly_limit)
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        return {"mode": payload.mode, **usage}

    @router.post("/summary/preview")
    def summary_preview(payload: SummaryPreviewRequest) -> dict[str, Any]:
        source = _read_checked_source(workspace, payload.entry_id, payload.version)

        if payload.mode == "deepseek":
            profile = load_cloud_profile()
            preview = _Preview(
                preview_id=str(uuid.uuid4()),
                entry_id=source["entry_id"],
                version=source["version"],
                title=source["title"],
                excerpt=source["excerpt"],
                estimated_points=RESERVATION_MICROUSD,
                created_at=time.monotonic(),
                mode="deepseek",
                fingerprint=profile.fingerprint,
            )
            previews.add(preview)
            return {
                "preview_id": preview.preview_id,
                "provider": SUMMARY_CLOUD_PROVIDER,
                "model": profile.model,
                "endpoint": SUMMARY_CLOUD_ENDPOINT,
                "source": source,
                "estimated_points": preview.estimated_points,
                "usage": usage_for("deepseek"),
                "mode": "deepseek",
            }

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

    return router
