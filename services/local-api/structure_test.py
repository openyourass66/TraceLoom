"""Verify the fixed structured-extraction API against an isolated workspace.

Run from the project root with ``python services/local-api/structure_test.py``.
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

from fastapi import HTTPException

from deepseek_summary_test import FakeConnection
from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from structure import create_structure_router
from summary import SummaryBudgetRequest, create_summary_router
from summary_deepseek import (
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    structure_extract,
)
from workspace_test import backend, call

ROUTE = "/automatic-organization/extraction"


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
            "text": '{"people":[],"events":[],"places":[],"tasks":[]}',
        }]}],
        "usage": {"input_tokens": 50, "output_tokens": 10},
    }
    connection = FakeConnection(body=response)
    result = structure_extract(
        profile, "联调记录", "今天和项目甲完成联调。",
        connection_factory=lambda *args, **kwargs: connection,
    )
    method, path, raw, headers = connection.request_args
    payload = json.loads(raw)
    assert method == "POST" and path == "/responses" and connection.closed
    assert headers["Authorization"] == "Bearer fixture-credential"
    assert payload["model"] == "deepseek-flash" and payload["max_output_tokens"] == 800
    assert payload["tool_choice"] == "none" and not payload.get("tools")
    assert payload["text"] == {"format": {"type": "json_object"}}
    assert json.loads(payload["input"]) == {"title": "联调记录", "excerpt": "今天和项目甲完成联调。"}
    assert result.estimated_microusd == 27
    print("PASS fixed extraction request transmits only the title and excerpt", flush=True)


def verify_workflow(root: Path) -> None:
    workspace = open_workspace(root / "结构化资料库")
    ledger_dir = root / "结构化账本"
    entry_router = create_entry_router(workspace)
    write_entry = operation(entry_router, "/entries")
    modify_entry = operation(entry_router, "/entries/{entry_id}", "PUT")

    def note(title, body, **extra):
        return write_entry(EntryCreate(
            kind="note", title=title, body=body, event_date="2026-12-03", **extra,
        ))

    entry = note("项目甲联调记录", "今天和项目甲完成接口联调，约定周五复查。")

    scenario = "normal"
    fingerprint = "fixture-preflight"
    calls = []

    def load():
        if scenario == "config unavailable":
            raise DeepSeekConfigError()
        return DeepSeekProfile(
            token="fixture-credential", model="deepseek-flash", fingerprint=fingerprint,
        )

    def fake(profile, title, excerpt, *, send_guard):
        with send_guard():
            calls.append((title, excerpt))
        if scenario == "invalid":
            text = '{"people":["项目甲"],"events":[],"places":[],"tasks":[],"extra":1}'
        elif scenario == "bad-date":
            text = '{"people":[],"events":[{"date":"2026-13-40","text":"联调"}],"places":[],"tasks":[]}'
        elif scenario == "null-date":
            text = '{"people":[],"events":[{"date":null,"text":"联调"}],"places":[],"tasks":[]}'
        elif scenario == "fenced":
            text = '```json\n{"people":["周岚"],"events":[],"places":[],"tasks":[]}\n```'
        elif scenario == "task-objects":
            text = ('{"people":[],"events":[],"places":[],'
                    '"tasks":[{"date":"","text":"上线对账脚本"}]}')
        elif scenario == "empty":
            text = ""
        else:
            text = json.dumps({
                "people": ["项目甲"],
                "events": [{"date": "2026-12-03", "text": "完成接口联调"}],
                "places": ["会议室"],
                "tasks": ["周五复查"],
            }, ensure_ascii=False)
        return DeepSeekResult(
            text=text, input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_structure_router(
        workspace, ledger_dir, load_cloud=load, generate_cloud=fake,
    )
    summary = create_summary_router(workspace, ledger_dir)
    budget = operation(summary, "/summary/budget")

    def preview(**extra):
        return run(router, ROUTE + "/preview", entry_id=entry["id"], **extra)

    def generate(item):
        return run(router, ROUTE + "/generate", preview_id=item["preview_id"])

    scenario = "config unavailable"
    no_cloud = preview()
    assert not no_cloud["configured"] and no_cloud["preview_id"] is None
    assert no_cloud["title"] == "项目甲联调记录" and no_cloud["excerpt"].startswith("今天")
    assert calls == []
    print("PASS an unconfigured extraction model still shows the local excerpt", flush=True)

    scenario = "normal"
    zero = preview()
    assert zero["configured"] and zero["preview_id"]
    expect_error(lambda: generate(zero), "SUMMARY_BUDGET_EXCEEDED")
    assert calls == []
    print("PASS zero budget rejects extraction before any cloud call", flush=True)

    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))
    item = preview()
    assert item["title"] == "项目甲联调记录" and item["version"] == entry["version"]
    assert item["estimated_points"] > 0 and item["usage"] is not None
    assert item["provider"] == "DeepSeek"

    fingerprint = "fixture-rotated"
    expect_error(lambda: generate(item), "SUMMARY_CLOUD_CONFIG_CHANGED")
    fingerprint = "fixture-preflight"
    print("PASS a rotated fingerprint blocks generation", flush=True)

    generated = generate(item)
    assert generated["people"] == ["项目甲"]
    assert generated["events"] == [{"date": "2026-12-03", "text": "完成接口联调"}]
    assert generated["places"] == ["会议室"]
    assert generated["tasks"] == ["周五复查"]
    assert generated["title"] == "项目甲联调记录"
    assert generated["usage"]["reserved"] == 0
    assert calls == [("项目甲联调记录", "今天和项目甲完成接口联调，约定周五复查。")]
    assert "body" not in json.dumps(calls, ensure_ascii=False)
    expect_error(lambda: generate(item), "EXTRACTION_PREVIEW_EXPIRED")
    print("PASS one preview extracts once and cannot be replayed", flush=True)

    scenario = "invalid"
    expect_error(lambda: generate(preview()), "EXTRACTION_INVALID_RESPONSE")
    scenario = "bad-date"
    expect_error(lambda: generate(preview()), "EXTRACTION_INVALID_RESPONSE")
    scenario = "null-date"
    null_day = generate(preview())
    assert null_day["events"] == [{"date": "", "text": "联调"}]
    scenario = "fenced"
    fenced = generate(preview())
    assert fenced["people"] == ["周岚"]
    scenario = "task-objects"
    shaped = generate(preview())
    assert shaped["tasks"] == ["上线对账脚本"]
    scenario = "empty"
    expect_error(lambda: generate(preview()), "EXTRACTION_INVALID_RESPONSE")
    scenario = "normal"
    print("PASS malformed, extra-keyed and empty responses are rejected", flush=True)

    private = note("私密记录", "仅限本机。", privacy_level="private")
    expect_error(
        lambda: run(router, ROUTE + "/preview", entry_id=private["id"]),
        "EXTRACTION_SOURCE_PRIVATE",
    )
    blank = note("空正文", "   ")
    expect_error(
        lambda: run(router, ROUTE + "/preview", entry_id=blank["id"]),
        "EXTRACTION_SOURCE_EMPTY",
    )
    print("PASS private and blank sources are refused locally", flush=True)

    stale = preview()
    updated = modify_entry(entry["id"], EntryUpdate(
        kind="note", title="项目甲联调记录", body="联调已改为下周一。",
        event_date="2026-12-03", expected_version=entry["version"],
    ))
    assert updated["version"] == entry["version"] + 1
    expect_error(lambda: generate(stale), "EXTRACTION_SOURCE_CHANGED")
    print("PASS a source changed after preview blocks generation", flush=True)

    long_body = "长" * 5_000
    long_entry = note("长文", long_body)
    wide = run(router, ROUTE + "/preview", entry_id=long_entry["id"])
    assert len(wide["excerpt"]) == 4000
    print("PASS the previewed excerpt is capped at 4,000 characters", flush=True)


def verify_sidecar(command, root) -> None:
    data = root / "侧车结构化资料库"
    data.mkdir()
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.execute("PRAGMA user_version = 0")
    with backend(command, data) as port:
        call(port, "POST", ROUTE + "/preview", {"entry_id": "missing"},
             expect=401, authorized=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "x"},
             expect=401, authorized=False)
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "侧车结构化记录", "body": "今天完成联调。",
            "event_date": "2026-12-03",
        }, expect=201)
        preview = call(port, "POST", ROUTE + "/preview", {"entry_id": note["id"]})
        assert preview["title"] == "侧车结构化记录"
        assert preview["excerpt"] == "今天完成联调。"
        assert "body" not in json.dumps(preview, ensure_ascii=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "missing"},
             expect=410)
    print("PASS bundled HTTP router authenticates extraction routes and reads local text",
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
        prefix="zhiji-structure-test-", dir=Path(__file__).parent
    ) as directory:
        root = Path(directory)
        verify_transport()
        verify_workflow(root)
        verify_sidecar(command, root)
