"""Shared reservation, dispatch guard and settlement for fixed cloud calls.

Summary and evidence-grounded question requests use the same micro-US-dollar
ledger and the same outbound-call discipline.  A caller supplies ``check`` to
revalidate its own source, privacy, version and profile state.  It runs under
the workspace write lock once before the reservation and again after the TLS
handshake but before any source bytes are sent.

The lock is released while waiting for the provider, so ordinary local writes
never wait on the network.  A local refusal or explicit provider rejection
releases the reservation.  Unknown outcomes, missing usage or unusable usage
keep it as uncertain so the month's budget cannot be silently overdrawn.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, NoReturn

from fastapi import HTTPException

from summary_deepseek import (
    RESERVATION_MICROUSD,
    DeepSeekProfile,
    DeepSeekRejected,
    DeepSeekResult,
    DeepSeekUncertain,
    SendGuard,
)
from summary_usage import (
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


def _reserve(store: SummaryUsageStore, preview_id: str, points: int) -> None:
    try:
        store.reserve(preview_id, points)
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
    store: SummaryUsageStore, preview_id: str, points: int
) -> dict[str, Any]:
    try:
        return store.settle(preview_id, points)
    except (SummaryUsageUnavailable, SummaryReservationStateError):
        _fail(409, "SUMMARY_UNCERTAIN")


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
        _reserve(store, preview_id, RESERVATION_MICROUSD)

    @contextmanager
    def guard_dispatch() -> Iterator[None]:
        with workspace.lock:
            check()
            yield

    try:
        result = invoke(profile, guard_dispatch)
    except HTTPException:
        _release(store, preview_id)
        raise
    except DeepSeekRejected as error:
        _release(store, preview_id)
        _fail(409, cloud_rejection_label(error))
    except DeepSeekUncertain:
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")
    except Exception:
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")

    try:
        estimated = result.estimated_microusd
    except AttributeError:
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")
    if (
        isinstance(estimated, bool)
        or not isinstance(estimated, int)
        or not 0 <= estimated <= RESERVATION_MICROUSD
    ):
        _keep_uncertain(store, preview_id)
        _fail(409, "SUMMARY_UNCERTAIN")

    return result, _settle(store, preview_id, estimated)
