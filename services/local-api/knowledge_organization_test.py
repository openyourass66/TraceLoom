"""Verify knowledge folders, v19 migration and journal snapshots."""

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
from knowledge_organization import INBOX_ID
from workspace_test import backend, call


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
        connection.execute("DROP TABLE automatic_consent")
        connection.execute("""
            CREATE TABLE automatic_consent (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                profile_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                since TEXT NOT NULL,
                categories TEXT NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO automatic_consent VALUES "
            "(1, 'legacy-profile', 'legacy-fingerprint', '2026-12-01T00:00:00.000000Z', '[]')"
        )
        connection.execute("PRAGMA user_version = 19")
        connection.commit()
    return note_id, journal_id


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    attachment = root / "附件.txt"
    attachment.write_text("附件字节复用", encoding="utf-8")
    migrated_note, blank_journal = seed_v19(data)

    with backend(command, data) as port:
        folders = call(port, "GET", "/knowledge/folders")
        assert folders["inbox_id"] == INBOX_ID
        assert folders["assignments"][migrated_note] == INBOX_ID
        note = call(port, "GET", f"/entries/{migrated_note}")
        assert note["category"] is None
        assert set(note["tags"]) == {"原有标签", "学习与技术", "阅读与兴趣"}
        with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
            assert connection.execute(
                "SELECT module, profile_id FROM automatic_consent"
            ).fetchall() == [("knowledge", "legacy-profile")]
        print("PASS v19 categories migrate to knowledge tags and inbox placement", flush=True)

        created = call(
            port,
            "POST",
            "/knowledge/folders",
            {"name": "项目资料", "parent_id": INBOX_ID},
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
        assert placement["assignments"][imported["id"]] == INBOX_ID
        inbox = next(folder for folder in placement["folders"] if folder["id"] == INBOX_ID)
        assert inbox["direct_count"] == 1
        call(port, "POST", "/organization", {"action": "archive", "ids": [imported["id"]]})
        hidden = call(port, "GET", "/knowledge/folders")
        hidden_inbox = next(folder for folder in hidden["folders"] if folder["id"] == INBOX_ID)
        assert hidden_inbox["direct_count"] == 0
        print("PASS imported materials enter the inbox and archived rows leave folder counts", flush=True)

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

    with backend(command, data) as port:
        persisted = call(port, "GET", "/knowledge/folders")
        assert persisted["assignments"][migrated_note] == parent["id"]
        copy = call(port, "GET", f"/entries/{copied['id']}")
        assert copy["knowledge_copy"]["status"] == "unavailable"
        assert copy["body"] == "第二版日记正文。"
    print("PASS knowledge folders and journal snapshots persist across restart", flush=True)

    # A library already at the current version still repairs unplaced knowledge
    # entries when it is opened again.
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.execute(
            "DELETE FROM knowledge_folder_entries WHERE entry_id = ?", (imported["id"],)
        )
        connection.commit()
    open_workspace(data)
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        placed = connection.execute(
            "SELECT folder_id FROM knowledge_folder_entries WHERE entry_id = ?",
            (imported["id"],),
        ).fetchone()
    assert placed == (INBOX_ID,), placed
    print("PASS reopening a current library repairs unplaced knowledge entries", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-knowledge-organization-test-") as directory:
        verify(command, Path(directory))
