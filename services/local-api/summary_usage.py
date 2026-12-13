"""Persistent budget and reservation ledger for summary requests.

The ledger is deliberately separate from the workspace database.  A caller
supplies the directory, the file is created lazily, and every operation opens a
short-lived connection and uses ``BEGIN IMMEDIATE`` so concurrent summary
requests cannot overdraw a month or a UTC day.  Only dates, request IDs, integer
billed units, statuses, workflow names, and model names are stored; entry text,
prompts, URLs, credentials, and model responses never enter this database.

One ledger holds integer drill points (``limit_scale == 1``).  A second,
independent ledger holds integer micro-US-dollars: reservation and settlement
amounts stay in micro-US-dollars, while the configured limits are stored as
integer cents so the original ``<= 1000000`` SQL guard keeps its meaning.
Callers pass the scale and always read limits back in external units.  A daily
limit is optional and persistent until replaced; an explicit zero blocks every
reservation while an absent limit falls back to the monthly budget alone.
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
UNCATEGORIZED_NAME = "uncategorized"
DAILY_LIMIT_UNSET = object()

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS summary_usage (
        request_id TEXT PRIMARY KEY NOT NULL,
        month TEXT NOT NULL,
        points INTEGER NOT NULL CHECK (points >= 0),
        status TEXT NOT NULL
            CHECK (status IN ('reserved', 'uncertain', 'settled', 'released')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        workflow TEXT,
        model TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS summary_usage_month_status_index "
    "ON summary_usage (month, status)",
    "CREATE INDEX IF NOT EXISTS summary_usage_created_at_index "
    "ON summary_usage (created_at)",
    """
    CREATE TABLE IF NOT EXISTS summary_monthly_limits (
        month TEXT PRIMARY KEY NOT NULL,
        monthly_limit INTEGER NOT NULL
            CHECK (monthly_limit >= 0 AND monthly_limit <= 1000000)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS summary_daily_limit (
        singleton INTEGER PRIMARY KEY NOT NULL CHECK (singleton = 1),
        daily_limit INTEGER NOT NULL
            CHECK (daily_limit >= 0 AND daily_limit <= 1000000)
    )
    """,
)

USAGE_OPTIONAL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("workflow", "TEXT"),
    ("model", "TEXT"),
    ("input_tokens", "INTEGER"),
    ("output_tokens", "INTEGER"),
    ("cached_input_tokens", "INTEGER"),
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


def utc_day() -> str:
    """Return the current UTC day as ``YYYY-MM-DD``."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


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


def _validate_name(name: str | None, label: str) -> str | None:
    if name is None:
        return None
    if not isinstance(name, str) or not name or len(name) > 200:
        raise ValueError(f"{label} must be a non-empty string of at most 200 characters")
    return name


def _validate_tokens(
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None,
) -> tuple[int, int, int] | None:
    """Validate an all-or-nothing token triplet recorded at settlement."""

    values = (input_tokens, output_tokens, cached_input_tokens)
    if all(value is None for value in values):
        return None
    if any(value is None for value in values):
        raise ValueError("token counts must be provided together")
    input_value, output_value, cached_value = values
    for value in (input_value, output_value, cached_value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("token counts must be non-negative integers")
    assert input_value is not None and output_value is not None
    assert cached_value is not None
    if cached_value > input_value:
        raise ValueError("cached_input_tokens must not exceed input_tokens")
    return input_value, output_value, cached_value


def _migrate_usage_columns(connection: sqlite3.Connection) -> None:
    """Add optional grouping and token columns to an older ledger."""

    columns = {
        str(row["name"]) for row in connection.execute("PRAGMA table_info(summary_usage)")
    }
    for name, declaration in USAGE_OPTIONAL_COLUMNS:
        if name not in columns:
            connection.execute(
                f"ALTER TABLE summary_usage ADD COLUMN {name} {declaration}"
            )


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
            _migrate_usage_columns(connection)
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

    def _daily_limit_in_transaction(
        self, connection: sqlite3.Connection
    ) -> int | None:
        row = connection.execute(
            "SELECT daily_limit FROM summary_daily_limit WHERE singleton = 1"
        ).fetchone()
        if row is None:
            return None
        return int(row["daily_limit"]) * self.limit_scale

    def _breakdown_in_transaction(
        self, connection: sqlite3.Connection, column: str, month: str
    ) -> list[dict[str, Any]]:
        if column not in {"workflow", "model"}:
            raise ValueError("unsupported breakdown column")
        rows = connection.execute(
            f"SELECT COALESCE(NULLIF({column}, ''), ?) AS name, "
            "COALESCE(SUM(CASE WHEN status = 'settled' THEN points ELSE 0 END), 0) "
            "AS spent, "
            "COALESCE(SUM(CASE WHEN status IN ('reserved', 'uncertain') "
            "THEN points ELSE 0 END), 0) AS reserved "
            f"FROM summary_usage WHERE month = ? GROUP BY name "
            "HAVING spent > 0 OR reserved > 0 ORDER BY name",
            (UNCATEGORIZED_NAME, month),
        ).fetchall()
        return [
            {
                "name": str(row["name"]),
                "spent": int(row["spent"]),
                "reserved": int(row["reserved"]),
            }
            for row in rows
        ]

    def _tokens_in_transaction(
        self, connection: sqlite3.Connection, where: str, value: str
    ) -> dict[str, int]:
        """Aggregate settled token counts around one month or one UTC day."""

        row = connection.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN status = 'settled' "
            "THEN COALESCE(input_tokens, 0) ELSE 0 END), 0) AS input_tokens, "
            "COALESCE(SUM(CASE WHEN status = 'settled' "
            "THEN COALESCE(output_tokens, 0) ELSE 0 END), 0) AS output_tokens, "
            "COALESCE(SUM(CASE WHEN status = 'settled' "
            "THEN COALESCE(cached_input_tokens, 0) ELSE 0 END), 0) "
            "AS cached_input_tokens, "
            "COALESCE(SUM(CASE WHEN status = 'settled' AND ("
            "input_tokens IS NULL OR output_tokens IS NULL "
            "OR cached_input_tokens IS NULL) THEN 1 ELSE 0 END), 0) AS missing "
            f"FROM summary_usage WHERE {where}",
            (value,),
        ).fetchone()
        return {
            "input_tokens": int(row["input_tokens"]) if row is not None else 0,
            "output_tokens": int(row["output_tokens"]) if row is not None else 0,
            "cached_input_tokens": (
                int(row["cached_input_tokens"]) if row is not None else 0
            ),
            "missing": int(row["missing"]) if row is not None else 0,
        }

    def _usage_in_transaction(
        self, connection: sqlite3.Connection, month: str, day: str | None = None
    ) -> dict[str, Any]:
        day = utc_day() if day is None else day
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

        daily_limit = self._daily_limit_in_transaction(connection)
        daily = connection.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN status = 'settled' THEN points ELSE 0 END), 0) "
            "AS spent, "
            "COALESCE(SUM(CASE WHEN status IN ('reserved', 'uncertain') "
            "THEN points ELSE 0 END), 0) AS reserved "
            "FROM summary_usage WHERE substr(created_at, 1, 10) = ?",
            (day,),
        ).fetchone()
        daily_spent = int(daily["spent"]) if daily is not None else 0
        daily_reserved = int(daily["reserved"]) if daily is not None else 0
        if daily_limit is not None:
            daily_available = max(0, daily_limit - daily_spent - daily_reserved)
            available = min(available, daily_available)

        return {
            "month": month,
            "monthly_limit": monthly_limit,
            "spent": spent,
            "reserved": reserved,
            "available": available,
            "day": day,
            "daily_limit": daily_limit,
            "daily_spent": daily_spent,
            "daily_reserved": daily_reserved,
            "by_model": self._breakdown_in_transaction(connection, "model", month),
            "by_task": self._breakdown_in_transaction(connection, "workflow", month),
            "tokens_month": self._tokens_in_transaction(
                connection, "month = ?", month
            ),
            "tokens_day": self._tokens_in_transaction(
                connection, "substr(created_at, 1, 10) = ?", day
            ),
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
        self,
        monthly_limit: int,
        month: str | None = None,
        *,
        daily_limit: int | None | object = DAILY_LIMIT_UNSET,
    ) -> dict[str, Any]:
        """Set the monthly budget and optionally the persistent daily limit.

        ``daily_limit`` omitted keeps the current setting, ``None`` disables
        the daily limit, and an integer applies to every UTC day until changed.
        Both writes commit in one transaction.
        """

        limit = _validate_limit(monthly_limit, self.limit_scale)
        scaled_daily: int | None = None
        if daily_limit is not DAILY_LIMIT_UNSET and daily_limit is not None:
            scaled_daily = _validate_limit(daily_limit, self.limit_scale) // self.limit_scale
        normalized = normalize_month(month)
        with self._transaction() as connection:
            connection.execute(
                "INSERT INTO summary_monthly_limits (month, monthly_limit) "
                "VALUES (?, ?) "
                "ON CONFLICT(month) DO UPDATE SET monthly_limit = excluded.monthly_limit",
                (normalized, limit // self.limit_scale),
            )
            if daily_limit is None:
                connection.execute("DELETE FROM summary_daily_limit")
            elif daily_limit is not DAILY_LIMIT_UNSET:
                connection.execute(
                    "INSERT INTO summary_daily_limit (singleton, daily_limit) "
                    "VALUES (1, ?) "
                    "ON CONFLICT(singleton) DO UPDATE "
                    "SET daily_limit = excluded.daily_limit",
                    (scaled_daily,),
                )
            return self._usage_in_transaction(connection, normalized)

    def set_daily_limit(self, daily_limit: int | None) -> dict[str, Any]:
        """Set or disable the persistent daily limit without changing a month."""

        with self._transaction() as connection:
            if daily_limit is None:
                connection.execute("DELETE FROM summary_daily_limit")
            else:
                daily = _validate_limit(daily_limit, self.limit_scale)
                connection.execute(
                    "INSERT INTO summary_daily_limit (singleton, daily_limit) "
                    "VALUES (1, ?) "
                    "ON CONFLICT(singleton) DO UPDATE "
                    "SET daily_limit = excluded.daily_limit",
                    (daily // self.limit_scale,),
                )
            return self._usage_in_transaction(connection, utc_month())

    def reserve(
        self,
        request_id: str,
        points: int,
        month: str | None = None,
        *,
        workflow: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Atomically reserve points within both the month and the UTC day."""

        request_id = _validate_request_id(request_id)
        points = _validate_points(points)
        workflow = _validate_name(workflow, "workflow")
        model = _validate_name(model, "model")
        with self._transaction() as connection:
            # One UTC instant binds both budget checks and the recorded charge.
            now = utc_now()
            normalized = normalize_month(now[:7] if month is None else month)
            if self._reservation(connection, request_id) is not None:
                raise SummaryReservationConflict("SUMMARY_BUSY")
            usage = self._usage_in_transaction(connection, normalized, now[:10])
            if usage["daily_limit"] == 0 or points > usage["available"]:
                raise SummaryBudgetExceeded("SUMMARY_BUDGET_EXCEEDED")
            connection.execute(
                "INSERT INTO summary_usage "
                "(request_id, month, points, status, created_at, updated_at, "
                "workflow, model) "
                "VALUES (?, ?, ?, 'reserved', ?, ?, ?, ?)",
                (request_id, normalized, points, now, now, workflow, model),
            )
            return self._usage_in_transaction(connection, normalized, now[:10])

    def settle(
        self,
        request_id: str,
        points: int,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Settle a reservation and atomically record optional token counts."""

        request_id = _validate_request_id(request_id)
        points = _validate_points(points)
        tokens = _validate_tokens(
            input_tokens, output_tokens, cached_input_tokens
        )
        with self._transaction() as connection:
            row = self._reservation(connection, request_id)
            if row is None or row["status"] != "reserved":
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            if points > int(row["points"]):
                raise SummaryReservationStateError("SUMMARY_UNCERTAIN")
            input_value, output_value, cached_value = tokens or (None, None, None)
            updated = connection.execute(
                "UPDATE summary_usage SET points = ?, status = 'settled', "
                "updated_at = ?, input_tokens = ?, output_tokens = ?, "
                "cached_input_tokens = ? "
                "WHERE request_id = ? AND status = 'reserved'",
                (
                    points,
                    utc_now(),
                    input_value,
                    output_value,
                    cached_value,
                    request_id,
                ),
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
