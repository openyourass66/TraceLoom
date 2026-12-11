"""Persistent monthly budget and reservation ledger for summary requests.

The ledger is deliberately separate from the workspace database.  A caller
supplies the directory, the file is created lazily, and every operation opens a
short-lived connection and uses ``BEGIN IMMEDIATE`` so concurrent summary
requests cannot overdraw the month.  Only dates, request IDs, integer billed
units, and statuses are stored; entry text, prompts, credentials, and model
responses never enter this database.

One ledger holds integer drill points (``limit_scale == 1``).  A second,
independent ledger holds integer micro-US-dollars: reservation and settlement
amounts stay in micro-US-dollars, while the configured monthly limit is stored
as integer cents so the original ``<= 1000000`` SQL guard keeps its meaning.
Callers pass the scale and always read the limit back in external units.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from entries import utc_now

LEDGER_FILENAME = "summary-usage.sqlite3"
MONTHLY_LIMIT_DEFAULT = 0
MONTHLY_LIMIT_MAX = 1_000_000
MONTH_PATTERN = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS summary_usage (
        request_id TEXT PRIMARY KEY NOT NULL,
        month TEXT NOT NULL,
        points INTEGER NOT NULL CHECK (points >= 0),
        status TEXT NOT NULL
            CHECK (status IN ('reserved', 'uncertain', 'settled', 'released')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS summary_usage_month_status_index "
    "ON summary_usage (month, status)",
    """
    CREATE TABLE IF NOT EXISTS summary_monthly_limits (
        month TEXT PRIMARY KEY NOT NULL,
        monthly_limit INTEGER NOT NULL
            CHECK (monthly_limit >= 0 AND monthly_limit <= 1000000)
    )
    """,
)


class SummaryUsageError(Exception):
    """Base class for failures that are safe to report as a stable label."""


class SummaryUsageUnavailable(SummaryUsageError):
    """The standalone ledger could not be opened or updated."""


class SummaryBudgetExceeded(SummaryUsageError):
    """The requested integer reservation would exceed the month's budget."""


class SummaryReservationConflict(SummaryUsageError):
    """The request ID was already used by an earlier reservation attempt."""


class SummaryReservationStateError(SummaryUsageError):
    """A reservation exists but is not in a state that allows this change."""


def utc_month() -> str:
    """Return the current billing month in UTC as ``YYYY-MM``."""

    return datetime.now(timezone.utc).strftime("%Y-%m")


def normalize_month(month: str | None) -> str:
    """Validate an explicit month or default to the current UTC month."""

    if month is None:
        return utc_month()
    if not isinstance(month, str) or MONTH_PATTERN.fullmatch(month) is None:
        raise ValueError("month must be YYYY-MM")
    return month


def _validate_scale(limit_scale: int) -> int:
    if (
        isinstance(limit_scale, bool)
        or not isinstance(limit_scale, int)
        or limit_scale < 1
    ):
        raise ValueError("limit_scale must be a positive integer")
    return limit_scale


def _validate_limit(monthly_limit: int, limit_scale: int) -> int:
    if (
        isinstance(monthly_limit, bool)
        or not isinstance(monthly_limit, int)
        or not 0 <= monthly_limit <= MONTHLY_LIMIT_MAX * limit_scale
        or monthly_limit % limit_scale != 0
    ):
        raise ValueError("monthly_limit is out of range")
    return monthly_limit


def _validate_points(points: int) -> int:
    if isinstance(points, bool) or not isinstance(points, int) or points < 0:
        raise ValueError("points must be a non-negative integer")
    return points


def _validate_request_id(request_id: str) -> str:
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("request_id must be a non-empty string")
    return request_id


