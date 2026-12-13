"""Verify multi-turn plain/library chat without contacting a real model.

The test keeps the question routes installed, injects a synthetic reply, and
uses temporary workspaces.  It covers plain-mode isolation from library
retrieval, exact recent context, source privacy and invalidation, forgotten
sources, audit and shared fees, one-time/expired tickets, concurrent thread
changes, explicit deletion and restart persistence.
"""

from contextlib import closing
from inspect import signature
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import threading
from typing import get_type_hints

from chat_transport_test import (
    FakeConnection,
    FakeStreamResponse,
    PROFILE,
    USAGE,
    completed_response,
    sse,
)
import conversations
from cloud_workflow import open_cloud_ledger
from entries import (
    EntryCreate,
    EntryUpdate,
    VersionRequest,
    create_entry_router,
    open_workspace,
    read_connection,
)
from memory_candidates import _read_candidate_source
from summary import _read_checked_source
from memories import MemoryWrite, create_memory_router
from questions import create_questions_router
from questions_test import expect_error, operation
from summary_deepseek import (
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    chat_reply,
)
from workspace_test import backend, call


def chat(router, **body):
    handler = operation(router, "/questions/chat")
    argument = next(iter(signature(handler).parameters))
    model = get_type_hints(handler)[argument]
    return handler(model(**body))


