"""Verify optional knowledge folders, library migration and journal snapshots."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from entries import open_workspace, write_transaction
from workspace_test import backend, call

LEGACY_INBOX_ID = "00000000-0000-4000-8000-000000000001"


def seed_v19(data: Path) -> tuple[str, str]:
    workspace = open_workspace(data)
    note_id = str(uuid.uuid4())
    journal_id = str(uuid.uuid4())
    with write_transaction(workspace) as connection:
        stamp = "2026-12-13T00:00:00.000000Z"
        connection.execute(
            "INSERT INTO entries "
            "(id, kind, title, body, event_date, category, tags, is_private, "
            "version, created_at, updated_at, deleted_at) "
            "VALUES (?, 'note', '旧知识', '旧正文', NULL, '学习与技术', ?, 0, "
            "1, ?, ?, NULL)",
            (note_id, json.dumps(["原有标签"], ensure_ascii=False), stamp, stamp),
        )
        connection.execute(
            "INSERT INTO entry_categories (entry_id, category) VALUES (?, '阅读与兴趣')",
            (note_id,),
        )
        connection.execute(
            "INSERT INTO entries "
            "(id, kind, title, body, event_date, category, tags, is_private, "
            "version, created_at, updated_at, deleted_at) "
            "VALUES (?, 'journal', '', '第一版日记', '2026-12-13', NULL, '[]', 0, "
            "1, ?, ?, NULL)",
            (journal_id, stamp, stamp),
        )
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        for table in (
            "knowledge_copy_sources",
            "knowledge_folder_entries",
            "knowledge_folders",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 19")
        connection.commit()
    return note_id, journal_id


def verify_v24_upgrade(command: list[str], data: Path) -> None:
    with backend(command, data) as port:
        note_ids = [
            call(port, "POST", "/entries", {
                "kind": "note", "title": title, "private": private,
            }, expect=201)["id"]
            for title, private in (("旧收集箱私密资料", True), ("已整理私密资料", True), ("普通资料", False))
        ]
        assert call(port, "GET", "/knowledge/folders") == {"folders": [], "assignments": {}}
    unfiled, filed, ordinary = note_ids
    retained = str(uuid.uuid4())
    promoted = str(uuid.uuid4())
    similarly_named = str(uuid.uuid4())
    stamp = "2026-12-13T00:00:00.000000Z"
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.executemany(
            "INSERT INTO knowledge_folders VALUES (?, ?, ?, ?, ?, ?)",
            [
                (LEGACY_INBOX_ID, "收集箱", None, "inbox", stamp, stamp),
                (retained, "项目", None, None, stamp, stamp),
                (promoted, "项目", LEGACY_INBOX_ID, None, stamp, stamp),
                (similarly_named, "项目 (2)", LEGACY_INBOX_ID, None, stamp, stamp),
            ],
        )
        connection.executemany(
            "INSERT INTO knowledge_folder_entries VALUES (?, ?, ?)",
            [(unfiled, LEGACY_INBOX_ID, stamp), (filed, promoted, stamp)],
        )
        connection.execute("INSERT INTO entry_organization VALUES (?, 1, 1)", (unfiled,))
        connection.execute("PRAGMA user_version = 24")
        connection.commit()

    with backend(command, data) as port:
        folders = call(port, "GET", "/knowledge/folders")
        assert folders["assignments"] == {filed: promoted}
        assert {folder["id"]: (folder["name"], folder["parent_id"], folder["total_count"])
                for folder in folders["folders"]} == {
            retained: ("项目", None, 0),
            promoted: ("项目 (3)", None, 1),
            similarly_named: ("项目 (2)", None, 0),
        }
        for view, expected in {
            "active": {unfiled, filed, ordinary},
            "private": {unfiled, filed},
            "favorite": {unfiled},
            "archived": set(),
        }.items():
            search = call(port, "POST", "/search", {"kind": "note", "organization": view})
            assert {entry["id"] for entry in search["results"]} == expected
        assert call(port, "GET", f"/entries/{unfiled}")["private"]
        backup_file = data.parent / "v25资料库.zip"
        restore_parent = data.parent / "还原测试"
        restore_parent.mkdir()
        call(port, "POST", "/backups/create", {"path": str(backup_file), "include_private": True})
        restored = call(port, "POST", "/backups/restore", {"path": str(backup_file), "parent": str(restore_parent)})

    (migration_backup,) = (data / "backups").glob("pre-v25-*.sqlite3")
    with closing(sqlite3.connect(migration_backup)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (24,)
    with backend(command, Path(restored["path"])) as port:
        assert call(port, "GET", "/knowledge/folders") == folders
        assert call(port, "GET", f"/entries/{unfiled}")["private"]
    print("PASS v24 migration backup, folder promotion, privacy, favorites and v25 backup restore", flush=True)


def verify_folder_actions(port: int, entry_id: str) -> None:
    def create(name: str, parent_id: str | None = None) -> str:
        snapshot = call(port, "POST", "/knowledge/folders", {"name": name, "parent_id": parent_id}, expect=201)
        return next(folder["id"] for folder in snapshot["folders"]
                    if folder["name"] == name and folder["parent_id"] == parent_id)

    outer = create("待解散")
    child = create("待提升", outer)
    conflict = create("待提升")
    top_entry = call(port, "POST", "/entries", {"kind": "note", "title": "直接归属"}, expect=201)["id"]
    call(port, "POST", f"/knowledge/folders/{outer}/assign", {"ids": [top_entry]})
    call(port, "POST", f"/knowledge/folders/{child}/assign", {"ids": [entry_id]})
    call(port, "POST", f"/knowledge/folders/{outer}/dissolve", expect=409)
    before = call(port, "GET", "/knowledge/folders")
    assert before["assignments"][top_entry] == outer and before["assignments"][entry_id] == child
    call(port, "PATCH", f"/knowledge/folders/{conflict}", {"name": "重命名避让"})
    dissolved = call(port, "POST", f"/knowledge/folders/{outer}/dissolve")
    assert top_entry not in dissolved["assignments"]
    assert dissolved["assignments"][entry_id] == child
    assert next(folder for folder in dissolved["folders"] if folder["id"] == child)["parent_id"] is None

    nested = create("待删除子文件夹", child)
    call(port, "POST", f"/knowledge/folders/{nested}/assign", {"ids": [top_entry]})
    unassigned = call(port, "POST", "/knowledge/folders/unassign", {"ids": [top_entry]})
    assert top_entry not in unassigned["assignments"]
    call(port, "POST", f"/knowledge/folders/{nested}/assign", {"ids": [top_entry]})
    call(port, "POST", f"/knowledge/folders/{child}/trash", {"entry_count": 1, "subfolder_count": 1}, expect=409)
    assert {entry_id, top_entry}.isdisjoint(entry["id"] for entry in call(port, "GET", "/entries?deleted=true"))
    trashed = call(port, "POST", f"/knowledge/folders/{child}/trash", {"entry_count": 2, "subfolder_count": 1})
    assert {child, nested}.isdisjoint(folder["id"] for folder in trashed["folders"])
    assert {entry_id, top_entry}.isdisjoint(trashed["assignments"])
    search = call(port, "POST", "/search", {"kind": "note", "organization": "active"})
    assert {entry_id, top_entry}.isdisjoint(entry["id"] for entry in search["results"])
    deleted = {entry["id"]: entry["version"] for entry in call(port, "GET", "/entries?deleted=true")}
    for id_ in (entry_id, top_entry):
        call(port, "POST", f"/entries/{id_}/restore", {"expected_version": deleted[id_]})
    assert {entry_id, top_entry}.isdisjoint(call(port, "GET", "/knowledge/folders")["assignments"])
    print("PASS dissolve, rename, recursive trash, stale confirmation and unfiled restore", flush=True)


def verify(command: list[str], root: Path) -> None:
    verify_v24_upgrade(command, root / "旧版资料库")
    data = root / "资料库"
    attachment = root / "附件.txt"
    attachment.write_text("附件字节复用", encoding="utf-8")
    migrated_note, blank_journal = seed_v19(data)

    with backend(command, data) as port:
        folders = call(port, "GET", "/knowledge/folders")
        assert folders == {"folders": [], "assignments": {}}
        note = call(port, "GET", f"/entries/{migrated_note}")
        assert note["category"] is None
        assert set(note["tags"]) == {"原有标签", "学习与技术", "阅读与兴趣"}
        print("PASS v19 categories migrate to tags with optional folder placement", flush=True)

        created = call(
            port,
            "POST",
            "/knowledge/folders",
            {"name": "项目资料", "parent_id": None},
            expect=201,
        )
        parent = next(folder for folder in created["folders"] if folder["name"] == "项目资料")
        nested = call(
            port,
            "POST",
            "/knowledge/folders",
            {"name": "归档项目", "parent_id": parent["id"]},
            expect=201,
        )
        child = next(folder for folder in nested["folders"] if folder["name"] == "归档项目")
        assert child["depth"] == parent["depth"] + 1
        assigned = call(
            port,
            "POST",
            f"/knowledge/folders/{parent['id']}/assign",
            {"ids": [migrated_note]},
        )
        assert assigned["assignments"][migrated_note] == parent["id"]
        call(port, "DELETE", f"/knowledge/folders/{parent['id']}", expect=409)
        print("PASS nested folders enforce one placement and refuse non-empty deletion", flush=True)

        imported = call(
            port, "POST", "/imports", {"paths": [str(attachment)]}, expect=(200, 201)
        )[0]
        assert imported["status"] == "imported"
        placement = call(port, "GET", "/knowledge/folders")
        assert imported["id"] not in placement["assignments"]
        call(port, "POST", "/organization", {"action": "archive", "ids": [imported["id"]]}, expect=422)
        print("PASS imports start unfiled and knowledge archive actions are rejected", flush=True)

        journal = call(
            port,
            "POST",
            "/entries",
            {
                "kind": "journal",
                "title": "",
                "body": "今天整理了一条知识。",
                "event_date": "2026-12-13",
                "tags": ["生活"],
                "private": False,
            },
            expect=201,
        )
        assert journal["title"] == ""
        call(
            port,
            "POST",
            f"/entries/{journal['id']}/attachments",
            {"paths": [str(attachment)]},
            expect=200,
        )
        copied = call(
            port,
            "POST",
            "/knowledge/copies",
            {
                "journal_id": journal["id"],
                "folder_id": child["id"],
                "title": "整理方法",
                "include_summary": False,
            },
            expect=201,
        )
        assert copied["kind"] == "note" and copied["title"] == "整理方法"
        assert copied["tags"] == []
        assert copied["knowledge_copy"]["status"] == "current"
        assert copied["source_references"][0]["entry_id"] == journal["id"]
        assert copied["source_references"][0]["excerpt"] == "今天整理了一条知识。"
        journal_view = call(port, "GET", f"/entries/{journal['id']}")
        assert journal_view["knowledge_copies"][0]["entry_id"] == copied["id"]
        assert call(
            port,
            "POST",
            "/organization",
            {"action": "favorite", "ids": [journal["id"]], "scope": "knowledge"},
            expect=422,
        )["detail"] == "ORGANIZATION_SCOPE_INVALID"
        copied_attachments = call(port, "GET", f"/entries/{copied['id']}/attachments")
        source_attachments = call(port, "GET", f"/entries/{journal['id']}/attachments")
        assert copied_attachments[0]["sha256"] == source_attachments[0]["sha256"]
        assert call(port, "POST", f"/knowledge/folders/{child['id']}/assign", {"ids": [journal["id"]]}, expect=422)["detail"] == "KNOWLEDGE_SCOPE_INVALID"
        print("PASS journal copies are independent notes with source and shared attachment bytes", flush=True)

        updated_source = call(
            port,
            "PUT",
            f"/entries/{journal['id']}",
            {
                "kind": "journal",
                "title": "补充记录",
                "body": "第二版日记正文。",
                "event_date": "2026-12-13",
                "tags": ["生活"],
                "private": False,
                "expected_version": journal["version"],
            },
        )
        changed = call(port, "GET", f"/entries/{copied['id']}")
        assert changed["knowledge_copy"]["status"] == "changed"
        edited_copy = call(
            port,
            "PUT",
            f"/entries/{copied['id']}",
            {
                "kind": "note",
                "title": "整理方法",
                "body": "我在副本中补充的说明。",
                "event_date": None,
                "tags": ["知识标签"],
                "private": False,
                "expected_version": changed["version"],
            },
        )
        refreshed = call(
            port,
            "POST",
            f"/knowledge/copies/{copied['id']}/refresh",
            {"expected_version": edited_copy["version"], "include_summary": False},
        )
        assert refreshed["body"] == "第二版日记正文。"
        assert refreshed["tags"] == ["知识标签"]
        assert refreshed["knowledge_copy"]["status"] == "current"
        call(
            port,
            "POST",
            f"/entries/{journal['id']}/trash",
            {"expected_version": updated_source["version"]},
        )
        unavailable = call(port, "GET", f"/entries/{copied['id']}")
        assert unavailable["knowledge_copy"]["status"] == "unavailable"
        assert unavailable["body"] == "第二版日记正文。"
        print("PASS source changes prompt manual refresh without merging tags", flush=True)

        empty = call(
            port,
            "POST",
            "/knowledge/folders",
            {"name": "空文件夹", "parent_id": None},
            expect=201,
        )
        empty_folder = next(folder for folder in empty["folders"] if folder["name"] == "空文件夹")
        after_delete = call(port, "DELETE", f"/knowledge/folders/{empty_folder['id']}")
        assert all(folder["id"] != empty_folder["id"] for folder in after_delete["folders"])
        print("PASS empty user folders can be deleted explicitly", flush=True)
        verify_folder_actions(port, imported["id"])

    with backend(command, data) as port:
        persisted = call(port, "GET", "/knowledge/folders")
        assert persisted["assignments"][migrated_note] == parent["id"]
        assert imported["id"] not in persisted["assignments"]
        copy = call(port, "GET", f"/entries/{copied['id']}")
        assert copy["knowledge_copy"]["status"] == "unavailable"
        assert copy["body"] == "第二版日记正文。"
    print("PASS knowledge folders and journal snapshots persist across restart", flush=True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-knowledge-organization-test-") as directory:
        verify(command, Path(directory))
