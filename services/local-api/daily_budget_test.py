"""Exercise daily budgets, legacy ledgers, and model/task cost breakdowns.

Everything runs against temporary SQLite ledgers and an offline summary router.
No provider, credential, or network call is involved.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from cloud_workflow import (
    SUMMARY_CLOUD_LEDGER_FILENAME,
    SUMMARY_CLOUD_LIMIT_SCALE,
)
from entries import open_workspace
from summary import (
    SummaryBudgetRequest,
    SummaryStatusRequest,
    create_summary_router,
)
from summary_usage import (
    UNCATEGORIZED_NAME,
    SummaryBudgetExceeded,
    SummaryReservationConflict,
    SummaryUsageStore,
    utc_day,
)

OLD_SCHEMA = (
    """
    CREATE TABLE summary_usage (
        request_id TEXT PRIMARY KEY NOT NULL,
        month TEXT NOT NULL,
        points INTEGER NOT NULL CHECK (points >= 0),
        status TEXT NOT NULL
            CHECK (status IN ('reserved', 'uncertain', 'settled', 'released')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX summary_usage_month_status_index ON summary_usage (month, status)",
    """
    CREATE TABLE summary_monthly_limits (
        month TEXT PRIMARY KEY NOT NULL,
        monthly_limit INTEGER NOT NULL
            CHECK (monthly_limit >= 0 AND monthly_limit <= 1000000)
    )
    """,
)


def verify_legacy_ledger(root: Path) -> None:
    directory = root / "旧账本"
    directory.mkdir()
    path = directory / "summary-usage.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        for statement in OLD_SCHEMA:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO summary_monthly_limits (month, monthly_limit) "
            "VALUES ('2030-01', 100)"
        )
        connection.execute(
            "INSERT INTO summary_usage "
            "(request_id, month, points, status, created_at, updated_at) "
            "VALUES ('legacy-settled', '2030-01', 7, 'settled', "
            "'2030-01-15T00:00:00.000000Z', '2030-01-15T00:00:00.000000Z')"
        )
        connection.execute(
            "INSERT INTO summary_usage "
            "(request_id, month, points, status, created_at, updated_at) "
            "VALUES ('legacy-reserved', '2030-01', 3, 'reserved', "
            "'2030-01-16T00:00:00.000000Z', '2030-01-16T00:00:00.000000Z')"
        )

    store = SummaryUsageStore(directory)
    usage = store.get_usage("2030-01")
    assert usage["monthly_limit"] == 100
    assert usage["spent"] == 7 and usage["reserved"] == 3
    assert usage["daily_limit"] is None
    assert usage["by_task"] == [
        {"name": UNCATEGORIZED_NAME, "spent": 7, "reserved": 3}
    ]
    assert usage["by_model"] == usage["by_task"]
    assert usage["tokens_month"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "missing": 1,
    }
    assert usage["tokens_day"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "missing": 0,
    }
    migrated = store.reserve(
        "legacy-followup", 1, "2030-01", workflow="summary", model="deepseek-flash"
    )
    assert migrated["spent"] == 7 and migrated["reserved"] == 4
    assert {item["name"] for item in migrated["by_task"]} == {
        UNCATEGORIZED_NAME, "summary",
    }
    with closing(sqlite3.connect(path)) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(summary_usage)")
        }
    assert {
        "workflow",
        "model",
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
    } <= columns
    print("PASS an old ledger migrates in place and reports old rows as uncategorized", flush=True)