class SummaryUsageStore:
    """A lazily initialized SQLite ledger shared across libraries."""

    def __init__(
        self,
        directory: Path,
        filename: str = LEDGER_FILENAME,
        limit_scale: int = 1,
    ) -> None:
        self.directory = Path(directory)
        self.database_path = self.directory / filename
        self.limit_scale = _validate_scale(limit_scale)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection: sqlite3.Connection | None = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(
                self.database_path, timeout=5.0, isolation_level=None
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA_STATEMENTS:
                connection.execute(statement)
        except (OSError, sqlite3.Error):
            if connection is not None:
                with contextlib.suppress(sqlite3.Error):
                    connection.close()
            raise SummaryUsageUnavailable("SUMMARY_USAGE_UNAVAILABLE") from None

        try:
            yield connection
            connection.execute("COMMIT")
        except BaseException as error:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK")
            if isinstance(error, (OSError, sqlite3.Error)):
                raise SummaryUsageUnavailable("SUMMARY_USAGE_UNAVAILABLE") from None
            raise
        finally:
            with contextlib.suppress(sqlite3.Error):
                connection.close()

    def _usage_in_transaction(
        self, connection: sqlite3.Connection, month: str
    ) -> dict[str, Any]:
        limit_row = connection.execute(
            "SELECT monthly_limit FROM summary_monthly_limits WHERE month = ?",
            (month,),
        ).fetchone()
        monthly_limit = (
            int(limit_row["monthly_limit"])
            if limit_row is not None
            else MONTHLY_LIMIT_DEFAULT
        ) * self.limit_scale
        totals = connection.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN status = 'settled' THEN points ELSE 0 END), 0) "
            "AS spent, "
            "COALESCE(SUM(CASE WHEN status IN ('reserved', 'uncertain') "
            "THEN points ELSE 0 END), 0) AS reserved "
            "FROM summary_usage WHERE month = ?",
            (month,),
        ).fetchone()
        spent = int(totals["spent"]) if totals is not None else 0
        reserved = int(totals["reserved"]) if totals is not None else 0
        available = max(0, monthly_limit - spent - reserved)
        return {
            "month": month,
            "monthly_limit": monthly_limit,
            "spent": spent,
            "reserved": reserved,
            "available": available,
        }

    def _reservation(
        self, connection: sqlite3.Connection, request_id: str
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT request_id, month, points, status FROM summary_usage "
            "WHERE request_id = ?",
            (request_id,),
        ).fetchone()

    def get_usage(self, month: str | None = None) -> dict[str, Any]:
        """Return budget totals for one month without touching entry text."""

        normalized = normalize_month(month)
        with self._transaction() as connection:
            return self._usage_in_transaction(connection, normalized)

    def set_monthly_limit(
        self, monthly_limit: int, month: str | None = None
    ) -> dict[str, Any]:
        """Set the hard monthly budget in the caller's external units."""

        limit = _validate_limit(monthly_limit, self.limit_scale)
        normalized = normalize_month(month)
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO summary_monthly_limits (month, monthly_limit) "
                "VALUES (?, ?) "
                "ON CONFLICT(month) DO UPDATE SET monthly_limit = excluded.monthly_limit",
                (normalized, limit // self.limit_scale),
            )
            return self._usage_in_transaction(connection, normalized)

    def reserve(
        self, request_id: str, points: int, month: str | None = None
    ) -> dict[str, Any]:
        """Atomically reserve integer points for one one-time request ID."""

        request_id = _validate_request_id(request_id)
        points = _validate_points(points)
        normalized = normalize_month(month)
        with self._transaction() as connection:
            if self._reservation(connection, request_id) is not None:
                raise SummaryReservationConflict("SUMMARY_BUSY")
            usage = self._usage_in_transaction(connection, normalized)
            if points > usage["available"]:
                raise SummaryBudgetExceeded("SUMMARY_BUDGET_EXCEEDED")
            now = utc_now()
            connection.execute(
                "INSERT INTO summary_usage "
                "(request_id, month, points, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'reserved', ?, ?)",
                (request_id, normalized, points, now, now),
            )
            return self._usage_in_transaction(connection, normalized)

    def settle(self, request_id: str, points: int) -> dict[str, Any]:
        """Settle a reservation at no more than the reserved point cost."""

        request_id = _validate_request_id(request_id)
        points = _validate_points(points)
        with self._transaction() as connection:
            row = self._reservation(connection, request_id)
            if row is None or row["status"] != "reserved":
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            if points > int(row["points"]):
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            updated = connection.execute(
                "UPDATE summary_usage SET points = ?, status = 'settled', "
                "updated_at = ? WHERE request_id = ? AND status = 'reserved'",
                (points, utc_now(), request_id),
            )
            if updated.rowcount != 1:
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            return self._usage_in_transaction(connection, str(row["month"]))

    def mark_uncertain(self, request_id: str) -> dict[str, Any]:
        """Keep a timed-out reservation counted until it can be reconciled."""

        request_id = _validate_request_id(request_id)
        with self._transaction() as connection:
            row = self._reservation(connection, request_id)
            if row is None:
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            month = str(row["month"])
            if row["status"] == "uncertain":
                return self._usage_in_transaction(connection, month)
            if row["status"] != "reserved":
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            connection.execute(
                "UPDATE summary_usage SET status = 'uncertain', updated_at = ? "
                "WHERE request_id = ? AND status = 'reserved'",
                (utc_now(), request_id),
            )
            return self._usage_in_transaction(connection, month)

    def release(self, request_id: str) -> dict[str, Any]:
        """Release a reservation when the simulated call was not charged."""

        request_id = _validate_request_id(request_id)
        with self._transaction() as connection:
            row = self._reservation(connection, request_id)
            if row is None:
                raise SummaryReservationStateError("SUMMARY_FAILED")
            month = str(row["month"])
            if row["status"] == "released":
                return self._usage_in_transaction(connection, month)
            if row["status"] != "reserved":
                raise SummaryReservationStateError("SUMMARY_FAILED")
            connection.execute(
                "UPDATE summary_usage SET status = 'released', updated_at = ? "
                "WHERE request_id = ? AND status = 'reserved'",
                (utc_now(), request_id),
            )
            return self._usage_in_transaction(connection, month)
