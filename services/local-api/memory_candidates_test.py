"""Verify source snapshots, forget rules, and the fixed cloud flow offline."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from deepseek_summary_test import FakeConnection
from entries import (
    EntryCreate, EntryUpdate, VersionRequest, create_entry_router, open_workspace, read_connection,
)
from memories import MemoryLockRequest, MemoryUpdate, MemoryWrite, create_memory_router
from memory_candidates import (
    MemoryCandidateGenerateRequest,
    MemoryCandidatePreviewRequest,
    create_memory_candidates_router,
)
from questions_test import expect_error, operation
from redaction import EMAIL_MARKER, ID_CARD_MARKER, PHONE_MARKER
from summary import SummaryBudgetRequest, SummaryStatusRequest, create_summary_router
from summary_deepseek import DeepSeekConfigError, DeepSeekProfile, DeepSeekResult, suggest_memory
from workspace_test import backend, call


PROFILE = DeepSeekProfile(token="fixture-token", model="deepseek-flash", fingerprint="fixture")
TEXT = "前言\r\n😀第一段长期信息。\r\n第二段保留信息。"
CANDIDATE = {"title": "重要事项", "body": "保留原文要点。"}


def verify_transport():
    connection = FakeConnection(body={
        "status": "completed",
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": '{"candidate":null}'},
        ]}],
        "usage": {"input_tokens": 50, "output_tokens": 10},
    })
    result = suggest_memory(
        PROFILE, "公开笔记", "😀第一段", connection_factory=lambda *a, **kw: connection,
    )
    method, path, raw, _ = connection.request_args
    payload = json.loads(raw)
    assert method == "POST" and path == "/responses" and connection.closed
    assert payload["text"]["format"] == {"type": "json_object"}
    assert payload["tool_choice"] == "none" and not payload.get("tools")
    assert json.loads(payload["input"]) == {"title": "公开笔记", "excerpt": "😀第一段"}
    assert result.text == '{"candidate":null}'


def verify_workflow(root):
    workspace = open_workspace(root / "资料库")
    entries = create_entry_router(workspace)
    memories = create_memory_router(workspace)
    read_entry = operation(entries, "/entries/{entry_id}", "GET")
    write_entry = operation(entries, "/entries")
    update_entry = operation(entries, "/entries/{entry_id}", "PUT")
    create_memory = operation(memories, "/memories")
    update_memory = operation(memories, "/memories/{memory_id}", "PUT")
    lock_memory = operation(memories, "/memories/{memory_id}/lock")
    forget_memory = operation(memories, "/memories/{memory_id}/forget")
    note = write_entry(EntryCreate(kind="note", title="公开笔记", body=TEXT))
    journal = write_entry(EntryCreate(kind="journal", title="日记", body=TEXT, event_date="2026-12-12"))
    secret = write_entry(EntryCreate(kind="note", title="私密笔记", body=TEXT, private=True))
    first = TEXT.index("😀")
    last = TEXT.index("\r\n第二段")
    calls = []
    response = {"candidate": CANDIDATE}
    before_send = None
    configured = True

    def load():
        if not configured:
            raise DeepSeekConfigError()
        return PROFILE

    def fake(profile, title, excerpt, *, send_guard):
        assert profile == PROFILE
        if before_send is not None:
            before_send()
        with send_guard():
            calls.append((title, excerpt))
        return DeepSeekResult(
            text=json.dumps(response), input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_memory_candidates_router(workspace, load_cloud=load, generate_cloud=fake)
    preview_operation = operation(router, "/memory-candidates/preview")
    generate_operation = operation(router, "/memory-candidates/generate")
    summary = create_summary_router(workspace)
    budget = operation(summary, "/summary/budget")
    status = operation(summary, "/summary/status")
    cloud = SummaryStatusRequest(mode="deepseek")

    def preview(entry=note, start=first, end=last, allow_private=False):
        return preview_operation(MemoryCandidatePreviewRequest(
            entry_id=entry["id"], version=entry["version"], start=start, end=end,
            allow_private=allow_private,
        ))

    def generate(item):
        return generate_operation(MemoryCandidateGenerateRequest(preview_id=item["preview_id"]))

    def memory_payload(source, model=MemoryWrite, **fields):
        return model(kind="memory", nature="inference", sources=[{
            key: source[key] for key in ("entry_id", "version", "start", "end")
        }], **fields)

    item = preview()
    source = item["source"]
    assert source["excerpt"] == TEXT[first:last] and source["version"] == note["version"]
    expect_error(lambda: generate(item), "SUMMARY_BUDGET_EXCEEDED")
    assert not calls and status(cloud)["reserved"] == 0
    expect_error(lambda: preview(secret), "CANDIDATE_SOURCE_PRIVATE")
    expect_error(lambda: preview(note, first, first), "CANDIDATE_INVALID_RANGE")
    expect_error(lambda: preview(note, first, len(TEXT) + 1), "CANDIDATE_INVALID_RANGE")
    assert preview(journal)["source"]["entry_id"] == journal["id"]
    configured = False
    local = preview()
    assert local["source"] == source and local["preview_id"] is None and not local["configured"]
    configured = True
    print("PASS exact Unicode excerpt, journal support, private source and invalid bounds, zero-budget preview")

    original = create_memory(memory_payload(source, title="原有记忆", body="保留"))
    locked = lock_memory(original["id"], MemoryLockRequest(
        expected_version=original["version"], locked=True,
    ))
    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))
    item = preview()
    result = generate(item)
    assert result["candidate"] == CANDIDATE and result["source"] == source
    assert calls == [(note["title"], TEXT[first:last])]
    assert status(cloud)["spent"] == 90
    assert read_entry(locked["id"]) == locked
    with read_connection(workspace) as connection:
        assert connection.execute("SELECT count(*) FROM memory_state").fetchone()[0] == 1
    expect_error(lambda: generate(item), "CANDIDATE_PREVIEW_EXPIRED")
    saved = create_memory(memory_payload(source, **result["candidate"]))
    assert saved["id"] != locked["id"] and read_entry(locked["id"]) == locked
    assert saved["memory"]["sources"] == [source]
    response = {"candidate": None}
    assert generate(preview())["candidate"] is None
    response = {"candidate": {**CANDIDATE, "source": "model-invented"}}
    expect_error(lambda: generate(preview()), "CANDIDATE_INVALID_RESPONSE")
    print("PASS shared cloud ledger, one-use preview, no automatic save, locked memory and source attribution")

    response = {"candidate": CANDIDATE}
    redacted = write_entry(EntryCreate(
        kind="note",
        title="联系 test@example.com",
        body="电话+86 138-0013-8000，证110101199003071234",
    ))
    redaction_preview = preview_operation(MemoryCandidatePreviewRequest(
        entry_id=redacted["id"], version=redacted["version"],
        start=0, end=len(redacted["body"]),
    ))
    assert redaction_preview["source"]["title"] == redacted["title"]
    assert redaction_preview["source"]["excerpt"] == redacted["body"]
    assert redaction_preview["outbound"]["title"].count(EMAIL_MARKER) == 1
    assert PHONE_MARKER in redaction_preview["outbound"]["excerpt"]
    assert ID_CARD_MARKER in redaction_preview["outbound"]["excerpt"]
    for private_value in ("test@example.com", "138-0013-8000", "110101199003071234"):
        assert private_value not in json.dumps(
            {"title": redaction_preview["outbound"]["title"],
             "excerpt": redaction_preview["outbound"]["excerpt"]}
        )
    redaction_result = generate(redaction_preview)
    assert redaction_result["source"] == redaction_preview["source"]
    assert calls[-1] == (
        redaction_preview["outbound"]["title"],
        redaction_preview["outbound"]["excerpt"],
    )
    raw_preview = preview_operation(MemoryCandidatePreviewRequest(
        entry_id=redacted["id"], version=redacted["version"],
        start=0, end=len(redacted["body"]), redact=False,
    ))
    assert raw_preview["outbound"]["title"] == redacted["title"]
    assert raw_preview["outbound"]["excerpt"] == redacted["body"]
    generate(raw_preview)
    assert calls[-1] == (redacted["title"], redacted["body"])
    print("PASS candidate preview keeps the raw source, exposes redacted outbound and dispatches the same text")

    moved = update_memory(saved["id"], memory_payload(
        preview(journal)["source"], MemoryUpdate, **CANDIDATE, expected_version=saved["version"],
    ))
    pending = preview()

    def forget():
        forget_memory(moved["id"], VersionRequest(expected_version=moved["version"]))

    before_send = forget
    count = len(calls)
    expect_error(lambda: generate(pending), "CANDIDATE_FORGOTTEN")
    assert len(calls) == count and status(cloud)["reserved"] == 0
    expect_error(lambda: preview(note, first + 1, last + 1), "CANDIDATE_FORGOTTEN")
    expect_error(lambda: preview(journal), "CANDIDATE_FORGOTTEN")
    assert preview(note, last, len(TEXT))["source"]["excerpt"] == TEXT[last:]
    assert read_entry(note["id"])["body"] == TEXT
    changed = update_entry(note["id"], EntryUpdate(
        kind="note", title=note["title"], body=TEXT + "新增内容", expected_version=note["version"],
    ))
    expect_error(preview, "CANDIDATE_SOURCE_CHANGED")
    assert preview(changed)["source"]["version"] == changed["version"]
    print("PASS forget blocks historical overlap at dispatch, allows adjacent ranges and keeps originals readable")

    pending = preview(changed)
    before_send = None
    update_entry(changed["id"], EntryUpdate(
        kind="note", title=changed["title"], body=changed["body"], private=True,
        expected_version=changed["version"],
    ))
    expect_error(lambda: generate(pending), "CANDIDATE_SOURCE_PRIVATE")
    assert len(calls) == count and status(cloud)["reserved"] == 0
    print("PASS making a previewed source private blocks dispatch without using the budget")

    one_time = write_entry(EntryCreate(kind="note", title="逐次授权来源", body=TEXT, privacy_level="private"))
    expect_error(lambda: preview(one_time), "CANDIDATE_SOURCE_PRIVATE")
    expect_error(lambda: preview(secret, allow_private=True), "CANDIDATE_SOURCE_PRIVATE")
    response = {"candidate": CANDIDATE}
    consent = preview(one_time, allow_private=True)
    cancel = operation(router, "/memory-candidates/cancel")
    assert cancel(MemoryCandidateGenerateRequest(preview_id=consent["preview_id"])) == {"canceled": True}
    expect_error(lambda: generate(consent), "CANDIDATE_PREVIEW_EXPIRED")
    candidate = generate(preview(one_time, allow_private=True))
    derived = create_memory(memory_payload(candidate["source"], **candidate["candidate"]))
    assert derived["private"]
    print("PASS candidate consent is revocable and a saved derivative inherits the source restriction")


def verify_sidecar(command, root):
    with backend(command, root / "服务接口资料库") as port:
        path = "/memory-candidates/preview"
        call(port, "POST", path, {}, expect=401, authorized=False)
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "来源", "body": TEXT,
        }, expect=201)
        start = TEXT.index("😀")
        payload = {"entry_id": note["id"], "version": note["version"], "start": start, "end": start + 2}
        item = call(port, "POST", path, payload)
        assert item["source"]["excerpt"] == "😀第"
        assert item["usage"]["spent"] == item["usage"]["reserved"] == 0
    print("PASS authenticated sidecar preview without a real cloud request")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-memory-candidates-test-") as directory:
        verify_transport()
        verify_workflow(Path(directory))
        verify_sidecar(command, Path(directory))
