"""Check local retrieval, the exact send list and citations without network calls."""

from inspect import signature
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import get_type_hints

from fastapi import HTTPException

from deepseek_summary_test import FakeConnection
from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from memories import MemoryWrite, create_memory_router
from questions import create_questions_router
from summary import SummaryBudgetRequest, SummaryStatusRequest, create_summary_router
from summary_deepseek import (
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    DeepSeekUncertain,
    answer_question,
)
from workspace_test import backend, call


def operation(router, path, method="POST"):
    return next(route.endpoint for route in router.routes
                if route.path == path and method in route.methods)


def run(router, operation_name, **body):
    handler = operation(router, f"/questions/{operation_name}")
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


def verify_transport():
    profile = DeepSeekProfile(
        token="fixture-credential", model="deepseek-flash", fingerprint="fixture",
    )
    response = {
        "status": "completed",
        "output": [{"type": "message", "role": "assistant", "content": [{
            "type": "output_text", "text": '{"insufficient":true,"paragraphs":[]}',
        }]}],
        "usage": {"input_tokens": 50, "output_tokens": 10},
    }
    connection = FakeConnection(body=response)
    source = {"id": "S2", "title": "公开来源", "excerpt": "周六举办研讨会。"}
    result = answer_question(
        profile, "什么时候举行研讨会？", [source],
        connection_factory=lambda *args, **kwargs: connection,
    )
    method, path, raw, headers = connection.request_args
    payload = json.loads(raw)
    assert method == "POST" and path == "/responses" and connection.closed
    assert headers["Authorization"] == "Bearer fixture-credential"
    assert payload["model"] == "deepseek-flash" and payload["max_output_tokens"] == 512
    assert payload["tool_choice"] == "none" and not payload.get("tools")
    assert json.loads(payload["input"]) == {"question": "什么时候举行研讨会？", "sources": [source]}
    assert result.text == '{"insufficient":true,"paragraphs":[]}' and result.estimated_microusd == 27
    print("PASS fixed DeepSeek request transmits only the question and selected source fields", flush=True)


