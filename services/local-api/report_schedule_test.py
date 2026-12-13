"""Verify local weekly/monthly report scheduling against isolated workspaces.

Run from the project root with ``python services/local-api/report_schedule_test.py``.
Pass a packaged sidecar executable as the first argument to exercise a build.
"""

from argparse import ArgumentParser
import calendar
from contextlib import closing
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import report_schedule
from entries import Workspace, open_workspace
from report_schedule import ReportSchedule, previous_month, previous_week
from reports import ReportRequest, run_report
from workspace_test import backend, call

ROUTE = "/report-schedule"
LOCAL_TZ = datetime.now().astimezone().tzinfo


def local_noon(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=LOCAL_TZ)


def add_note(workspace: Workspace, day: date, title: str, *, summary: str, private: bool = False) -> str:
    entry_id = uuid4().hex
    stamp = f"{day.isoformat()}T00:00:00.000000Z"
    result = json.dumps({
        "summary": summary,
        "keywords": [title],
        "tags": ["回顾"],
        "category": "工作",
    }, ensure_ascii=False)
    with closing(sqlite3.connect(workspace.database_path)) as connection, connection:
        connection.execute(
            "INSERT INTO entries (id, kind, title, body, event_date, category, tags, "
            "is_private, version, created_at, updated_at) "
            "VALUES (?, 'note', ?, '正文', ?, '工作', '[]', ?, 1, ?, ?)",
            (entry_id, title, day.isoformat(), int(private), stamp, stamp),
        )
        connection.execute(
            "INSERT INTO automatic_results (id, entry_id, source_version, status, result, "
            "is_private, updated_at) VALUES (?, ?, 1, 'ready', ?, 0, ?)",
            (uuid4().hex, entry_id, result, stamp),
        )
    return entry_id


def init_schedule(schedule: ReportSchedule) -> None:
    with closing(schedule._connect()):
        pass


def seed_period(schedule: ReportSchedule, kind: str, start: date, end: date, status: str = "done") -> None:
    with closing(sqlite3.connect(schedule.path)) as connection, connection:
        connection.execute(
            "INSERT INTO report_periods (kind, date_from, date_to, status, last_attempt) "
            "VALUES (?, ?, ?, ?, 0)",
            (kind, start.isoformat(), end.isoformat(), status),
        )


def period_rows(schedule: ReportSchedule) -> set[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(schedule.path)) as connection:
        return set(connection.execute(
            "SELECT kind, date_from, date_to, status FROM report_periods"
        ))