def verify_daily_and_monthly(root: Path) -> None:
    store = SummaryUsageStore(root / "日月交叉")
    store.set_monthly_limit(100, daily_limit=5)
    usage = store.reserve("day-a", 3, workflow="summary", model="m1")
    assert usage["daily_limit"] == 5 and usage["daily_spent"] == 0
    assert usage["daily_reserved"] == 3 and usage["available"] == 2
    usage = store.reserve("day-b", 2, workflow="summary", model="m1")
    assert usage["available"] == 0 and usage["reserved"] == 5
    try:
        store.reserve("day-c", 1)
    except SummaryBudgetExceeded:
        pass
    else:
        raise AssertionError("the daily cap did not block the reservation")
    assert store.get_usage()["spent"] == 0

    usage = store.mark_uncertain("day-b")
    assert usage["daily_reserved"] == 5 and usage["available"] == 0
    usage = store.settle("day-a", 2)
    assert usage["spent"] == 2 and usage["daily_spent"] == 2
    assert usage["daily_reserved"] == 2 and usage["available"] == 1
    usage = store.reserve("day-c", 1)
    assert usage["available"] == 0 and usage["daily_reserved"] == 3
    usage = store.release("day-c")
    assert usage["daily_spent"] == 2 and usage["daily_reserved"] == 2
    assert usage["available"] == 1 and usage["spent"] == 2

    blocked = store.set_daily_limit(0)
    assert blocked["daily_limit"] == 0 and blocked["available"] == 0
    for request_id, points in (("zero-positive", 1), ("zero-empty", 0)):
        try:
            store.reserve(request_id, points)
        except SummaryBudgetExceeded:
            pass
        else:
            raise AssertionError("a zero daily limit must block every reservation")
    reopened = store.set_daily_limit(None)
    assert reopened["daily_limit"] is None
    assert store.reserve("after-disable", 1)["daily_spent"] == 2

    store.set_monthly_limit(1, daily_limit=1)
    try:
        store.reserve("month-bound", 1)
    except SummaryBudgetExceeded:
        pass
    else:
        raise AssertionError("the monthly cap must win when it is smaller")
    print("PASS daily and monthly caps combine as the minimum with pending and released states", flush=True)


def verify_day_rollover(root: Path) -> None:
    store = SummaryUsageStore(root / "日切换")
    store.set_monthly_limit(100, daily_limit=2)
    store.reserve("today", 2)
    assert store.get_usage()["available"] == 0
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    with closing(sqlite3.connect(store.database_path)) as connection, connection:
        connection.execute(
            "UPDATE summary_usage SET created_at = ? WHERE request_id = 'today'",
            (yesterday,),
        )
    rolled = store.get_usage()
    assert rolled["daily_spent"] == 0 and rolled["available"] == 2
    assert rolled["reserved"] == 2
    store.reserve("tomorrow", 2)
    after = store.get_usage()
    assert after["daily_reserved"] == 2 and after["available"] == 0
    assert after["reserved"] == 4
    print("PASS UTC day rollover resets the daily bucket without losing monthly totals", flush=True)


def verify_cross_month(root: Path) -> None:
    store = SummaryUsageStore(root / "跨月结算")
    store.set_monthly_limit(10, "2030-01")
    store.set_monthly_limit(100)
    store.reserve("january", 4, "2030-01", workflow="summary", model="m1")
    settled = store.settle("january", 3)
    assert settled["month"] == "2030-01"
    assert settled["spent"] == 3 and settled["reserved"] == 0
    assert settled["by_task"] == [{"name": "summary", "spent": 3, "reserved": 0}]
    current = store.get_usage()
    assert current["spent"] == 0 and current["reserved"] == 0
    # The same UTC day still counts the retroactive settlement against today.
    assert current["daily_spent"] == 3
    print("PASS settlement keeps the reservation's month while daily usage follows created_at", flush=True)