def verify_workflow(root):
    workspace = open_workspace(root / "会话资料库")
    entries = create_entry_router(workspace)
    memories = create_memory_router(workspace)
    write_entry = operation(entries, "/entries")
    update_entry = operation(entries, "/entries/{entry_id}", "PUT")
    trash_entry = operation(entries, "/entries/{entry_id}/trash")
    read_entry = operation(entries, "/entries/{entry_id}", "GET")
    create_memory = operation(memories, "/memories")
    forget_memory = operation(memories, "/memories/{memory_id}/forget")

    ledger = root / "会话账本"
    store = open_cloud_ledger(ledger)
    store.set_monthly_limit(1_000_000)

    state = {
        "fingerprint": "fixture-a",
        "scenario": "normal",
        "extra": 0,
        "mutate": None,
        "started": None,
        "release": None,
    }
    calls = []

    def load():
        if state["fingerprint"] is None:
            raise DeepSeekConfigError()
        return DeepSeekProfile(
            token="fixture-token",
            model="deepseek-flash",
            fingerprint=state["fingerprint"],
        )

    def fake(profile, question, context, sources, *, send_guard, on_delta=None):
        if state["scenario"] == "progress":
            if on_delta is not None:
                on_delta("部分")
                on_delta("回答")
            state["started"].set()
            assert state["release"].wait(5)
        if state["scenario"] == "change before send":
            state["mutate"]()
        body = json.dumps(
            {"question": question, "context": context, "sources": sources},
            ensure_ascii=False,
        ).encode()
        with send_guard(body):
            calls.append({
                "question": question,
                "context": [dict(item) for item in context],
                "sources": [dict(item) for item in sources],
            })
        if state["scenario"] == "change after send":
            state["mutate"]()
        if sources:
            text = json.dumps({
                "insufficient": False,
                "paragraphs": [{"text": "资料库回答", "source_ids": [sources[0]["id"]]}],
            }, ensure_ascii=False)
        else:
            text = "普通回答：" + question + ("补" * state["extra"])
        if on_delta is not None and state["scenario"] != "progress":
            on_delta(text)
        return DeepSeekResult(
            text=text,
            input_tokens=100,
            output_tokens=50,
            cached_input_tokens=0,
            estimated_microusd=90,
        )

    router = create_questions_router(workspace, ledger, load_cloud=load, chat_reply=fake)

    def ask(mode, question, **extra):
        body = {"op": "preview", "mode": mode, "question": question}
        body.update(extra)
        if "history" not in body:
            body["history"] = False
        return chat(router, **body)

    def gen(ticket, source_ids=(), stream=False):
        return chat(
            router,
            op="generate",
            preview_id=ticket["preview_id"],
            source_ids=list(source_ids),
            stream=stream,
        )

    def settled_gen(ticket, source_ids=(), stream=False):
        before = store.get_usage()["spent"]
        result = gen(ticket, source_ids, stream)
        assert store.get_usage()["spent"] == before + 90
        return result

    def entries_in_sources(ticket):
        return {source["entry_id"] for source in ticket["sources"]}

    def audit(workflow):
        with sqlite3.connect(workspace.database_path) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT id, workflow, status, request_body, is_private "
                "FROM cloud_audit WHERE workflow = ? "
                "ORDER BY sent_at DESC, id DESC LIMIT 1",
                (workflow,),
            ).fetchone()
            source_rows = connection.execute(
                "SELECT entry_id FROM cloud_audit_sources WHERE request_id = ?",
                (row["id"],),
            ).fetchall()
        return row, [item["entry_id"] for item in source_rows]

    def audit_count():
        with sqlite3.connect(workspace.database_path) as connection:
            return connection.execute("SELECT COUNT(*) FROM cloud_audit").fetchone()[0]

    def note_sources(note_id):
        with sqlite3.connect(workspace.database_path) as connection:
            rows = connection.execute(
                "SELECT source_id FROM chat_note_sources WHERE note_id = ? "
                "ORDER BY source_id",
                (note_id,),
            ).fetchall()
        return [row[0] for row in rows]

    # Plain mode never asks the local library for excerpts, even if it receives
    # stray keyword text.
    original_find = conversations.find_question_sources

    def no_retrieval(*_args, **_kwargs):
        raise AssertionError("plain preview must not retrieve library sources")

    conversations.find_question_sources = no_retrieval
    try:
        ticket = ask("plain", "普通问题：今天怎么样？", keywords="研讨会", history=False)
    finally:
        conversations.find_question_sources = original_find
    assert ticket["preview_id"] and ticket["configured"] and ticket["usage"] is not None
    assert ticket["sources"] == [] and ticket["context"] == []
    assert calls == []

    plain = settled_gen(ticket)
    assert plain["mode"] == "plain" and len(plain["turns"]) == 1
    first = plain["turns"][0]
    assert first["blocked"] is False and first["sources"] == [] and first["paragraphs"] == []
    assert first["answer"] == "普通回答：普通问题：今天怎么样？"
    assert calls[-1]["sources"] == [] and calls[-1]["context"] == []
    thread = plain["id"]

    listing = chat(router, op="list")["threads"]
    assert listing[0]["id"] == thread
    assert listing[0]["mode"] == "plain" and listing[0]["count"] == 1
    assert listing[0]["title"] == "普通问题：今天怎么样？"
    assert chat(router, op="read", id=thread) == plain
    print("PASS plain mode skips library retrieval, stores its turn and lists/reads it", flush=True)

    ticket = ask("plain", "普通来源不应出现", history=False)
    count = len(calls)
    expect_error(lambda: gen(ticket, ["S1"]), "CHAT_SOURCE_NOT_ALLOWED")
    assert len(calls) == count

    ticket = ask("plain", "第二问", id=thread, history=True)
    assert len(ticket["context"]) == 1
    assert ticket["context"][0]["answer"] == "普通回答：普通问题：今天怎么样？"
    settled_gen(ticket)
    assert calls[-1]["context"] == ticket["context"]

    state["extra"] = 2500
    for question in ("第三问", "第四问", "第五问"):
        ticket = ask("plain", question, id=thread, history=True)
        assert len(ticket["context"]) <= 3
        assert sum(len(item["question"]) + len(item["answer"]) for item in ticket["context"]) <= 4000
        settled_gen(ticket)
        assert calls[-1]["context"] == ticket["context"]
    assert len(ticket["context"]) < 3
    state["extra"] = 0

    ticket = ask("plain", "不带历史", id=thread, history=False)
    assert ticket["context"] == []
    settled_gen(ticket)
    assert calls[-1]["context"] == []
    print("PASS recent history is exact, capped at three turns and 4000 characters, and optional", flush=True)

    note_a = write_entry(EntryCreate(
        kind="note", title="研讨会安排", body="研讨会本周六下午三点在图书馆举行。",
    ))
    note_b = write_entry(EntryCreate(
        kind="note", title="旅行计划", body="下周去杭州旅行，参观博物馆。",
    ))
    secret = write_entry(EntryCreate(
        kind="note", title="私密研讨会", body="私密研讨会内容。", private=True,
    ))
    scope_note = write_entry(EntryCreate(
        kind="note", title="湖岸路线笔记", body="湖岸路线适合清晨散步。",
    ))
    journal_shared = write_entry(EntryCreate(
        kind="journal", event_date="2026-12-13", title="湖岸路线日记",
        body="湖岸路线今天起雾了。",
    ))

    ticket = ask("library", "研讨会是什么时候？", keywords="研讨会", history=False)
    assert ticket["preview_id"] and ticket["sources"]
    assert entries_in_sources(ticket) == {note_a["id"]}
    assert secret["id"] not in entries_in_sources(ticket)
    note_scope = ask(
        "library", "湖岸路线怎么走？", keywords="湖岸路线", kind="note", history=False,
    )
    assert entries_in_sources(note_scope) == {scope_note["id"]}
    journal_scope = ask(
        "library", "湖岸路线怎么走？", keywords="湖岸路线", kind="journal", history=False,
    )
    assert entries_in_sources(journal_scope) == {journal_shared["id"]}
    exact_scope = ask(
        "library", "旅行怎么安排？", keywords="旅行", entry_id=note_b["id"], history=False,
    )
    assert entries_in_sources(exact_scope) == {note_b["id"]}
    selected = ticket["sources"][0]
    library = settled_gen(ticket, [selected["id"]], stream=False)
    assert library["mode"] == "library"
    library_turn = library["turns"][0]
    assert library_turn["answer"] == "资料库回答"
    assert library_turn["sources"] == [selected]
    assert library_turn["paragraphs"][0]["source_ids"] == [selected["id"]]
    assert calls[-1]["sources"] == [{
        "id": selected["id"], "title": selected["title"], "excerpt": selected["excerpt"],
    }]
    library_thread = library["id"]

    empty = ask("library", "火星表面采矿", keywords="火星表面采矿", history=False)
    assert empty["sources"] == [] and empty["preview_id"] is None

    ticket = ask("library", "研讨会是什么时候？", keywords="研讨会", history=False)
    expect_error(lambda: gen(ticket, [selected["id"]], stream=True), "CHAT_STREAM_NOT_ALLOWED")
    ticket = ask("library", "研讨会是什么时候？", keywords="研讨会", history=False)
    expect_error(lambda: gen(ticket, []), "CHAT_SELECTION_INVALID")
    ticket = ask("library", "研讨会是什么时候？", keywords="研讨会", history=False)
    expect_error(lambda: gen(ticket, ["S99"]), "CHAT_SELECTION_INVALID")

    expect_error(
        lambda: ask("plain", "模式不互通", id=library_thread, history=False),
        "CHAT_MODE_MISMATCH",
    )
    expect_error(
        lambda: ask("library", "模式不互通", keywords="旅行", id=thread, history=False),
        "CHAT_MODE_MISMATCH",
    )

    ticket = ask("library", "旅行去了哪里？", keywords="旅行", id=library_thread, history=True)
    assert ticket["context"] and ticket["context"][-1]["answer"] == "资料库回答"
    selected_b = ticket["sources"][0]
    assert selected_b["entry_id"] == note_b["id"]
    library_two = settled_gen(ticket, [selected_b["id"]])
    assert len(library_two["turns"]) == 2
    assert calls[-1]["context"] == ticket["context"]

    latest, latest_sources = audit("library_chat")
    assert latest["status"] == "responded" and latest["is_private"] == 1
    assert set(latest_sources) == {note_a["id"], note_b["id"]}
    request_body = json.loads(latest["request_body"])
    assert request_body["sources"] == [{
        "id": selected_b["id"], "title": selected_b["title"], "excerpt": selected_b["excerpt"],
    }]
    assert request_body["context"] == ticket["context"]
    plain_audit, plain_sources = audit("chat")
    assert plain_audit["status"] == "responded" and plain_audit["is_private"] == 1
    assert plain_sources == []
    print("PASS library sources are normal-only, citations validate, and all historical ids enter audit", flush=True)

    # Saving a turn derives a private note from the stored answer only.  A
    # multi-turn note inherits every source used by this and earlier turns.
    plain_note = chat(router, op="save_note", id=thread, index=0)
    assert plain_note["kind"] == "note" and plain_note["private"] is True
    assert plain_note["privacy_level"] == "private"
    assert plain_note["title"] == "对话：普通问题：今天怎么样？"
    assert plain_note["body"] == "普通回答：普通问题：今天怎么样？"
    assert note_sources(plain_note["id"]) == []
    assert "privacy_floor" not in plain_note

    derived_note = chat(router, op="save_note", id=library_thread, index=1)
    assert derived_note["privacy_floor"] == "private"
    assert derived_note["private"] is True and derived_note["privacy_level"] == "private"
    assert derived_note["title"] == "对话：旅行去了哪里？"
    assert derived_note["body"] == "资料库回答"
    assert "研讨会本周六" not in derived_note["body"]
    assert set(note_sources(derived_note["id"])) == {note_a["id"], note_b["id"]}
    derived_trace = read_entry(derived_note["id"])["source_references"]
    assert [reference["entry_id"] for reference in derived_trace] == [note_a["id"], note_b["id"]]
    assert all(reference["status"] == "current" for reference in derived_trace)
    assert all(reference["excerpt"] for reference in derived_trace)
    print("PASS saved chat notes stay private, inherit every used source and keep ordered trace snapshots", flush=True)

    contact_note = write_entry(EntryCreate(
        kind="note", title="脱敏联系人 user@example.com",
        body="脱敏联系邮箱 user@example.com，手机 13800138000。",
    ))
    contact_question = "脱敏联系 user@example.com 还是 13800138000？"
    ticket = ask("library", contact_question, keywords="脱敏", history=False)
    assert ticket["preview_id"] and ticket["question"] == "脱敏联系 【邮箱】 还是 【手机号】？"
    selected = ticket["sources"][0]
    assert selected["entry_id"] == contact_note["id"]
    assert selected["title"] == "脱敏联系人 【邮箱】"
    assert "user@example.com" not in selected["title"] + selected["excerpt"]
    assert "13800138000" not in selected["excerpt"]
    assert "【邮箱】" in selected["excerpt"] and "【手机号】" in selected["excerpt"]
    redacted_thread = settled_gen(ticket, [selected["id"]])["id"]
    assert calls[-1]["question"] == ticket["question"]
    assert calls[-1]["sources"] == [{
        "id": selected["id"], "title": selected["title"], "excerpt": selected["excerpt"],
    }]
    stored = chat(router, op="read", id=redacted_thread)["turns"][0]
    assert stored["question"] == contact_question
    assert stored["sources"][0]["title"] == contact_note["title"]
    assert "user@example.com" in stored["sources"][0]["excerpt"]

    ticket = ask("library", contact_question, keywords="脱敏", history=False, redact=False)
    assert ticket["question"] == contact_question
    selected = ticket["sources"][0]
    assert selected["title"] == contact_note["title"]
    settled_gen(ticket, [selected["id"]])
    assert calls[-1]["question"] == contact_question
    assert calls[-1]["sources"][0]["title"] == contact_note["title"]

    ticket = ask("plain", "联系 13800138000 可以吗？", history=False)
    assert ticket["question"] == "联系 【手机号】 可以吗？"
    redacted_plain = settled_gen(ticket)
    redacted_plain_thread = redacted_plain["id"]
    assert redacted_plain["turns"][0]["question"] == "联系 13800138000 可以吗？"
    assert "13800138000" not in redacted_plain["turns"][0]["answer"]
    assert "【手机号】" in redacted_plain["turns"][0]["answer"]
    ticket = ask("plain", "继续 user@example.com", id=redacted_plain_thread, history=True)
    assert ticket["question"] == "继续 【邮箱】"
    assert ticket["context"][0]["question"] == "联系 【手机号】 可以吗？"
    assert "13800138000" not in ticket["context"][0]["question"]
    assert "13800138000" not in ticket["context"][0]["answer"]
    settled_gen(ticket)
    assert calls[-1]["context"] == ticket["context"]

    ticket = ask("plain", "原样 13800138000", history=False, redact=False)
    assert ticket["question"] == "原样 13800138000"
    settled_gen(ticket)
    assert calls[-1]["question"] == "原样 13800138000"
    print("PASS redacted previews equal the transmitted question, sources and context while local history stays raw", flush=True)

    # A changed source blocks the whole thread and hides all derived answers.
    changed_note = {"value": write_entry(EntryCreate(
        kind="note", title="变更测试", body="变更测试原始内容。",
    ))}
    ticket = ask("library", "变更测试", keywords="变更", history=False)
    selected = ticket["sources"][0]
    changed_thread = settled_gen(ticket, [selected["id"]])["id"]
    pending = ask("library", "变更后继续", keywords="变更", id=changed_thread, history=True)

    def change_source():
        current = changed_note["value"]
        changed_note["value"] = update_entry(current["id"], EntryUpdate(
            kind="note", title=current["title"], body=current["body"] + "新增内容",
            expected_version=current["version"],
        ))

    state["scenario"] = "change before send"
    state["mutate"] = change_source
    count = len(calls)
    before = store.get_usage()["spent"]
    expect_error(lambda: gen(pending, [selected["id"]]), "QUESTION_SOURCE_CHANGED", "CHAT_THREAD_BLOCKED")
    assert len(calls) == count and store.get_usage()["spent"] == before
    state["scenario"] = "normal"

    blocked = chat(router, op="read", id=changed_thread)
    assert all(turn["blocked"] is True for turn in blocked["turns"])
    assert all(turn["answer"] == "" and turn["sources"] == [] for turn in blocked["turns"])
    expect_error(
        lambda: ask("library", "再继续", keywords="变更", id=changed_thread, history=True),
        "CHAT_THREAD_BLOCKED",
    )

    # A source that changes after dispatch is charged, but the turn is rejected.
    post_note = {"value": write_entry(EntryCreate(
        kind="note", title="发送后测试", body="发送后测试原始内容。",
    ))}
    ticket = ask("library", "发送后测试", keywords="发送后", history=False)
    selected = ticket["sources"][0]
    post_thread = settled_gen(ticket, [selected["id"]])["id"]
    pending = ask("library", "发送后继续", keywords="发送后", id=post_thread, history=True)

    def change_post_source():
        current = post_note["value"]
        post_note["value"] = update_entry(current["id"], EntryUpdate(
            kind="note", title=current["title"], body=current["body"] + "后改",
            expected_version=current["version"],
        ))

    state["scenario"] = "change after send"
    state["mutate"] = change_post_source
    before = store.get_usage()["spent"]
    count = len(calls)
    expect_error(lambda: gen(pending, [selected["id"]]), "QUESTION_SOURCE_CHANGED", "CHAT_THREAD_BLOCKED")
    assert len(calls) == count + 1 and store.get_usage()["spent"] == before + 90
    state["scenario"] = "normal"
    post_read = chat(router, op="read", id=post_thread)
    assert len(post_read["turns"]) == 1 and post_read["turns"][0]["blocked"] is True
    print("PASS changed excerpts block history before and after dispatch while settled charges remain", flush=True)

    # Privacy tightening, trash and forgotten source ranges all block.
    privacy_note = write_entry(EntryCreate(
        kind="note", title="隐私测试", body="隐私测试原始内容。",
    ))
    ticket = ask("library", "隐私测试", keywords="隐私", history=False)
    selected = ticket["sources"][0]
    privacy_thread = settled_gen(ticket, [selected["id"]])["id"]
    private_note = chat(router, op="save_note", id=privacy_thread, index=0)
    assert private_note["private"] is True and private_note["privacy_level"] == "private"
    assert note_sources(private_note["id"]) == [privacy_note["id"]]
    private_memory = create_memory(MemoryWrite(
        kind="memory", title="派生记忆", body="引用派生笔记的内容", nature="fact",
        sources=[{"entry_id": private_note["id"], "version": private_note["version"]}],
    ))
    assert private_memory["privacy_level"] == "private"

    updated = update_entry(privacy_note["id"], EntryUpdate(
        kind="note", title=privacy_note["title"], body=privacy_note["body"],
        private=True, expected_version=privacy_note["version"],
    ))
    assert updated["version"] == privacy_note["version"] + 1

    upgraded_note = read_entry(private_note["id"])
    upgraded_memory = read_entry(private_memory["id"])
    assert upgraded_note["private"] is True and upgraded_note["privacy_level"] == "local_only"
    assert upgraded_note["version"] > private_note["version"]
    assert upgraded_note["source_references"][0]["status"] == "changed"
    assert upgraded_note["source_references"][0]["excerpt"] == privacy_note["body"]
    assert upgraded_memory["private"] is True and upgraded_memory["privacy_level"] == "local_only"
    assert upgraded_memory["version"] > private_memory["version"]
    assert upgraded_note["privacy_floor"] == "local_only"
    expect_error(
        lambda: _read_checked_source(
            workspace, private_note["id"], private_note["version"], "deepseek", True,
        ), "SUMMARY_SOURCE_PRIVATE",
    )
    with read_connection(workspace) as connection:
        expect_error(
            lambda: _read_candidate_source(
                connection, upgraded_note["id"], upgraded_note["version"], 0, 1, True,
            ), "CANDIDATE_SOURCE_PRIVATE",
        )
    expect_error(
        lambda: chat(router, op="save_note", id=privacy_thread, index=0),
        "CHAT_THREAD_BLOCKED",
    )
    expect_error(
        lambda: update_entry(private_note["id"], EntryUpdate(
            kind="note", title=upgraded_note["title"], body=upgraded_note["body"],
            privacy_level="normal", expected_version=upgraded_note["version"],
        )),
        "DERIVED_PRIVACY_REQUIRED",
    )

    privacy_read = chat(router, op="read", id=privacy_thread)
    assert all(turn["blocked"] is True for turn in privacy_read["turns"])
    expect_error(
        lambda: ask("library", "隐私继续", keywords="隐私", id=privacy_thread, history=True),
        "CHAT_THREAD_BLOCKED",
    )
    assert chat(router, op="delete", id=privacy_thread) == {"ok": True}
    assert note_sources(private_note["id"]) == [privacy_note["id"]]
    assert read_entry(private_note["id"])["privacy_level"] == "local_only"
    expect_error(lambda: chat(router, op="read", id=privacy_thread), "CHAT_THREAD_NOT_FOUND")
    print("PASS derived notes and memories upgrade to local_only, reject downgrades and survive thread deletion", flush=True)

    # An ordinary memory can itself have been selected for a library chat.
    origin = write_entry(EntryCreate(kind="note", title="链路起点", body="原始摘录"))
    bridge = create_memory(MemoryWrite(
        kind="memory", title="青瓷展览", body="青瓷展览在周五举办。", nature="fact",
        sources=[{"entry_id": origin["id"], "version": origin["version"]}],
    ))
    ticket = ask("library", "展览日期", keywords="青瓷展览", history=False)
    chosen = next(item for item in ticket["sources"] if item["entry_id"] == bridge["id"])
    linked = settled_gen(ticket, [chosen["id"]])["id"]
    downstream = chat(router, op="save_note", id=linked, index=0)
    chat(router, op="delete", id=linked)
    update_entry(origin["id"], EntryUpdate(
        kind="note", title=origin["title"], body=origin["body"],
        privacy_level="local_only", expected_version=origin["version"],
    ))
    assert read_entry(downstream["id"])["privacy_floor"] == "local_only"
    print("PASS source to memory to note promotion after thread deletion", flush=True)

    trash_note = write_entry(EntryCreate(
        kind="note", title="删除测试", body="删除测试原始内容。",
    ))
    ticket = ask("library", "删除测试", keywords="删除", history=False)
    selected = ticket["sources"][0]
    trash_thread = settled_gen(ticket, [selected["id"]])["id"]
    trash_entry(trash_note["id"], VersionRequest(expected_version=trash_note["version"]))
    assert all(turn["blocked"] is True for turn in chat(router, op="read", id=trash_thread)["turns"])

    forget_note = write_entry(EntryCreate(
        kind="note", title="遗忘测试", body="遗忘测试原始内容。",
    ))
    ticket = ask("library", "遗忘测试", keywords="遗忘", history=False)
    selected = ticket["sources"][0]
    forget_thread = settled_gen(ticket, [selected["id"]])["id"]
    forget_trace = chat(router, op="save_note", id=forget_thread, index=0)
    memory = create_memory(MemoryWrite(
        kind="memory", title="遗忘测试记忆", body="派生内容", nature="fact",
        sources=[{
            "entry_id": selected["entry_id"],
            "version": selected["version"],
            "start": selected["start"],
            "end": selected["end"],
        }],
    ))
    forget_memory(memory["id"], VersionRequest(expected_version=memory["version"]))
    forgotten_trace = read_entry(forget_trace["id"])["source_references"][0]
    assert forgotten_trace["status"] == "forgotten"
    assert forgotten_trace["excerpt"] is None
    assert all(turn["blocked"] is True for turn in chat(router, op="read", id=forget_thread)["turns"])
    expect_error(
        lambda: ask("library", "遗忘继续", keywords="遗忘", id=forget_thread, history=True),
        "CHAT_THREAD_BLOCKED",
    )
    fresh = ask("library", "遗忘测试", keywords="遗忘", history=False)
    assert not any(s["entry_id"] == forget_note["id"] for s in fresh["sources"])
    print("PASS privacy tightening, trash and forgotten source ranges block remaining history", flush=True)

    # Concurrent preview tickets against one thread: only the first may append.
    ticket = ask("plain", "并发第一问", history=False)
    concurrent_thread = settled_gen(ticket)["id"]
    first_ticket = ask("plain", "并发第二问", id=concurrent_thread, history=False)
    second_ticket = ask("plain", "并发第三问", id=concurrent_thread, history=False)
    assert first_ticket["preview_id"] and second_ticket["preview_id"]
    settled_gen(first_ticket)
    count = len(calls)
    expect_error(lambda: gen(second_ticket), "CHAT_THREAD_CHANGED")
    assert len(calls) == count

    expired = ask("plain", "过期测试", history=False)
    settled_gen(expired)
    expect_error(lambda: gen(expired), "CHAT_PREVIEW_EXPIRED")

    canceled = ask("plain", "取消测试", history=False)
    assert chat(router, op="cancel", preview_id=canceled["preview_id"]) == {"ok": True}
    expect_error(lambda: gen(canceled), "CHAT_PREVIEW_EXPIRED")

    state["scenario"] = "progress"
    state["started"] = threading.Event()
    state["release"] = threading.Event()
    progress_ticket = ask("plain", "进度测试", history=False)
    generated = {}

    def run_generate():
        try:
            generated["value"] = gen(progress_ticket, stream=True)
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertion below
            generated["error"] = error

    worker = threading.Thread(target=run_generate)
    worker.start()
    assert state["started"].wait(5)
    assert chat(router, op="progress", preview_id=progress_ticket["preview_id"]) == {"text": "部分回答"}
    state["release"].set()
    worker.join(10)
    assert "error" not in generated and generated["value"]["mode"] == "plain"
    expect_error(
        lambda: chat(router, op="progress", preview_id=progress_ticket["preview_id"]),
        "CHAT_PREVIEW_EXPIRED",
    )
    state["scenario"] = "normal"
    expect_error(
        lambda: chat(router, op="progress", preview_id="00000000-0000-0000-0000-000000000000"),
        "CHAT_PREVIEW_EXPIRED",
    )
    print("PASS expired, canceled, concurrent and in-flight progress tickets are one-use", flush=True)

    # Only explicitly selected web snippets enter the preview and outbound payload.
    from unittest.mock import patch
    from online_search import Lookup
    lookup = operation(router, "/questions/web")
    with patch("online_search.search_wikipedia", return_value=[
        dict(title="Public reference", url="https://example.org/1", text="Lookup example 13800138000"),
        dict(title="Other result", url="https://example.org/2", text="NEVER_SELECTED"),
    ]) as search:
        hits = lookup(Lookup(query="research test@example.org", source="en"))
        assert "test@example.org" not in search.call_args.args[0]
    expect_error(lambda: ask("plain", "联网", web_ids=["stale"]), "ONLINE_SOURCE_EXPIRED")
    for online_mode in ("plain", "library"):
        ticket = ask(online_mode, "旅行", keywords="旅行", web_ids=[hits[0]["id"]])
        assert "Lookup example" in ticket["question"] and "[外网1]" in ticket["question"]
        assert "NEVER_SELECTED" not in ticket["question"] and "13800138000" not in ticket["question"]
        assert bool(ticket["sources"]) == (online_mode == "library")
        selected_ids = [s["id"] for s in ticket["sources"]][:1]
        saved = settled_gen(ticket, selected_ids)
        assert calls[-1]["question"] == ticket["question"]
        stored = chat(router, op="read", id=saved["id"])["turns"][0]
        assert "https://example.org/1" in stored["question"] and "Lookup example" not in stored["question"]
        assert "NEVER_SELECTED" not in str(stored)
    print("PASS selected web context, privacy, audit preview parity and separate local citations", flush=True)

    # Profile rotation is rejected before any provider call.
    ticket = ask("plain", "配置变更", history=False)
    state["fingerprint"] = "fixture-b"
    count = len(calls)
    expect_error(lambda: gen(ticket), "SUMMARY_CLOUD_CONFIG_CHANGED")
    assert len(calls) == count
    state["fingerprint"] = "fixture-a"

    state["fingerprint"] = None
    unavailable = ask("plain", "未配置模型", history=False)
    assert unavailable["configured"] is False and unavailable["preview_id"] is None
    state["fingerprint"] = "fixture-a"

    # Explicit deletion keeps audit records and removes only the whole thread.
    pending_delete = ask("plain", "删除前预览", id=concurrent_thread, history=False)
    before_audit = audit_count()
    assert chat(router, op="delete", id=concurrent_thread) == {"ok": True}
    assert concurrent_thread not in {item["id"] for item in chat(router, op="list")["threads"]}
    expect_error(lambda: chat(router, op="read", id=concurrent_thread), "CHAT_THREAD_NOT_FOUND")
    expect_error(lambda: gen(pending_delete), "CHAT_THREAD_NOT_FOUND")
    assert audit_count() == before_audit

    # Restart preserves completed threads and blocked status; old tickets expire.
    workspace_restarted = open_workspace(root / "会话资料库")
    restarted = create_questions_router(
        workspace_restarted, ledger, load_cloud=load, chat_reply=fake,
    )
    assert library_thread in {item["id"] for item in chat(restarted, op="list")["threads"]}
    assert len(chat(restarted, op="read", id=library_thread)["turns"]) == 2
    assert all(turn["blocked"] is True for turn in chat(restarted, op="read", id=changed_thread)["turns"])
    pending = chat(router, op="preview", mode="plain", question="重启前预览", history=False)
    expect_error(
        lambda: chat(restarted, op="generate", preview_id=pending["preview_id"], source_ids=[], stream=False),
        "CHAT_PREVIEW_EXPIRED",
    )
    print("PASS delete retains audit and restart preserves history and blocked state", flush=True)

    # Backup restoration must preserve the historical source, even after chat deletion.
    command = [sys.executable, str(Path(__file__).with_name("main.py"))]
    with backend(command, workspace.data_dir) as port:
        archive = root / "来源关联.zip"
        call(port, "POST", "/backups/create", {"path": str(archive), "include_private": True})
        restored = call(port, "POST", "/backups/restore", {
            "path": str(archive), "parent": str(root),
        })
    with backend(command, Path(restored["path"])) as port:
        call(port, "POST", "/questions/chat", {"op": "delete", "id": library_thread})
        call(port, "PUT", f"/entries/{note_a['id']}", {
            "kind": "note", "title": note_a["title"], "body": note_a["body"],
            "expected_version": note_a["version"], "privacy_level": "local_only",
        })
        protected = call(port, "GET", f"/entries/{derived_note['id']}")
        assert protected["privacy_floor"] == "local_only"
        assert protected["version"] == derived_note["version"] + 1
    print("PASS restored multi-turn note inherits a prior turn's privacy after chat deletion", flush=True)