def verify_workflow(root: Path):
    workspace = open_workspace(root / "验收资料库")
    ledger_dir = root / "共用账本"
    entry_router = create_entry_router(workspace)
    write_entry = operation(entry_router, "/entries")
    modify_entry = operation(entry_router, "/entries/{entry_id}", "PUT")
    create_memory = operation(create_memory_router(workspace), "/memories")
    trash = operation(entry_router, "/entries/{entry_id}/trash")
    version_type = get_type_hints(trash)["payload"]

    def note(title, body, **fields):
        return write_entry(EntryCreate(kind="note", title=title, body=body, **fields))

    first = note("研讨会交通", "背景说明。" * 200 + "研讨会前请乘地铁抵达。")
    second = note("读书活动", "😀 图书馆本周六下午三点举行研讨会。")
    secret = note("研讨会敏感事项", "研讨会私密原文。", private=True)
    trashed = note("研讨会废弃通知", "这份研讨会通知已进废纸篓。")
    trash(trashed["id"], version_type(expected_version=trashed["version"]))
    private_memory = create_memory(MemoryWrite(
        kind="memory", title="研讨会私密记忆", body="私密衍生材料",
        nature="fact", sources=[{"entry_id": secret["id"], "version": secret["version"]}],
    ))
    assert private_memory["private"]

    scenario = "normal"
    fingerprint = "fixture-preflight"
    calls = []
    question = "研讨会是什么时候举行？"

    def load():
        if scenario == "config unavailable":
            raise DeepSeekConfigError()
        return DeepSeekProfile(token="fixture-credential", model="deepseek-flash", fingerprint=fingerprint)

    def change_visibility(item, private):
        return modify_entry(item["id"], EntryUpdate(
            kind="note", title=item["title"], body=item["body"],
            expected_version=item["version"], private=private,
        ))

    def fake(profile, q, sources, *, send_guard):
        nonlocal second
        if scenario == "changed during handshake":
            second = change_visibility(second, True)
        with send_guard():
            calls.append((q, sources))
        if scenario == "uncertain":
            raise DeepSeekUncertain()
        if scenario == "insufficient":
            text = '{"insufficient":true,"paragraphs":[]}'
        elif scenario == "empty citations":
            text = '{"insufficient":false,"paragraphs":[{"text":"无依据","source_ids":[]}]}'
        elif scenario == "duplicate keys":
            text = '{"insufficient":true,"insufficient":false,"paragraphs":[]}'
        else:
            citation = "S99" if scenario == "forged" else sources[0]["id"]
            text = json.dumps({"insufficient": False, "paragraphs": [{
                "text": "根据资料，活动在周六下午三点举行。", "source_ids": [citation],
            }]})
        return DeepSeekResult(
            text=text, input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_questions_router(workspace, ledger_dir, load_cloud=load, generate_cloud=fake)
    summary = create_summary_router(workspace, ledger_dir)
    budget = operation(summary, "/summary/budget")
    status = operation(summary, "/summary/status")
    cloud_status = SummaryStatusRequest(mode="deepseek")

    def preview(keywords="研讨会", include_private=False):
        return run(router, "preview", question=question, keywords=keywords, include_private=include_private)

    def generate(item, identifiers):
        return run(router, "generate", preview_id=item["preview_id"], source_ids=identifiers)

    ledger_dir.touch()
    unavailable = preview()
    assert unavailable["configured"]
    assert unavailable["usage"] is None and unavailable["preview_id"] is None
    assert {item["entry_id"] for item in unavailable["sources"]} == {first["id"], second["id"]}
    assert not calls
    ledger_dir.unlink()
    print("PASS an unavailable cloud ledger leaves local candidates visible and issues no send ticket", flush=True)

    local = preview("")
    assert local["configured"] and local["preview_id"] and local["question"] == question
    assert {item["entry_id"] for item in local["sources"]} == {first["id"], second["id"]}
    for item in local["sources"]:
        entry = first if item["entry_id"] == first["id"] else second
        assert entry["body"][item["start"]:item["end"]] == item["excerpt"]
        assert "研讨会" in item["excerpt"]
    assert preview("火星表面采矿")["preview_id"] is None
    scenario = "config unavailable"
    no_cloud = preview()
    assert no_cloud["sources"] and not no_cloud["configured"] and no_cloud["preview_id"] is None
    scenario = "normal"
    expect_error(lambda: generate(local, [local["sources"][0]["id"]]), "SUMMARY_BUDGET_EXCEEDED")
    assert calls == [] and status(cloud_status)["reserved"] == 0
    print("PASS lexical retrieval, exact offsets, private and deleted exclusion, and zero-budget local preview", flush=True)

    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))
    changed = preview()
    fingerprint = "fixture-rotated"
    expect_error(lambda: generate(changed, [changed["sources"][0]["id"]]), "SUMMARY_CLOUD_CONFIG_CHANGED")
    item = preview()
    selected = next(source for source in item["sources"] if source["entry_id"] == second["id"])
    assert len(item["sources"]) > 1
    result = generate(item, [selected["id"]])
    assert result["sources"] == [selected] and not result["insufficient"]
    assert result["paragraphs"][0]["source_ids"] == [selected["id"]]
    assert calls == [(question, [{k: selected[k] for k in ("id", "title", "excerpt")}])]
    expect_error(lambda: generate(item, [selected["id"]]), "QUESTION_PREVIEW_EXPIRED")
    assert status(cloud_status)["spent"] == 90
    assert status()["spent"] == 0
    print("PASS selection is restricted to the preview and uses the same cloud ledger as summary", flush=True)

    for invalid in ("forged", "empty citations", "duplicate keys"):
        scenario = invalid
        item = preview()
        expect_error(lambda: generate(item, [item["sources"][0]["id"]]),
                     "QUESTION_CITATION_INVALID", "QUESTION_INVALID_RESPONSE")
    assert status(cloud_status)["spent"] == 360
    scenario = "insufficient"
    item = preview()
    result = generate(item, [item["sources"][0]["id"]])
    assert result["insufficient"] is True and result["paragraphs"] == []
    assert status(cloud_status)["spent"] == 450

    scenario = "changed during handshake"
    item = preview()
    selected = next(source for source in item["sources"] if source["entry_id"] == second["id"])
    count = len(calls)
    expect_error(lambda: generate(item, [selected["id"]]), "QUESTION_SOURCE_PRIVATE", "QUESTION_SOURCE_CHANGED")
    assert len(calls) == count and status(cloud_status)["reserved"] == 0
    assert all(source["entry_id"] != second["id"] for source in preview()["sources"])
    scenario = "uncertain"
    item = preview()
    expect_error(lambda: generate(item, [item["sources"][0]["id"]]), "SUMMARY_UNCERTAIN")
    assert status(cloud_status)["reserved"] == RESERVATION_MICROUSD
    print("PASS malformed or unapproved citations are rejected, no-evidence is explicit, and stale privacy and uncertain charges are handled", flush=True)

    permitted = note("个人研讨会", "私人研讨会记录", privacy_level="private")
    assert permitted["id"] not in {source["entry_id"] for source in preview()["sources"]}
    item = preview(include_private=True)
    selected = next(source for source in item["sources"] if source["entry_id"] == permitted["id"])
    assert selected["private"] and second["id"] not in {source["entry_id"] for source in item["sources"]}
    scenario = "normal"
    result = generate(item, [selected["id"]])
    assert result["sources"] == [selected]
    assert calls[-1][1] == [{key: selected[key] for key in ("id", "title", "excerpt")}]
    print("PASS opt-in private question scope, local-only exclusion and exactly selected outgoing excerpt", flush=True)


def verify_sidecar(command, root):
    with backend(command, root / "桌面接口资料库") as port:
        call(port, "POST", "/questions/preview", {"question": "报价"}, expect=401, authorized=False)
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "研讨会安排", "body": "研讨会安排在周六，地点在社区图书馆。",
        }, expect=201)
        preview = call(port, "POST", "/questions/preview", {"question": "研讨会什么时候举行？"})
        assert preview["sources"][0]["entry_id"] == note["id"]
        assert preview["sources"][0]["recorded_at"] == note["created_at"]
        assert preview["usage"]["spent"] == preview["usage"]["reserved"] == 0
    print("PASS bundled HTTP router exposes an authenticated local preview without calling DeepSeek", flush=True)


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-questions-test-") as directory:
        root = Path(directory)
        verify_transport()
        verify_workflow(root)
        verify_sidecar(command, root)
