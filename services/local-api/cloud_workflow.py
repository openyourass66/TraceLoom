"""Shared reservation, dispatch guard and settlement for fixed cloud calls.

Summaries, question answers, and memory candidates use the same micro-US-dollar
ledger and outbound-call discipline. A caller supplies ``check`` to
revalidate its own source, privacy, version and profile state.  It runs under
the workspace write lock once before the reservation and again after the TLS
handshake but before any source bytes are sent.

The lock is released while waiting for the provider, so ordinary local writes
never wait on the network.  A local refusal or explicit provider rejection
releases the reservation.  Unknown outcomes, missing usage or unusable usage
keep it as uncertain so the month's budget cannot be silently overdrawn.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from cloud_audit import record_dispatch, record_outcome
from summary_deepseek import (
    DeepSeekProfile,
    DeepSeekRejected,
    DeepSeekResult,
    DeepSeekUncertain,
    SendGuard,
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

if TYPE_CHECKING:
    from entries import Workspace

SUMMARY_CLOUD_PROVIDER = "DeepSeek"
SUMMARY_CLOUD_ENDPOINT = "https://api.deepseek.com/responses"
SUMMARY_CLOUD_LEDGER_FILENAME = "summary-deepseek-usage.sqlite3"
SUMMARY_CLOUD_LIMIT_SCALE = 10_000

CloudCheck = Callable[[], DeepSeekProfile]
CloudInvoke = Callable[[DeepSeekProfile, SendGuard], DeepSeekResult]


def open_cloud_ledger(usage_dir: Path) -> SummaryUsageStore:
    """Open the single shared dollar ledger used by all cloud workflows."""

    return SummaryUsageStore(
        Path(usage_dir),
        filename=SUMMARY_CLOUD_LEDGER_FILENAME,
        limit_scale=SUMMARY_CLOUD_LIMIT_SCALE,
    )


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _reserve(
    store: SummaryUsageStore,
    preview_id: str,
    points: int,
    *,
    workflow: str,
    model: str,
) -> None:
    try:
        store.reserve(preview_id, points, workflow=workflow, model=model)
    except SummaryBudgetExceeded:
        _fail(409, "SUMMARY_BUDGET_EXCEEDED")
    except SummaryReservationConflict:
        _fail(409, "SUMMARY_BUSY")
    except SummaryUsageUnavailable:
        _fail(409, "SUMMARY_USAGE_UNAVAILABLE")


def _keep_uncertain(store: SummaryUsageStore, preview_id: str) -> None:
    try:
        store.mark_uncertain(preview_id)
    except SummaryUsageError:
        # A committed reservation still counts against the budget.
        pass


def _release(store: SummaryUsageStore, preview_id: str) -> None:
    try:
        store.release(preview_id)
    except SummaryUsageError:
        _fail(409, "SUMMARY_UNCERTAIN")


def _settle(
    store: SummaryUsageStore,
    preview_id: str,
    points: int,
    tokens: tuple[int, int, int] | None = None,
) -> dict[str, Any]:
    try:
        if tokens is None:
            return store.settle(preview_id, points)
        input_tokens, output_tokens, cached_input_tokens = tokens
        return store.settle(
            preview_id,
            points,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
        )
    except (SummaryUsageUnavailable, SummaryReservationStateError):
        _fail(409, "SUMMARY_UNCERTAIN")


def _token_counts(result: Any) -> tuple[int, int, int] | None:
    """Return the provider's token triplet only when it is internally valid."""

    values = (
        getattr(result, "input_tokens", None),
        getattr(result, "output_tokens", None),
        getattr(result, "cached_input_tokens", None),
    )
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in values
    ):
        return None
    input_tokens, output_tokens, cached_input_tokens = values
    if cached_input_tokens > input_tokens:
        return None
    return input_tokens, output_tokens, cached_input_tokens


def cloud_rejection_label(error: DeepSeekRejected) -> str:
    """Use the provider module's stable rejection label when it supplies one."""

    label = getattr(error, "code", None)
    if isinstance(label, str) and label:
        return label
    return "SUMMARY_CLOUD_REJECTED"