def verify_sidecar(command, root):
    with backend(command, root / "桌面会话资料库") as port:
        call(port, "POST", "/questions/chat", {"op": "list"}, expect=401, authorized=False)
        for invalid in ({"body": "forged"}, {"privacy_level": "normal"}, {"index": -1}, {"index": True}):
            call(port, "POST", "/questions/chat", {
                "op": "save_note", "id": "11111111-1111-4111-8111-111111111111", "index": 0, **invalid,
            }, expect=422)
        listing = call(port, "POST", "/questions/chat", {"op": "list"})
        assert listing == {"threads": []}
    print("PASS bundled HTTP router exposes authenticated chat listing", flush=True)


def verify_stream_accounting(root):
    """Stream one synthetic reply through the real router and transport.

    The mock connection exercises the actual SSE parser, workspace storage,
    private audit row and shared daily token ledger in one end-to-end turn.
    """

    with TemporaryDirectory(dir=root, prefix="stream-accounting-") as directory:
        base = Path(directory)
        workspace = open_workspace(base / "lib")
        ledger = open_cloud_ledger(base)
        ledger.set_monthly_limit(1_000_000, daily_limit=1_000_000)
        connection = FakeConnection(FakeStreamResponse([
            sse(
                "response.output_text.delta",
                {"type": "response.output_text.delta", "delta": delta},
            )
            for delta in ("测试", "🪴")
        ] + [
            sse(
                "response.completed",
                {
                    "type": "response.completed",
                    "response": completed_response("测试🪴"),
                },
            ),
        ]))

        def reply(*args, **kwargs):
            return chat_reply(
                *args,
                connection_factory=lambda *factory_args, **factory_kwargs: connection,
                **kwargs,
            )

        router = create_questions_router(
            workspace, base, load_cloud=lambda: PROFILE, chat_reply=reply,
        )
        ticket = chat(router, op="preview", mode="plain", question="合成文本", history=False)
        result = chat(
            router,
            op="generate",
            preview_id=ticket["preview_id"],
            source_ids=[],
            stream=True,
        )
        assert result["turns"][0]["answer"] == "测试🪴"
        assert connection.requests == 1
        with closing(workspace.connect()) as db:
            audit = db.execute(
                "SELECT is_private, request_body FROM cloud_audit",
            ).fetchone()
            assert audit[0] == 1 and audit[1] == connection.request_args[2].decode()
        usage = ledger.get_usage()
        assert usage["tokens_day"]["input_tokens"] == USAGE["input_tokens"]
    print(
        "PASS end-to-end mock SSE, private audit, daily tokens, "
        "actual stored UTF-8 reply",
        flush=True,
    )


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-conversations-test-") as directory:
        root = Path(directory)
        verify_workflow(root)
        verify_sidecar(command, root)
        verify_stream_accounting(root)
