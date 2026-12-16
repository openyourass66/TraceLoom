"""Verify the fixed duplicate-check API against an isolated workspace.

Run from the project root with ``python services/local-api/duplicate_test.py``.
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
from duplicate import create_duplicate_router
from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from summary import SummaryBudgetRequest, create_summary_router
from summary_deepseek import (
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    duplicate_check,
)
from workspace_test import backend, call

ROUTE = "/automatic-organization/duplicates"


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
            "text": '{"duplicates":[]}',
        }]}],
        "usage": {"input_tokens": 50, "output_tokens": 10},
    }
    connection = FakeConnection(body=response)
    document = {
        "entry": {"title": "联调记录", "excerpt": "完成联调。"},
        "candidates": [{"entry_id": "c1", "title": "联调记录副本", "excerpt": "完成联调。"}],
    }
    result = duplicate_check(
        profile, document,
        connection_factory=lambda *args, **kwargs: connection,
    )
    method, path, raw, headers = connection.request_args
    payload = json.loads(raw)
    assert method == "POST" and path == "/responses" and connection.closed
    assert headers["Authorization"] == "Bearer fixture-credential"
    assert payload["model"] == "deepseek-flash" and payload["max_output_tokens"] == 600
    assert payload["tool_choice"] == "none" and not payload.get("tools")
    assert payload["text"] == {"format": {"type": "json_object"}}
    assert json.loads(payload["input"]) == document
    assert result.estimated_microusd == 27
    print("PASS fixed duplicate request transmits only the entry and candidates", flush=True)


def verify_workflow(root: Path) -> None:
    workspace = open_workspace(root / "查重资料库")
    ledger_dir = root / "查重账本"
    entry_router = create_entry_router(workspace)
    write_entry = operation(entry_router, "/entries")
    modify_entry = operation(entry_router, "/entries/{entry_id}", "PUT")

    def note(title, body, **extra):
        return write_entry(EntryCreate(
            kind="note", title=title, body=body, event_date="2026-12-03", **extra,
        ))

    entry = note("项目甲联调记录", "今天和项目甲完成接口联调。")
    copy = note("项目甲联调记录副本", "今天和项目甲完成接口联调，已存档。")
    note("旅行计划", "周末去山里走一走。")

    scenario = "normal"
    fingerprint = "fixture-preflight"
    calls = []

    def load():
        if scenario == "config unavailable":
            raise DeepSeekConfigError()
        return DeepSeekProfile(
            token="fixture-credential", model="deepseek-flash", fingerprint=fingerprint,
        )

    def fake(profile, document, *, send_guard):
        with send_guard():
            calls.append(document)
        if scenario == "invalid":
            text = '{"duplicates":[{"entry_id":"forged","level":"exact","reason":"伪造"}]}'
        elif scenario == "empty":
            text = ""
        else:
            text = json.dumps({"duplicates": [{
                "entry_id": copy["id"], "level": "near", "reason": "同一联调记录的副本",
            }]}, ensure_ascii=False)
        return DeepSeekResult(
            text=text, input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_duplicate_router(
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
    assert [item["entry_id"] for item in no_cloud["candidates"]] == [copy["id"]]
    assert calls == []
    print("PASS an unconfigured duplicate model still lists local candidates", flush=True)

    scenario = "normal"
    zero = preview()
    assert zero["configured"] and zero["preview_id"]
    expect_error(lambda: generate(zero), "SUMMARY_BUDGET_EXCEEDED")
    assert calls == []
    print("PASS zero budget rejects duplicate checks before any cloud call", flush=True)

    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))
    item = preview()
    assert [candidate["entry_id"] for candidate in item["candidates"]] == [copy["id"]]
    assert item["estimated_points"] > 0 and item["usage"] is not None

    fingerprint = "fixture-rotated"
    expect_error(lambda: generate(item), "SUMMARY_CLOUD_CONFIG_CHANGED")
    fingerprint = "fixture-preflight"
    print("PASS only title-similar local candidates are previewed", flush=True)

    generated = generate(item)
    assert generated["duplicates"] == [{
        "entry_id": copy["id"], "title": "项目甲联调记录副本",
        "level": "near", "reason": "同一联调记录的副本",
    }]
    assert generated["candidates"] == 1 and generated["usage"]["reserved"] == 0
    assert calls and calls[0]["entry"]["title"] == "项目甲联调记录"
    assert calls[0]["candidates"][0]["entry_id"] == copy["id"]
    assert "body" not in json.dumps(calls, ensure_ascii=False)
    expect_error(lambda: generate(item), "DUPLICATE_PREVIEW_EXPIRED")
    print("PASS one preview checks once and cannot be replayed", flush=True)

    scenario = "invalid"
    expect_error(lambda: generate(preview()), "DUPLICATE_INVALID_RESPONSE")
    scenario = "empty"
    expect_error(lambda: generate(preview()), "DUPLICATE_INVALID_RESPONSE")
    scenario = "normal"
    print("PASS forged candidate ids and empty text are rejected", flush=True)

    private = note("私密联调记录", "仅限本机。", privacy_level="private")
    expect_error(
        lambda: run(router, ROUTE + "/preview", entry_id=private["id"]),
        "DUPLICATE_SOURCE_PRIVATE",
    )
    blank = note("空正文", "   ")
    expect_error(
        lambda: run(router, ROUTE + "/preview", entry_id=blank["id"]),
        "DUPLICATE_SOURCE_EMPTY",
    )
    unique = note("完全独特的标题", "没有相近资料。")
    assert run(router, ROUTE + "/preview", entry_id=unique["id"])["preview_id"] is None
    print("PASS private, blank and candidate-free sources issue no send ticket", flush=True)

    stale = preview()
    updated = modify_entry(entry["id"], EntryUpdate(
        kind="note", title="项目甲联调记录", body="联调改到下周一。",
        event_date="2026-12-03", expected_version=entry["version"],
    ))
    assert updated["version"] == entry["version"] + 1
    expect_error(lambda: generate(stale), "DUPLICATE_SOURCE_CHANGED")
    print("PASS a source changed after preview blocks generation", flush=True)

    fresh = run(router, ROUTE + "/preview", entry_id=updated["id"])
    note("项目甲联调记录（新记录）", "又一份记录。")
    expect_error(lambda: generate(fresh), "DUPLICATE_CANDIDATES_CHANGED")
    print("PASS a changed candidate set after preview blocks generation", flush=True)


def verify_sidecar(command, root) -> None:
    data = root / "侧车查重资料库"
    data.mkdir()
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.execute("PRAGMA user_version = 0")
    with backend(command, data) as port:
        call(port, "POST", ROUTE + "/preview", {"entry_id": "missing"},
             expect=401, authorized=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "x"},
             expect=401, authorized=False)
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "侧车查重记录", "body": "今天完成联调。",
            "event_date": "2026-12-03",
        }, expect=201)
        call(port, "POST", "/entries", {
            "kind": "note", "title": "侧车查重记录副本", "body": "今天完成联调。",
            "event_date": "2026-12-03",
        }, expect=201)
        preview = call(port, "POST", ROUTE + "/preview", {"entry_id": note["id"]})
        assert len(preview["candidates"]) == 1
        assert "body" not in json.dumps(preview, ensure_ascii=False)
        call(port, "POST", ROUTE + "/generate", {"preview_id": "missing"},
             expect=410)
    print("PASS bundled HTTP router authenticates duplicate routes and reads local candidates",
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
        prefix="zhiji-duplicate-test-", dir=Path(__file__).parent
    ) as directory:
        root = Path(directory)
        verify_transport()
        verify_workflow(root)
        verify_sidecar(command, root)