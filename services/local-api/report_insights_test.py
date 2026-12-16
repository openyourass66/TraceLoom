"""Verify the fixed review-insight API against an isolated workspace.

Run from the project root with ``python services/local-api/report_insights_test.py``.
Pass a packaged sidecar executable as the first argument to exercise a build.
"""

from argparse import ArgumentParser
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import get_type_hints
from inspect import signature
from uuid import uuid4

from fastapi import HTTPException

from deepseek_summary_test import FakeConnection
from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from report_insights import create_report_insights_router
from summary import SummaryBudgetRequest, create_summary_router
from summary_deepseek import (
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    DeepSeekUncertain,
    review_insights,
)
from workspace_test import backend, call

ROUTE = "/automatic-organization/report-insights"
RANGE = {"date_from": "2026-12-01", "date_to": "2026-12-31"}


def operation(router, path, method="POST"):
    return next(route.endpoint for route in router.routes
                if route.path == path and method in route.methods)


def run(router, path, **body):
    handler = operation(router, path)
    argument = next(iter(signature(handler).parameters))
    model = get_type_hints(handler)[argument]
    return handler(model(**body))


def expect_error(action, *codes):
    try:
        action()
    except HTTPException as error:
        assert error.detail in codes, error.detail
    else:
        raise AssertionError(f"Expected one of {codes}")


def verify_transport() -> None:
    profile = DeepSeekProfile(
        token="fixture-credential", model="deepseek-flash", fingerprint="fixture",
    )
    response = {
        "status": "completed",
        "output": [{"type": "message", "role": "assistant", "content": [{
            "type": "output_text",
            "text": '{"focus":"要点","themes":[],"insights":[],"changes":[],"open_loops":[]}',
        }]}],
        "usage": {"input_tokens": 50, "output_tokens": 10},
    }
    connection = FakeConnection(body=response)
    period = {"from": "2026-12-01", "to": "2026-12-31"}
    sources = [{"id": 1, "day": "2026-12-02", "title": "复盘", "summary": "完成复盘。"}]
    result = review_insights(
        profile, period, sources,
        connection_factory=lambda *args, **kwargs: connection,
    )
    method, path, raw, headers = connection.request_args
    payload = json.loads(raw)
    assert method == "POST" and path == "/responses" and connection.closed
    assert headers["Authorization"] == "Bearer fixture-credential"
    assert payload["model"] == "deepseek-flash" and payload["max_output_tokens"] == 1200
    assert payload["tool_choice"] == "none" and not payload.get("tools")
    assert json.loads(payload["input"]) == {"period": period, "sources": sources}
    assert "period" in payload["input"] and "body" not in payload["input"]
    assert result.text.startswith('{"focus"') and result.estimated_microusd == 27
    print("PASS fixed review request transmits only the period and summary fields", flush=True)