def verify_token_rollup(root: Path) -> None:
    store = SummaryUsageStore(root / "Token汇总")
    month = "2030-01"
    store.set_monthly_limit(10_000, month)

    store.reserve("token-a", 10, month, workflow="summary", model="m1")
    with closing(sqlite3.connect(store.database_path)) as connection:
        pending = connection.execute(
            "SELECT input_tokens, output_tokens, cached_input_tokens "
            "FROM summary_usage WHERE request_id = 'token-a'"
        ).fetchone()
    assert pending == (None, None, None)
    store.settle(
        "token-a", 10, input_tokens=100, output_tokens=20, cached_input_tokens=25
    )
    store.reserve("token-b", 5, month, workflow="summary", model="m1")
    store.settle(
        "token-b", 5, input_tokens=50, output_tokens=10, cached_input_tokens=0
    )

    same_day = {
        "input_tokens": 150,
        "output_tokens": 30,
        "cached_input_tokens": 25,
        "missing": 0,
    }
    usage = store.get_usage(month)
    assert usage["tokens_month"] == same_day
    assert usage["tokens_day"] == same_day
    assert usage["spent"] == 15 and usage["reserved"] == 0

    # Legacy settlements without token details stay valid and count as missing.
    store.reserve("token-legacy", 3, month)
    store.settle("token-legacy", 3)
    missing_once = {**same_day, "missing": 1}
    usage = store.get_usage(month)
    assert usage["tokens_month"] == missing_once
    assert usage["tokens_day"] == missing_once

    # Released and uncertain reservations never contribute token totals.
    store.reserve("token-released", 2, month)
    store.release("token-released")
    store.reserve("token-uncertain", 2, month)
    store.mark_uncertain("token-uncertain")
    usage = store.get_usage(month)
    assert usage["tokens_month"] == missing_once
    assert usage["tokens_day"] == missing_once
    with closing(sqlite3.connect(store.database_path)) as connection:
        pending_rows = connection.execute(
            "SELECT input_tokens, output_tokens, cached_input_tokens "
            "FROM summary_usage WHERE request_id IN "
            "('token-released', 'token-uncertain') ORDER BY request_id"
        ).fetchall()
    assert pending_rows == [(None, None, None), (None, None, None)]

    # The monthly bucket follows the reservation month while the daily bucket
    # follows the reservation's UTC day.
    store.reserve("token-yesterday", 4, month)
    store.settle(
        "token-yesterday", 4,
        input_tokens=200, output_tokens=40, cached_input_tokens=10,
    )
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    with closing(sqlite3.connect(store.database_path)) as connection, connection:
        connection.execute(
            "UPDATE summary_usage SET created_at = ? WHERE request_id = ?",
            (yesterday, "token-yesterday"),
        )
    usage = store.get_usage(month)
    assert usage["tokens_month"] == {
        "input_tokens": 350,
        "output_tokens": 70,
        "cached_input_tokens": 35,
        "missing": 1,
    }
    assert usage["tokens_day"] == missing_once
    assert usage["day"] == utc_day()

    # A new store instance sees the same persisted rollup after a restart.
    restarted = SummaryUsageStore(store.directory)
    reopened = restarted.get_usage(month)
    assert reopened["tokens_month"] == usage["tokens_month"]
    assert reopened["tokens_day"] == usage["tokens_day"]

    store.reserve("token-invalid", 1, month)
    for invalid in (
        {"input_tokens": 1},
        {"input_tokens": 2, "output_tokens": 1, "cached_input_tokens": 3},
        {"input_tokens": True, "output_tokens": 0, "cached_input_tokens": 0},
        {"input_tokens": 2, "output_tokens": -1, "cached_input_tokens": 0},
    ):
        try:
            store.settle("token-invalid", 1, **invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted an invalid token triplet")
    store.release("token-invalid")
    print(
        "PASS token totals cover same-day settlements, legacy missing details, "
        "released and uncertain rows, UTC day rollover, and restart",
        flush=True,
    )


def verify_concurrency(root: Path) -> None:
    store = SummaryUsageStore(root / "并发日预算")
    store.set_monthly_limit(1_000, daily_limit=3)

    def reserve(index: int) -> str:
        try:
            store.reserve(f"parallel-{index}", 1)
        except SummaryBudgetExceeded:
            return "denied"
        except SummaryReservationConflict:
            return "conflict"
        return "reserved"

    with ThreadPoolExecutor(max_workers=10) as workers:
        results = list(workers.map(reserve, range(10)))
    assert results.count("reserved") == 3, results
    assert results.count("denied") == 7, results
    usage = store.get_usage()
    assert usage["daily_reserved"] == 3 and usage["reserved"] == 3
    assert usage["available"] == 0
    print("PASS concurrent reservations cannot overdraw the daily cap", flush=True)


def verify_isolation(root: Path) -> None:
    directory = root / "账本隔离"
    simulation = SummaryUsageStore(directory)
    cloud = SummaryUsageStore(
        directory,
        filename=SUMMARY_CLOUD_LEDGER_FILENAME,
        limit_scale=SUMMARY_CLOUD_LIMIT_SCALE,
    )
    simulation.set_monthly_limit(10, daily_limit=2)
    cloud.set_monthly_limit(1_000_000, daily_limit=200_000)
    assert simulation.get_usage()["daily_limit"] == 2
    assert cloud.get_usage()["daily_limit"] == 200_000
    simulation.reserve("simulation-1", 2)
    cloud.reserve("cloud-1", 200_000, workflow="summary", model="deepseek-flash")
    try:
        cloud.reserve("cloud-2", 1)
    except SummaryBudgetExceeded:
        pass
    else:
        raise AssertionError("the cloud daily cap did not apply")
    assert simulation.get_usage()["daily_reserved"] == 2
    assert cloud.get_usage()["available"] == 0
    assert simulation.database_path != cloud.database_path
    print("PASS simulation and cloud ledgers keep independent daily settings", flush=True)


def verify_breakdown(root: Path) -> None:
    store = SummaryUsageStore(root / "模型任务统计")
    store.set_monthly_limit(1_000)
    store.reserve("a", 2, workflow="summary", model="deepseek-flash")
    store.settle("a", 2)
    store.reserve("b", 3, workflow="summary", model="deepseek-chat")
    store.reserve("c", 4, workflow="questions", model="deepseek-flash")
    store.mark_uncertain("c")
    store.reserve("d", 5, workflow="organization", model="other")
    store.release("d")
    store.reserve("e", 6)
    store.settle("e", 6)

    usage = store.get_usage()
    by_task = {item["name"]: item for item in usage["by_task"]}
    assert by_task["summary"] == {"name": "summary", "spent": 2, "reserved": 3}
    assert by_task["questions"] == {"name": "questions", "spent": 0, "reserved": 4}
    assert by_task[UNCATEGORIZED_NAME] == {
        "name": UNCATEGORIZED_NAME, "spent": 6, "reserved": 0,
    }
    assert "organization" not in by_task
    by_model = {item["name"]: item for item in usage["by_model"]}
    assert by_model["deepseek-flash"] == {
        "name": "deepseek-flash", "spent": 2, "reserved": 4,
    }
    assert by_model["deepseek-chat"] == {
        "name": "deepseek-chat", "spent": 0, "reserved": 3,
    }
    assert by_model[UNCATEGORIZED_NAME] == {
        "name": UNCATEGORIZED_NAME, "spent": 6, "reserved": 0,
    }
    assert "other" not in by_model
    assert [item["name"] for item in usage["by_task"]] == sorted(by_task)
    print("PASS month-to-date cost views group by workflow and model with old rows uncategorized", flush=True)


def verify_validation(root: Path) -> None:
    store = SummaryUsageStore(root / "参数校验")
    invalid = (
        lambda: store.set_daily_limit(-1),
        lambda: store.set_daily_limit(1_000_001),
        lambda: store.set_monthly_limit(10, daily_limit=-1),
        lambda: store.set_monthly_limit(10, daily_limit=True),
        lambda: store.reserve("bad-workflow", 1, workflow=123),
        lambda: store.reserve("bad-model", 1, model=""),
    )
    for action in invalid:
        try:
            action()
        except ValueError:
            pass
        else:
            raise AssertionError("accepted an invalid limit or grouping name")
    cloud = SummaryUsageStore(
        root / "精度校验",
        filename=SUMMARY_CLOUD_LEDGER_FILENAME,
        limit_scale=SUMMARY_CLOUD_LIMIT_SCALE,
    )
    for action in (
        lambda: cloud.set_monthly_limit(1_505_000),
        lambda: cloud.set_daily_limit(1_505_000),
        lambda: cloud.set_monthly_limit(1_000_000, daily_limit=5_000),
    ):
        try:
            action()
        except ValueError:
            pass
        else:
            raise AssertionError("accepted a limit below the ledger's precision")
    cloud.set_monthly_limit(1_000_000, daily_limit=50_000)
    assert cloud.get_usage()["daily_limit"] == 50_000
    assert cloud.get_usage()["available"] == 50_000
    print("PASS daily limits reuse monthly range and precision validation", flush=True)


def verify_status_and_budget(root: Path) -> None:
    workspace = open_workspace(root / "状态资料库")
    usage_dir = root / "状态账本"
    router = create_summary_router(workspace, usage_dir=usage_dir)
    endpoints = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}
    cloud = SummaryUsageStore(
        usage_dir,
        filename=SUMMARY_CLOUD_LEDGER_FILENAME,
        limit_scale=SUMMARY_CLOUD_LIMIT_SCALE,
    )
    cloud.set_monthly_limit(1_000_000)
    cloud.reserve("status-a", 20_000, workflow="summary", model="deepseek-flash")
    cloud.settle("status-a", 15_000)
    cloud.reserve("status-b", 20_000, workflow="questions", model="deepseek-chat")

    plain_keys = {"mode", "month", "monthly_limit", "spent", "reserved", "available"}
    assert set(endpoints["status"]()) == plain_keys
    try:
        endpoints["budget"](SummaryBudgetRequest(monthly_limit=10, daily_limit=2))
    except HTTPException as error:
        assert error.status_code == 422 and error.detail == "SUMMARY_BUDGET_INVALID"
    else:
        raise AssertionError("simulation mode accepted a daily limit")

    status = endpoints["status"](SummaryStatusRequest(mode="deepseek"))
    assert plain_keys <= set(status)
    assert {"day", "daily_limit", "daily_spent", "daily_reserved", "by_model", "by_task"} <= set(status)
    assert status["daily_limit"] is None and status["spent"] == 15_000
    assert {item["name"]: item for item in status["by_task"]}["summary"] == {
        "name": "summary", "spent": 15_000, "reserved": 0,
    }
    assert {item["name"]: item for item in status["by_task"]}["questions"] == {
        "name": "questions", "spent": 0, "reserved": 20_000,
    }
    assert {item["name"]: item for item in status["by_model"]}["deepseek-chat"] == {
        "name": "deepseek-chat", "spent": 0, "reserved": 20_000,
    }
    assert len(status["day"]) == 10

    budget = endpoints["budget"](
        SummaryBudgetRequest(monthly_limit=1_000_000, daily_limit=50_000, mode="deepseek")
    )
    assert budget["daily_limit"] == 50_000 and budget["daily_spent"] == 15_000
    omitted = endpoints["budget"](
        SummaryBudgetRequest(monthly_limit=2_000_000, mode="deepseek")
    )
    assert omitted["monthly_limit"] == 2_000_000 and omitted["daily_limit"] == 50_000
    disabled = endpoints["budget"](
        SummaryBudgetRequest(monthly_limit=2_000_000, daily_limit=None, mode="deepseek")
    )
    assert disabled["daily_limit"] is None
    try:
        endpoints["budget"](
            SummaryBudgetRequest(monthly_limit=2_000_000, daily_limit=5_000, mode="deepseek")
        )
    except HTTPException as error:
        assert error.status_code == 422 and error.detail == "SUMMARY_BUDGET_INVALID"
    else:
        raise AssertionError("accepted a daily limit below the cloud ledger precision")
    zero = endpoints["budget"](
        SummaryBudgetRequest(monthly_limit=2_000_000, daily_limit=0, mode="deepseek")
    )
    assert zero["daily_limit"] == 0 and zero["available"] == 0
    try:
        cloud.reserve("blocked", 1)
    except SummaryBudgetExceeded:
        pass
    else:
        raise AssertionError("the status endpoint's zero daily limit was not enforced")
    assert endpoints["status"](SummaryStatusRequest(mode="deepseek"))["available"] == 0

    simulation_budget = endpoints["budget"](SummaryBudgetRequest(monthly_limit=10))
    assert set(simulation_budget) == plain_keys
    assert simulation_budget["monthly_limit"] == 10
    print("PASS status and budget expose daily fields only for deepseek and preserve omitted limits", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-daily-budget-") as directory:
        root = Path(directory)
        verify_legacy_ledger(root)
        verify_daily_and_monthly(root)
        verify_day_rollover(root)
        verify_cross_month(root)
        verify_token_rollup(root)
        verify_concurrency(root)
        verify_isolation(root)
        verify_breakdown(root)
        verify_validation(root)
        verify_status_and_budget(root)
    print("PASS all daily budget and cost ledger checks", flush=True)