def verify_first(root: Path) -> None:
    workspace = open_workspace(root / "first")
    add_note(workspace, date(2024, 2, 15), "存储标题标记", summary="存储摘要标记")
    schedule = ReportSchedule(workspace)

    schedule.tick(local_noon(date(2024, 3, 4)))
    expected = {
        ("month", "2024-02-01", "2024-02-29", "done"),
        ("week", "2024-02-26", "2024-03-03", "done"),
    }
    assert period_rows(schedule) == expected, period_rows(schedule)
    schedule.tick(local_noon(date(2024, 3, 4)))
    assert period_rows(schedule) == expected

    with closing(sqlite3.connect(schedule.path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(report_periods)")]
        assert columns == ["kind", "date_from", "date_to", "status", "last_attempt"], columns
        stored = " ".join(
            str(value)
            for row in connection.execute("SELECT * FROM report_periods")
            for value in row
        )
    assert "存储标题标记" not in stored and "存储摘要标记" not in stored
    print("PASS first startup, previous complete week/month, empty period completion, dedupe and content-free storage", flush=True)


def verify_cross_year(root: Path) -> None:
    assert previous_week(date(2024, 3, 4)) == (date(2024, 2, 26), date(2024, 3, 3))
    assert previous_month(date(2024, 3, 4)) == (date(2024, 2, 1), date(2024, 2, 29))
    assert previous_week(date(2025, 1, 6)) == (date(2024, 12, 30), date(2025, 1, 5))
    assert previous_month(date(2025, 1, 6)) == (date(2024, 12, 1), date(2024, 12, 31))

    workspace = open_workspace(root / "cross-year")
    schedule = ReportSchedule(workspace)
    schedule.tick(local_noon(date(2025, 1, 6)))
    assert period_rows(schedule) == {
        ("month", "2024-12-01", "2024-12-31", "done"),
        ("week", "2024-12-30", "2025-01-05", "done"),
    }
    print("PASS leap-year month and cross-year week/month boundaries", flush=True)


def verify_restart(root: Path) -> None:
    workspace = open_workspace(root / "restart")
    ReportSchedule(workspace).tick(local_noon(date(2026, 12, 12)))

    reopened = ReportSchedule(open_workspace(workspace.data_dir))
    reopened.tick(local_noon(date(2027, 1, 4)))
    expected = {
        ("week", "2026-11-30", "2026-12-06", "done"),
        ("week", "2026-12-07", "2026-12-13", "done"),
        ("week", "2026-12-14", "2026-12-20", "done"),
        ("week", "2026-12-21", "2026-12-27", "done"),
        ("week", "2026-12-28", "2027-01-03", "done"),
        ("month", "2026-11-01", "2026-11-30", "done"),
        ("month", "2026-12-01", "2026-12-31", "done"),
    }
    assert period_rows(reopened) == expected, period_rows(reopened)
    reopened.tick(local_noon(date(2027, 1, 4)))
    assert period_rows(reopened) == expected
    print("PASS restart catch-up across missed weeks, month and year boundary", flush=True)


def verify_failure_retry(root: Path) -> None:
    workspace = open_workspace(root / "retry")
    schedule = ReportSchedule(workspace)
    original = report_schedule.run_report

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic report failure")

    report_schedule.run_report = fail
    try:
        schedule.tick(local_noon(date(2026, 12, 12)))
    finally:
        report_schedule.run_report = original

    assert period_rows(schedule) == {
        ("month", "2026-11-01", "2026-11-30", "failed"),
        ("week", "2026-11-30", "2026-12-06", "failed"),
    }
    assert schedule.status() == {"periods": [], "failed": True}

    schedule.tick(local_noon(date(2026, 12, 12)))
    assert period_rows(schedule) == {
        ("month", "2026-11-01", "2026-11-30", "done"),
        ("week", "2026-11-30", "2026-12-06", "done"),
    }
    assert schedule.status() == {"periods": [], "failed": False}
    print("PASS failed periods are recorded and retried without duplicate rows", flush=True)


def verify_filtering(root: Path, command) -> None:
    data = root / "filtering"
    workspace = open_workspace(data)
    add_note(workspace, date(2020, 3, 15), "公开早", summary="早摘要")
    add_note(workspace, date(2020, 10, 10), "公开晚", summary="晚摘要")
    add_note(workspace, date(2020, 9, 10), "已保存", summary="保存摘要")
    add_note(workspace, date(2020, 2, 15), "私密标题", summary="私密摘要", private=True)

    schedule = ReportSchedule(workspace)
    init_schedule(schedule)
    seed_period(schedule, "month", date(2020, 1, 1), date(2020, 1, 31))
    seed_period(schedule, "month", date(2020, 2, 1), date(2020, 2, 29))
    seed_period(schedule, "month", date(2020, 3, 1), date(2020, 3, 31))
    seed_period(schedule, "month", date(2020, 9, 1), date(2020, 9, 30))
    seed_period(schedule, "month", date(2020, 10, 1), date(2020, 10, 31))
    seed_period(schedule, "week", date(2020, 11, 2), date(2020, 11, 8))
    # The sidecar scheduler starts on today's local date. Record its latest
    # complete periods as empty so it does not backfill the gap from 2020.
    today = date.today()
    for kind, period in (
        ("week", previous_week(today)),
        ("month", previous_month(today)),
    ):
        seed_period(schedule, kind, *period)

    saved = run_report(workspace, ReportRequest(
        date_from="2020-09-01", date_to="2020-09-30", action="view",
    ))
    assert saved["total"] == 1 and saved["status"] == "new"
    run_report(workspace, ReportRequest(
        date_from="2020-09-01", date_to="2020-09-30",
        action="save", fingerprint=saved["fingerprint"],
    ))

    expected = {
        "periods": [
            {"kind": "month", "date_from": "2020-10-01", "date_to": "2020-10-31"},
            {"kind": "month", "date_from": "2020-03-01", "date_to": "2020-03-31"},
        ],
        "failed": False,
    }
    assert schedule.status() == expected, schedule.status()

    with backend(command, data) as port:
        call(port, "GET", ROUTE, expect=401, authorized=False)
        assert call(port, "GET", ROUTE) == expected, call(port, "GET", ROUTE)
    print("PASS API auth and live filtering of empty, private and already-decided periods", flush=True)


def verify_recheck_limit(root: Path) -> None:
    workspace = open_workspace(root / "limit")
    schedule = ReportSchedule(workspace)
    init_schedule(schedule)
    starts = [date(2019, month, 1) for month in range(1, 13)] + [date(2020, 1, 1)]
    for start in starts:
        end = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
        add_note(workspace, date(start.year, start.month, 10), f"限制 {start.isoformat()}", summary="限制摘要")
        seed_period(schedule, "month", start, end)

    result = schedule.status()
    assert result["failed"] is False
    assert len(result["periods"]) == 12
    assert result["periods"][0] == {
        "kind": "month", "date_from": "2020-01-01", "date_to": "2020-01-31",
    }
    assert result["periods"][-1]["date_from"] == "2019-02-01"
    assert all(period["date_from"] != "2019-01-01" for period in result["periods"])
    print("PASS only the latest 12 completed periods are rechecked, newest end date first", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", type=Path, default=Path(__file__).with_name("main.py"))
    args = parser.parse_args()
    target = args.target.resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-report-schedule-test-") as temporary:
        root = Path(temporary)
        verify_first(root)
        verify_cross_year(root)
        verify_restart(root)
        verify_failure_retry(root)
        verify_filtering(root, command)
        verify_recheck_limit(root)
    print("PASS weekly/monthly report schedule")