def verify_workflow(root: Path) -> None:
    workspace = open_workspace(root / "洞察资料库")
    ledger_dir = root / "洞察账本"
    entry_router = create_entry_router(workspace)
    write_entry = operation(entry_router, "/entries")
    modify_entry = operation(entry_router, "/entries/{entry_id}", "PUT")

    def note(title, day, **extra):
        return write_entry(EntryCreate(
            kind="note", title=title, body="正文不应外发。", event_date=day, **extra,
        ))

    first = note("项目甲复盘", "2026-12-02")
    second = note("项目甲进展", "2026-12-09")
    outside = note("范围外记录", "2026-11-20")

    def result(summary, keywords, tags, category):
        return json.dumps({
            "summary": summary, "keywords": list(keywords),
            "tags": list(tags), "category": category,
        }, ensure_ascii=False)

    with closing(sqlite3.connect(workspace.database_path)) as connection, connection:
        for entry, text in (
            (first, result("完成项目甲复盘。", ["项目甲"], ["复盘"], "工作")),
            (second, result("项目甲进入联调。", ["项目甲"], ["复盘"], "工作")),
            (outside, result("范围外记录。", ["范围"], ["范围"], "工作")),
        ):
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, "
                "result, is_private, updated_at) VALUES (?, ?, ?, 'ready', ?, 0, ?)",
                (str(uuid4()), entry["id"], entry["version"], text,
                 "2026-12-12T12:00:00.000000Z"),
            )

    scenario = "normal"
    fingerprint = "fixture-preflight"
    calls = []

    def load():
        if scenario == "config unavailable":
            raise DeepSeekConfigError()
        return DeepSeekProfile(
            token="fixture-credential", model="deepseek-flash", fingerprint=fingerprint,
        )

    def fake(profile, period, sources, *, send_guard):
        with send_guard():
            calls.append((period, sources))
        if scenario == "uncertain":
            raise DeepSeekUncertain()
        if scenario == "empty":
            text = ""
        elif scenario == "forged":
            text = json.dumps({
                "focus": "伪造引用。", "themes": ["项目甲"],
                "insights": ["伪造来源[9]"], "changes": [], "open_loops": [],
            }, ensure_ascii=False)
        else:
            text = json.dumps({
                "focus": "项目甲进入联调阶段。",
                "themes": ["项目甲", "复盘"],
                "insights": ["项目甲已完成复盘[1]"],
                "changes": ["项目甲进入联调[2]"],
                "open_loops": ["联调结果待记录[2]"],
            }, ensure_ascii=False)
        return DeepSeekResult(
            text=text, input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_report_insights_router(
        workspace, ledger_dir, load_cloud=load, generate_cloud=fake,
    )
    summary = create_summary_router(workspace, ledger_dir)
    budget = operation(summary, "/summary/budget")

    def preview(**extra):
        return run(router, ROUTE + "/preview", **{**RANGE, **extra})

    def generate(item):
        return run(router, ROUTE + "/generate", preview_id=item["preview_id"])

    scenario = "config unavailable"
    no_cloud = preview()
    assert not no_cloud["configured"] and no_cloud["preview_id"] is None
    assert {item["entry_id"] for item in no_cloud["sources"]} == {first["id"], second["id"]}
    assert calls == []
    print("PASS an unconfigured review model still lists local sources and sends nothing", flush=True)

    scenario = "normal"
    zero = preview()
    assert zero["configured"] and zero["preview_id"]
    expect_error(lambda: generate(zero), "SUMMARY_BUDGET_EXCEEDED")
    assert calls == []
    print("PASS zero budget rejects generation before any cloud call", flush=True)

    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))
    item = preview()
    assert item["total"] == 2 and item["omitted"] == 0
    assert [source["number"] for source in item["sources"]] == [1, 2]
    assert {source["entry_id"] for source in item["sources"]} == {first["id"], second["id"]}
    assert item["estimated_points"] > 0 and item["usage"] is not None
    assert item["provider"] == "DeepSeek"

    fingerprint = "fixture-rotated"
    expect_error(lambda: generate(item), "SUMMARY_CLOUD_CONFIG_CHANGED")
    fingerprint = "fixture-preflight"
    print("PASS preview numbers the sources and a rotated fingerprint blocks generation", flush=True)

    generated = generate(item)
    assert generated["focus"] == "项目甲进入联调阶段。"
    assert generated["themes"] == ["项目甲", "复盘"]
    assert generated["insights"] == [{"text": "项目甲已完成复盘", "sources": [1]}]
    assert generated["changes"] == [{"text": "项目甲进入联调", "sources": [2]}]
    assert generated["total"] == 2 and generated["sources"][0]["number"] == 1
    assert generated["usage"]["reserved"] == 0
    assert calls and calls[0][0] == {"from": "2026-12-01", "to": "2026-12-31"}
    assert [source["id"] for source in calls[0][1]] == [1, 2]
    assert [source["number"] for source in generated["sources"]] == [1, 2]
    assert "body" not in json.dumps(calls, ensure_ascii=False)
    expect_error(lambda: generate(item), "REVIEW_INSIGHT_PREVIEW_EXPIRED")
    print("PASS one preview generates one cited result and cannot be replayed", flush=True)

    scenario = "forged"
    forged = preview()
    expect_error(lambda: generate(forged), "REVIEW_INSIGHT_CITATION_INVALID")
    scenario = "empty"
    empty = preview()
    expect_error(lambda: generate(empty), "REVIEW_INSIGHT_INVALID_RESPONSE")
    scenario = "uncertain"
    uncertain = preview()
    expect_error(lambda: generate(uncertain), "SUMMARY_UNCERTAIN")
    scenario = "normal"
    print("PASS forged citations, empty text and uncertain transports are rejected", flush=True)

    stale = preview()
    updated = modify_entry(second["id"], EntryUpdate(
        kind="note", title="项目甲进展（修订）", body="正文不应外发。",
        event_date="2026-12-09", expected_version=second["version"],
    ))
    assert updated["version"] == second["version"] + 1
    expect_error(lambda: generate(stale), "REVIEW_INSIGHT_SOURCES_CHANGED")
    with closing(sqlite3.connect(workspace.database_path)) as connection, connection:
        connection.execute(
            "UPDATE automatic_results SET source_version = ? WHERE entry_id = ?",
            (updated["version"], second["id"]),
        )
    print("PASS a source changed after preview blocks generation", flush=True)

    filtered = preview(q="联调")
    assert filtered["total"] == 1 and filtered["sources"][0]["entry_id"] == second["id"]
    print("PASS the topic query narrows the previewed sources", flush=True)


def verify_sidecar(command, root) -> None:
    data = root / "侧车资料库"
    data.mkdir()
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.execute("PRAGMA user_version = 0")
    with backend(command, data) as port:
        call(port, "POST", ROUTE + "/preview", dict(RANGE), expect=401, authorized=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "x"},
             expect=401, authorized=False)
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "侧车联调记录", "body": "正文不应外发。",
            "event_date": "2026-12-03",
        }, expect=201)
        with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection, connection:
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, "
                "status, result, is_private, updated_at) "
                "VALUES (?, ?, ?, 'ready', ?, 0, ?)",
                (str(uuid4()), note["id"], note["version"],
                 json.dumps({"summary": "侧车联调", "keywords": ["联调"],
                             "tags": ["复盘"], "category": "工作"},
                            ensure_ascii=False),
                 "2026-12-12T12:00:00.000000Z"),
            )
        preview = call(port, "POST", ROUTE + "/preview", dict(RANGE))
        assert preview["total"] == 1
        assert preview["sources"][0]["entry_id"] == note["id"]
        assert "body" not in json.dumps(preview, ensure_ascii=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "missing"},
             expect=410)
    print("PASS bundled HTTP router authenticates review routes and reads local sources",
          flush=True)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("command", nargs="?")
    target = Path(__file__).with_name("main.py")
    if parser.parse_args().command:
        target = Path(parser.parse_args().command).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    # A workspace-relative scratch directory keeps test runs working under the
    # desktop sandbox, whose platform temp area may not be writable.
    with TemporaryDirectory(
        prefix="zhiji-report-insights-test-", dir=Path(__file__).parent
    ) as directory:
        root = Path(directory)
        verify_transport()
        verify_workflow(root)
        verify_sidecar(command, root)