def run_cloud_request(
    workspace: Workspace,
    store: SummaryUsageStore,
    preview_id: str,
    check: CloudCheck,
    invoke: CloudInvoke,
    *,
    workflow: str,
    source_ids: tuple[str, ...],
) -> tuple[DeepSeekResult, dict[str, Any]]:
    """Reserve, guard dispatch and settle one fixed cloud call.

    ``check`` runs once before the reservation and again inside the send guard
    after the handshake, both while holding ``workspace.lock``.  The lock is
    not held while the provider response is awaited.  A successful, credible
    response is settled before returning so the caller can judge its text and
    recheck its sources without the possibility of a refund for work already
    performed.
    """

    with workspace.lock:
        profile = check()
        _reserve(
            store, preview_id, profile.reservation,
            workflow=workflow, model=profile.model,
        )

    recorded = False

    @contextmanager
    def guard_dispatch(body: bytes | None = None) -> Iterator[None]:
        nonlocal recorded
        with workspace.lock:
            check()
            if body is not None:
                try:
                    record_dispatch(
                        workspace, preview_id, workflow, profile.provider,
                        profile.model, profile.url, source_ids, body,
                    )
                except (sqlite3.Error, UnicodeDecodeError):
                    _fail(409, "CLOUD_AUDIT_UNAVAILABLE")
                recorded = True
            yield

    def mark(status: str) -> None:
        if recorded:
            with suppress(sqlite3.Error):
                record_outcome(workspace, preview_id, status)

    try:
        result = invoke(profile, guard_dispatch)
    except HTTPException:
        mark("rejected")
        _release(store, preview_id)
        raise
    except DeepSeekRejected as error:
        mark("rejected")
        _release(store, preview_id)
        _fail(409, cloud_rejection_label(error))
    except DeepSeekUncertain:
        mark("uncertain")
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")
    except Exception:
        mark("uncertain")
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")

    try:
        estimated = result.estimated_microusd
    except AttributeError:
        mark("uncertain")
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")
    if (
        isinstance(estimated, bool)
        or not isinstance(estimated, int)
        or not 0 <= estimated <= profile.reservation
    ):
        mark("uncertain")
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")

    tokens = _token_counts(result)
    if tokens is None:
        mark("uncertain")
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")

    mark("responded")
    return result, _settle(store, preview_id, estimated, tokens)


class BudgetStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["simulation", "deepseek"] = "deepseek"


class BudgetUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_limit: StrictInt = Field(ge=0, le=10_000_000_000)
    daily_limit: StrictInt | None = Field(default=None, ge=0, le=10_000_000_000)
    mode: Literal["simulation", "deepseek"] = "deepseek"


def create_budget_router(usage_dir: Path) -> APIRouter:
    """Expose budget status and monthly/daily limit controls for cloud AI."""

    router = APIRouter()
    cloud_store = open_cloud_ledger(Path(usage_dir))

    @router.post("/summary/status")
    def budget_status(payload: BudgetStatusRequest | None = None) -> dict[str, Any]:
        mode = payload.mode if payload is not None else "deepseek"
        try:
            usage = cloud_store.get_usage()
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        return {"mode": mode, **usage}

    @router.post("/summary/budget")
    def budget_update(payload: BudgetUpdateRequest) -> dict[str, Any]:
        if payload.monthly_limit % SUMMARY_CLOUD_LIMIT_SCALE != 0:
            _fail(422, "SUMMARY_BUDGET_INVALID")
        kwargs: dict[str, Any] = {}
        if "daily_limit" in payload.model_fields_set:
            if (
                payload.daily_limit is not None
                and payload.daily_limit % SUMMARY_CLOUD_LIMIT_SCALE != 0
            ):
                _fail(422, "SUMMARY_BUDGET_INVALID")
            kwargs["daily_limit"] = payload.daily_limit
        try:
            usage = cloud_store.set_monthly_limit(payload.monthly_limit, **kwargs)
        except SummaryUsageUnavailable:
            _fail(409, "SUMMARY_USAGE_UNAVAILABLE")
        except ValueError:
            _fail(422, "SUMMARY_BUDGET_INVALID")
        return {"mode": payload.mode, **usage}

    return router
