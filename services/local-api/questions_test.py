"""Check local retrieval, the exact send list and citations without network calls."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from inspect import signature
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import get_type_hints
from unittest.mock import patch
import uuid

from fastapi import HTTPException

from deepseek_summary_test import FakeConnection
from entries import (
    EntryCreate,
    EntryUpdate,
    VersionRequest,
    create_entry_router,
    insert_entry,
    open_workspace,
    read_connection,
    write_transaction,
)
from memories import MemoryWrite, create_memory_router
from question_search import find_question_sources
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
    scope_note = note("湖岸路线笔记", "湖岸路线适合清晨散步。")
    journal_shared = write_entry(EntryCreate(
        kind="journal", event_date="2026-12-13", title="湖岸路线日记", body="湖岸路线今天起雾了。",
    ))
    secret = note("研讨会敏感事项", "研讨会私密原文。", private=True)
    trashed = note("研讨会废弃通知", "这份研讨会通知已进废纸篓。")
    trash(trashed["id"], version_type(expected_version=trashed["version"]))
    private_memory = create_memory(MemoryWrite(
        kind="memory", title="研讨会私密记忆", body="私密衍生材料",
        nature="fact", sources=[{"entry_id": secret["id"], "version": secret["version"]}],
    ))
    assert private_memory["private"]

    rain = note("雨声笔记", "雨声让人安静。")
    short_question = find_question_sources(workspace, "我记录过哪些关于雨的事情？")
    assert [item["entry_id"] for item in short_question] == [rain["id"]], short_question
    assert short_question[0]["excerpt"] == "雨声让人安静。"
    print("PASS single-character questions fall back to literal retrieval", flush=True)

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

    def preview(keywords="研讨会", include_private=False, **extra):
        return run(
            router,
            "preview",
            question=question,
            keywords=keywords,
            include_private=include_private,
            **extra,
        )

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
    journal_preview = preview("湖岸路线", kind="journal")
    assert {item["entry_id"] for item in journal_preview["sources"]} == {journal_shared["id"]}
    note_preview = preview("湖岸路线", kind="note")
    assert {item["entry_id"] for item in note_preview["sources"]} == {scope_note["id"]}
    exact_preview = preview(entry_id=first["id"])
    assert {item["entry_id"] for item in exact_preview["sources"]} == {first["id"]}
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

    contact = note(
        "脱敏联系人 user@example.com",
        "脱敏联系邮箱 user@example.com，手机 13800138000。",
    )
    contact_question = "脱敏联系 user@example.com 还是 13800138000？"
    item = run(router, "preview", question=contact_question, keywords="脱敏")
    assert item["question"] == "脱敏联系 【邮箱】 还是 【手机号】？"
    source = next(source for source in item["sources"] if source["entry_id"] == contact["id"])
    assert source["title"] == "脱敏联系人 【邮箱】"
    assert "user@example.com" not in source["title"] + source["excerpt"]
    assert "13800138000" not in source["excerpt"]
    assert "【邮箱】" in source["excerpt"] and "【手机号】" in source["excerpt"]
    result = generate(item, [source["id"]])
    assert calls[-1][0] == item["question"]
    assert calls[-1][1] == [{
        "id": source["id"], "title": source["title"], "excerpt": source["excerpt"],
    }]
    assert result["sources"][0]["title"] == contact["title"]
    assert "user@example.com" in result["sources"][0]["excerpt"]
    print("PASS previews and the exact questioned excerpts are redacted before transmission", flush=True)

    item = run(
        router, "preview", question=contact_question, keywords="脱敏", redact=False,
    )
    assert item["question"] == contact_question
    source = next(source for source in item["sources"] if source["entry_id"] == contact["id"])
    assert source["title"] == contact["title"]
    generate(item, [source["id"]])
    assert calls[-1][0] == contact_question
    assert calls[-1][1] == [{
        "id": source["id"], "title": contact["title"], "excerpt": source["excerpt"],
    }]
    print("PASS disabled redaction keeps the original question and source text", flush=True)


def verify_save_note(root: Path):
    workspace = open_workspace(root / "问答保存资料库")
    ledger_dir = root / "问答保存账本"
    entry_router = create_entry_router(workspace)
    summary = create_summary_router(workspace, ledger_dir)
    write_entry = operation(entry_router, "/entries")
    modify_entry = operation(entry_router, "/entries/{entry_id}", "PUT")
    get_entry = operation(entry_router, "/entries/{entry_id}", "GET")
    trash = operation(entry_router, "/entries/{entry_id}/trash")
    version_type = get_type_hints(trash)["payload"]
    memory_router = create_memory_router(workspace)
    create_memory = operation(memory_router, "/memories")
    forget_memory = operation(memory_router, "/memories/{memory_id}/forget")
    budget = operation(summary, "/summary/budget")
    status = operation(summary, "/summary/status")
    cloud_status = SummaryStatusRequest(mode="deepseek")

    def note(title, body, **fields):
        return write_entry(EntryCreate(kind="note", title=title, body=body, **fields))

    question = "研讨会什么时候在哪里举行？"
    answer = "根据资料，研讨会周六下午三点在社区图书馆举行。"
    first = note("保存来源一", "研讨会将在周六举行，详情稍后公布。")
    second = note("保存来源二", "研讨会在社区图书馆举行。")
    budget(SummaryBudgetRequest(mode="deepseek", monthly_limit=1_000_000))

    scenario = "normal"
    calls = []

    def load():
        return DeepSeekProfile(
            token="fixture-credential", model="deepseek-flash", fingerprint="fixture-save",
        )

    def fake(profile, q, sources, *, send_guard):
        with send_guard():
            calls.append((q, sources))
        if scenario == "insufficient":
            text = '{"insufficient":true,"paragraphs":[]}'
        else:
            text = json.dumps({"insufficient": False, "paragraphs": [{
                "text": answer, "source_ids": [sources[0]["id"]],
            }]})
        return DeepSeekResult(
            text=text, input_tokens=100, output_tokens=50,
            cached_input_tokens=0, estimated_microusd=90,
        )

    router = create_questions_router(
        workspace, ledger_dir, load_cloud=load, generate_cloud=fake,
    )

    def preview():
        return run(router, "preview", question=question, keywords="研讨会")

    def generate(item):
        return run(
            router, "generate", preview_id=item["preview_id"],
            source_ids=[source["id"] for source in item["sources"]],
        )

    def note_sources(note_id):
        with read_connection(workspace) as connection:
            rows = connection.execute(
                "SELECT source_id FROM chat_note_sources WHERE note_id = ? "
                "ORDER BY source_id",
                (note_id,),
            ).fetchall()
        return [row[0] for row in rows]

    item = preview()
    assert {source["entry_id"] for source in item["sources"]} == {first["id"], second["id"]}
    generated = generate(item)
    assert generated["save_id"]
    assert len(generated["paragraphs"]) == 1
    assert len(generated["paragraphs"][0]["source_ids"]) == 1
    assert len(generated["sources"]) == 2

    spent_before = status(cloud_status)["spent"]
    calls_before = len(calls)
    saved = run(router, "save-note", save_id=generated["save_id"])
    assert saved["kind"] == "note" and saved["private"] is True
    assert saved["title"] == f"问答：{question}" and saved["body"] == answer
    assert saved["privacy_level"] == "private"
    assert saved["privacy_floor"] == "private"
    assert note_sources(saved["id"]) == sorted(
        {source["entry_id"] for source in generated["sources"]}
    )
    assert len(note_sources(saved["id"])) == 2
    traced = get_entry(saved["id"])["source_references"]
    assert [reference["entry_id"] for reference in traced] == [
        source["entry_id"] for source in generated["sources"]
    ]
    for reference, source in zip(traced, generated["sources"]):
        entry = first if source["entry_id"] == first["id"] else second
        assert reference["title"] == source["title"]
        assert reference["version"] == source["version"]
        assert reference["start"] == source["start"]
        assert reference["end"] == source["end"]
        assert reference["excerpt"] == source["excerpt"] == entry["body"][source["start"]:source["end"]]
        assert reference["recorded_at"] == entry["created_at"]
        assert reference["current_version"] == source["version"]
        assert reference["status"] == "current"
    assert status(cloud_status)["spent"] == spent_before
    assert len(calls) == calls_before
    print("PASS a successful answer saves one private note with every selected source and a complete trace snapshot", flush=True)

    legacy_source = note("旧版引用来源", "旧版引用来源内容")
    legacy_note = note("旧版转存笔记", "旧版转存正文")
    with write_transaction(workspace) as connection:
        connection.execute(
            "INSERT INTO chat_note_sources (note_id, source_id) VALUES (?, ?)",
            (legacy_note["id"], legacy_source["id"]),
        )
    legacy = get_entry(legacy_note["id"])["source_references"]
    assert legacy == [{
        "entry_id": legacy_source["id"],
        "title": legacy_source["title"],
        "version": None,
        "start": None,
        "end": None,
        "excerpt": None,
        "recorded_at": legacy_source["created_at"],
        "current_version": legacy_source["version"],
        "status": "legacy",
    }]
    print("PASS a v17 id-only note stays openable as a legacy reference without a fabricated snapshot", flush=True)

    multi_source = note("多段来源", "第一段内容。第二段内容。")
    first_snapshot = {
        "entry_id": multi_source["id"], "version": multi_source["version"],
        "start": 0, "end": 5, "excerpt": "第一段内容", "title": multi_source["title"],
    }
    second_snapshot = {**first_snapshot, "start": 6, "end": 11, "excerpt": "第二段内容"}
    with write_transaction(workspace) as connection:
        multi_note = insert_entry(connection, EntryCreate(
            kind="note", title="同一原文的两处证据", privacy_level="private",
        ), source_snapshots=(first_snapshot, second_snapshot, first_snapshot))
        assert connection.execute(
            "SELECT COUNT(*) FROM chat_note_sources WHERE note_id=?", (multi_note["id"],),
        ).fetchone()[0] == 1
    references = get_entry(multi_note["id"])["source_references"]
    assert [(ref["start"], ref["excerpt"]) for ref in references] == [
        (0, "第一段内容"), (6, "第二段内容"),
    ]
    print("PASS different excerpts in one source retain ordered snapshots and share the privacy link", flush=True)

    expect_error(
        lambda: run(router, "save-note", save_id=generated["save_id"]),
        "QUESTION_SAVE_EXPIRED",
    )
    expect_error(
        lambda: run(router, "save-note", save_id=str(uuid.uuid4())),
        "QUESTION_SAVE_EXPIRED",
    )
    scenario = "insufficient"
    no_evidence = generate(preview())
    assert no_evidence["insufficient"] is True and no_evidence["save_id"] is None
    scenario = "normal"
    print("PASS duplicate, missing and insufficient answers cannot be saved as notes", flush=True)

    expired = generate(preview())["save_id"]
    with patch("questions.QUESTION_SAVE_TTL_SECONDS", -1):
        expect_error(lambda: run(router, "save-note", save_id=expired), "QUESTION_SAVE_EXPIRED")

    @contextmanager
    def fail_before_commit(workspace):
        with write_transaction(workspace) as connection:
            yield connection
            raise sqlite3.OperationalError("simulated write failure")

    retry_id = generate(preview())["save_id"]
    with patch("questions.write_transaction", fail_before_commit):
        try:
            run(router, "save-note", save_id=retry_id)
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("failed transaction reported success")

    def attempt(_):
        try:
            return run(router, "save-note", save_id=retry_id)["privacy_floor"]
        except HTTPException as error:
            return error.detail

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["QUESTION_SAVE_EXPIRED", "private"]
    with read_connection(workspace) as connection:
        # Saved answer, successful retry, legacy link and multiple-excerpt note.
        assert connection.execute("SELECT COUNT(DISTINCT note_id) FROM chat_note_sources").fetchone()[0] == 4
    print("PASS expiry, retry after rollback and concurrent single-use save", flush=True)

    ticket = generate(preview())["save_id"]
    first = modify_entry(first["id"], EntryUpdate(
        kind="note", title=first["title"], body=first["body"] + "补充说明。",
        expected_version=first["version"],
    ))
    changed = next(
        reference for reference in get_entry(saved["id"])["source_references"]
        if reference["entry_id"] == first["id"]
    )
    saved_first = next(source for source in generated["sources"] if source["entry_id"] == first["id"])
    assert changed["status"] == "changed"
    assert changed["version"] == saved_first["version"]
    assert changed["current_version"] == first["version"]
    assert changed["excerpt"] == saved_first["excerpt"]
    expect_error(
        lambda: run(router, "save-note", save_id=ticket),
        "QUESTION_SOURCE_CHANGED",
    )
    print("PASS a source changed after generation blocks saving while the saved note keeps a marked old snapshot", flush=True)

    ticket = generate(preview())["save_id"]
    second = modify_entry(second["id"], EntryUpdate(
        kind="note", title=second["title"], body=second["body"],
        expected_version=second["version"], private=True,
    ))
    assert second["privacy_level"] == "local_only"
    expect_error(
        lambda: run(router, "save-note", save_id=ticket),
        "QUESTION_SOURCE_PRIVATE",
    )
    tightened = get_entry(saved["id"])
    assert tightened["privacy_level"] == "local_only"
    assert tightened["privacy_floor"] == "local_only"
    assert tightened["version"] > saved["version"]
    print("PASS tightened sources block saving and also tighten an already saved question note", flush=True)

    trash(second["id"], version_type(expected_version=second["version"]))
    trashed_reference = next(
        reference for reference in get_entry(saved["id"])["source_references"]
        if reference["entry_id"] == second["id"]
    )
    assert trashed_reference["status"] == "unavailable"
    assert trashed_reference["excerpt"] == next(
        source for source in generated["sources"] if source["entry_id"] == second["id"]
    )["excerpt"]
    print("PASS a trashed source is marked unavailable while its saved excerpt remains traceable", flush=True)

    forget_body = "遗忘追踪原始内容"
    forget_source = note("遗忘追踪来源", forget_body)
    forget_trace = note("遗忘追踪笔记", "引自遗忘追踪")
    with write_transaction(workspace) as connection:
        connection.execute(
            "INSERT INTO chat_note_sources (note_id, source_id) VALUES (?, ?)",
            (forget_trace["id"], forget_source["id"]),
        )
        connection.execute(
            "INSERT INTO chat_note_source_snapshots "
            "(note_id, source_id, position, version, start, end, excerpt, title) "
            "VALUES (?, ?, 0, ?, 0, ?, ?, ?)",
            (
                forget_trace["id"],
                forget_source["id"],
                forget_source["version"],
                len(forget_body),
                forget_body,
                forget_source["title"],
            ),
        )
    forgotten_memory = create_memory(MemoryWrite(
        kind="memory", title="遗忘追踪记忆", body="派生遗忘内容", nature="fact",
        sources=[{
            "entry_id": forget_source["id"],
            "version": forget_source["version"],
            "start": 0,
            "end": len(forget_body),
        }],
    ))
    forget_memory(
        forgotten_memory["id"],
        VersionRequest(expected_version=forgotten_memory["version"]),
    )
    forgotten_reference = get_entry(forget_trace["id"])["source_references"][0]
    assert forgotten_reference["status"] == "forgotten"
    assert forgotten_reference["excerpt"] is None
    assert "遗忘追踪原始内容" not in json.dumps(forgotten_reference, ensure_ascii=False)
    print("PASS a forgotten source range hides its saved excerpt while keeping the reference row", flush=True)


def verify_time_and_fallback_retrieval(root: Path):
    workspace = open_workspace(root / "时间与兜底检索库")
    entry_router = create_entry_router(workspace)
    write_entry = operation(entry_router, "/entries")

    def journal(event_date, title, body, **fields):
        return write_entry(EntryCreate(
            kind="journal", event_date=event_date, title=title, body=body, **fields,
        ))

    today = date(2026, 12, 15)
    old_journal = journal("2026-12-01", "十二月初", "321321")
    recent_coffee = journal("2026-12-10", "手冲记录", "早上试了耶加雪菲咖啡，酸甜平衡。")
    recent_plain = journal("2026-12-14", "3213213", "3213213")
    private_recent = journal("2026-12-15", "私密心情", "今天很累不想说话。", private=True)
    journal("2026-12-15", "空白日记", "   ")

    # 1. Pure relative-time review question picks public entries within the last 7 days.
    weekly = find_question_sources(
        workspace, "最近一周我在关注什么？", kind="journal", today=today,
    )
    assert [item["entry_id"] for item in weekly] == [recent_plain["id"], recent_coffee["id"]], weekly
    assert all(item["entry_id"] != private_recent["id"] for item in weekly)
    assert all(item["entry_id"] != old_journal["id"] for item in weekly)

    # 2. Time + topic narrows within the time window first.
    weekly_coffee = find_question_sources(
        workspace, "最近一周我关于咖啡写了什么？", kind="journal", today=today,
    )
    assert [item["entry_id"] for item in weekly_coffee] == [recent_coffee["id"]], weekly_coffee

    # 3. Empty date window (today has only private + blank entries) falls back to recent public entries.
    today_fallback = find_question_sources(
        workspace, "今天写了什么？", kind="journal", today=today,
    )
    assert [item["entry_id"] for item in today_fallback] == [
        recent_plain["id"], recent_coffee["id"], old_journal["id"],
    ], today_fallback

    # 4. Open-ended non-time question with no lexical hit falls back to recent public entries.
    open_ended = find_question_sources(
        workspace, "我以前有过哪些相似想法？", kind="journal", today=today,
    )
    assert [item["entry_id"] for item in open_ended] == [
        recent_plain["id"], recent_coffee["id"], old_journal["id"],
    ], open_ended

    # 5. Explicit keywords stay strict and return empty when nothing matches.
    strict_empty = find_question_sources(
        workspace, "最近一周我在关注什么？", keywords="火星表面采矿", kind="journal", today=today,
    )
    assert strict_empty == [], strict_empty

    # 6. Empty scope (no public notes exist) still returns empty.
    empty_notes = find_question_sources(
        workspace, "最近一周我在关注什么？", kind="note", today=today,
    )
    assert empty_notes == [], empty_notes
    print("PASS relative-time window retrieval, topic narrowing, recent fallback and strict keywords", flush=True)


def verify_sidecar(command, root):
    with backend(command, root / "桌面接口资料库") as port:
        call(port, "POST", "/questions/preview", {"question": "报价"}, expect=401, authorized=False)
        save_id = str(uuid.uuid4())
        call(port, "POST", "/questions/save-note", {"save_id": save_id}, expect=401, authorized=False)
        call(port, "POST", "/questions/save-note", {
            "save_id": save_id, "body": "伪造正文",
        }, expect=422)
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
        verify_time_and_fallback_retrieval(root)
        verify_save_note(root)
        verify_sidecar(command, root)
