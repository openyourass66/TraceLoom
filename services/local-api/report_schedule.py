"""Local scheduling of complete natural weeks and months for review reports.

The scheduler stores only period boundaries and execution state. It never
stores report content and never sends data off the machine: every check and
recheck goes through the local ``run_report`` view pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter

from entries import Workspace
from reports import ReportRequest, run_report

FILENAME = "report-schedule.sqlite3"
TICK_SECONDS = 60
RECHECK_LIMIT = 12
PERIOD_KINDS = ("week", "month")


def previous_week(today: date) -> tuple[date, date]:
    """Return the last complete Monday-through-Sunday week before today."""
    start = today - timedelta(days=today.weekday() + 7)
    return start, start + timedelta(days=6)


def previous_month(today: date) -> tuple[date, date]:
    """Return the last complete natural month before today."""
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def _month_end(start: date) -> date:
    if start.month == 12:
        return date(start.year, 12, 31)
    return date(start.year, start.month + 1, 1) - timedelta(days=1)


def _period_range(kind: str, start: date) -> tuple[date, date]:
    if kind == "week":
        return start, start + timedelta(days=6)
    return start, _month_end(start)


def _next_start(kind: str, start: date) -> date:
    if kind == "week":
        return start + timedelta(days=7)
    if start.month == 12:
        return date(start.year + 1, 1, 1)
    return date(start.year, start.month + 1, 1)


def _latest_period(kind: str, today: date) -> tuple[date, date]:
    return previous_week(today) if kind == "week" else previous_month(today)


class ReportSchedule:
    """Persist completed periods and retry failed checks on each tick."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.path = workspace.data_dir / FILENAME
        self.stop = threading.Event()
        self.wake = threading.Event()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS report_periods (
                    kind TEXT NOT NULL CHECK(kind IN ('week', 'month')),
                    date_from TEXT NOT NULL,
                    date_to TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('done', 'failed')),
                    last_attempt REAL NOT NULL,
                    PRIMARY KEY (kind, date_from)
                )
            """)
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def status(self) -> dict:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT kind, date_from, date_to FROM report_periods "
                "WHERE status = 'done' "
                "ORDER BY date_to DESC, date_from DESC, kind ASC LIMIT ?",
                (RECHECK_LIMIT,),
            ).fetchall()
            failed = connection.execute(
                "SELECT 1 FROM report_periods WHERE status = 'failed' LIMIT 1"
            ).fetchone() is not None
        periods = []
        for row in rows:
            report = run_report(
                self.workspace,
                ReportRequest(
                    date_from=row["date_from"],
                    date_to=row["date_to"],
                    action="view",
                ),
            )
            if report["total"] > 0 and report["status"] == "new":
                periods.append({
                    "kind": row["kind"],
                    "date_from": row["date_from"],
                    "date_to": row["date_to"],
                })
        return {"periods": periods, "failed": failed}

    def tick(self, now: datetime) -> None:
        today = now.astimezone().date()
        for kind in PERIOD_KINDS:
            self._catch_up(kind, _latest_period(kind, today))

    def _catch_up(self, kind: str, latest: tuple[date, date]) -> None:
        with closing(self._connect()) as connection:
            failed = connection.execute(
                "SELECT date_from, date_to FROM report_periods "
                "WHERE kind = ? AND status = 'failed' ORDER BY date_from",
                (kind,),
            ).fetchall()
            last = connection.execute(
                "SELECT max(date_from) FROM report_periods WHERE kind = ?", (kind,)
            ).fetchone()[0]

        for row in failed:
            self._run_period(
                kind, date.fromisoformat(row["date_from"]), date.fromisoformat(row["date_to"])
            )

        if last is None:
            start = latest[0]
        else:
            start = _next_start(kind, date.fromisoformat(last))
        while start <= latest[0]:
            start_date, end_date = _period_range(kind, start)
            self._run_period(kind, start_date, end_date)
            start = _next_start(kind, start)

    def _run_period(self, kind: str, start: date, end: date) -> None:
        try:
            run_report(
                self.workspace,
                ReportRequest(
                    date_from=start.isoformat(),
                    date_to=end.isoformat(),
                    action="view",
                ),
            )
        except Exception:
            self._finish(kind, start, end, "failed")
        else:
            self._finish(kind, start, end, "done")

    def _finish(self, kind: str, start: date, end: date, status: str) -> None:
        stamp = datetime.now(timezone.utc).timestamp()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT status FROM report_periods WHERE kind = ? AND date_from = ?",
                    (kind, start.isoformat()),
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO report_periods "
                        "(kind, date_from, date_to, status, last_attempt) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (kind, start.isoformat(), end.isoformat(), status, stamp),
                    )
                elif row["status"] == "failed":
                    connection.execute(
                        "UPDATE report_periods SET date_to = ?, status = ?, last_attempt = ? "
                        "WHERE kind = ? AND date_from = ?",
                        (end.isoformat(), status, stamp, kind, start.isoformat()),
                    )
                connection.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")
                raise

    @asynccontextmanager
    async def lifespan(self):
        def run() -> None:
            while not self.stop.is_set():
                try:
                    self.tick(datetime.now(timezone.utc))
                except (sqlite3.Error, OSError):
                    pass
                self.wake.wait(TICK_SECONDS)
                self.wake.clear()

        worker = threading.Thread(target=run, name="report-schedule", daemon=True)
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            await asyncio.to_thread(worker.join, 0.5)


def create_report_schedule_router(schedule: ReportSchedule) -> APIRouter:
    router = APIRouter(prefix="/report-schedule")
    router.get("")(schedule.status)
    return router
