"""Verify ordinary entry versions and v4 upgrade/restore through the sidecar."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from relationships import create_relationship_schema
from workspace_test import backend, call


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    source = root / "旧版原件.txt"
    source.write_bytes("旧库正文，可恢复检索".encode())
    digest = sha256(source.read_bytes()).hexdigest()
    original_name = f"originals/{digest[:2]}/{digest}"
    with backend(command, data) as port:
        imported = call(port, "POST", "/imports", {"paths": [str(source)]})[0]
        entry_path = f"/entries/{imported['id']}"
        entry = call(port, "GET", entry_path)

    # Remove the additive tables to stage a v4 fixture.
    database_path = data / "zhiji.sqlite3"
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("DROP TABLE report_decisions")
        connection.execute("DROP TABLE relation_dismissals")
        connection.execute("DROP TABLE memory_reviews")
        connection.execute("DROP TABLE memory_types")
        connection.execute("DROP TABLE relations")
        connection.execute("DROP TABLE entities")
        create_relationship_schema(connection)
        for action in ("insert", "update", "delete"):
            connection.execute(f"DROP TRIGGER markdown_entry_{action}")
        connection.execute("DROP TABLE markdown_pending")
        connection.execute("DROP TRIGGER entry_automatic_results_privacy")
        connection.execute("DROP TABLE automatic_results")
        connection.execute("DROP TABLE automatic_consent")
        connection.execute("DROP TABLE entry_revisions")
        connection.execute("DROP TABLE entry_attachments")
        connection.execute("DROP TABLE entry_categories")
        connection.execute("DROP TABLE categories")
        connection.execute("DROP TABLE entry_organization")
        connection.execute("DROP TRIGGER entry_cloud_audit_privacy")
        connection.execute("DROP TABLE cloud_audit_sources")
        connection.execute("DROP TABLE cloud_audit")
        connection.execute("DROP TABLE revision_private_mode")
        connection.execute("DROP TABLE entry_private_mode")
        connection.execute("DROP TABLE chat_turns")
        connection.execute("DROP TABLE chat_note_source_snapshots")
        connection.execute("DROP TABLE IF EXISTS chat_note_sources")
        connection.execute("DROP TABLE IF EXISTS linked_materials")
        connection.execute("DROP TABLE IF EXISTS knowledge_sources")
        connection.execute("DROP TABLE IF EXISTS knowledge_copy_sources")
        connection.execute("DROP TABLE IF EXISTS knowledge_folder_entries")
        connection.execute("DROP TABLE IF EXISTS knowledge_folders")
        connection.execute("PRAGMA user_version = 4")
    members = {"zhiji.sqlite3": database_path.read_bytes(), original_name: source.read_bytes()}
    manifest = {
        "format": "zhiji-backup", "format_version": 1, "data_version": 4,
        "created_at": entry["updated_at"], "files": [
            {"path": name, "size": len(data), "sha256": sha256(data).hexdigest()}
            for name, data in members.items()
        ],
    }
    v4_backup = root / "知迹 v4.zip"
    with ZipFile(v4_backup, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for name, data_bytes in members.items():
            archive.writestr(name, data_bytes)

    restore_parent = root / "恢复位置"
    restore_parent.mkdir()
    backup = root / "知迹 v14.zip"
    history_path = entry_path + "/history"
    restore_path = history_path + "/restore"
    with backend(command, data) as port:
        (before_upgrade,) = (data / "backups").glob("pre-v5-*.sqlite3")
        with closing(sqlite3.connect(before_upgrade)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (4,)
        assert call(port, "GET", entry_path) == entry
        assert call(port, "GET", history_path) == [{"version": 1, "saved_at": entry["updated_at"]}]
        call(port, "GET", history_path, expect=401, authorized=False)
        call(port, "GET", history_path + "/999", expect=404)
        assert (data / original_name).read_bytes() == source.read_bytes()
        restored_v4 = call(port, "POST", "/backups/restore", {
            "path": str(v4_backup), "parent": str(restore_parent),
        })

        journal = {
            "kind": "journal", "title": "补写日记", "body": "修订正文 🐱",
            "event_date": "2023-02-16", "category": "生活", "tags": ["补记"], "private": True,
        }
        edited = call(port, "PUT", entry_path, {**journal, "expected_version": 1})
        assert edited["version"] == 2
        assert call(port, "POST", restore_path, {"version": 1, "expected_version": 1}, expect=409)["detail"] == "VERSION_CONFLICT"
        assert [item["version"] for item in call(port, "GET", history_path)] == [2, 1]
        journal_snapshot = {**journal, "privacy_level": "local_only"}
        assert call(port, "GET", history_path + "/2")["snapshot"] == journal_snapshot
        original = call(port, "GET", history_path + "/1")["snapshot"]
        assert original["body"] == entry["body"] and original["kind"] == "note"

        restored = call(port, "POST", restore_path, {"version": 1, "expected_version": 2})
        assert restored["id"] == entry["id"] and restored["version"] == 3 and restored["private"]
        assert restored["body"] == entry["body"] and restored["event_date"] == entry["event_date"]
        assert call(port, "POST", "/search", {"q": "修订正文"})["results"] == []
        assert [item["id"] for item in call(port, "POST", "/search", {"q": "可恢复检索"})["results"]] == [entry["id"]]

        public = call(port, "PUT", entry_path, {**original, "expected_version": 3})
        assert not public["private"]
        reply = call(port, "POST", "/backups/create", {"path": str(backup)}, expect=409)
        assert reply["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        trashed = call(port, "POST", entry_path + "/trash", {"expected_version": 4})
        assert call(port, "GET", history_path + "/2")["snapshot"] == journal_snapshot
        assert call(port, "POST", restore_path, {"version": 2, "expected_version": trashed["version"]}, expect=409)["detail"] == "ENTRY_STATE_CONFLICT"
        call(port, "POST", entry_path + "/restore", {"expected_version": trashed["version"]})
        call(port, "POST", "/backups/create", {"path": str(backup), "include_private": True})
        restored_current = call(port, "POST", "/backups/restore", {
            "path": str(backup), "parent": str(restore_parent),
        })

    for restored in (restored_v4, restored_current):
        restored_path = Path(restored["path"])
        assert (restored_path / original_name).read_bytes() == source.read_bytes()
        with closing(sqlite3.connect(restored_path / "zhiji.sqlite3")) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (21,)
        with backend(command, restored_path) as port:
            assert call(port, "GET", history_path + "/1")["snapshot"] == original
            if restored is restored_current:
                assert call(port, "GET", history_path + "/2")["snapshot"] == journal_snapshot
            assert call(port, "POST", "/search", {"q": "可恢复检索"})["results"][0]["id"] == entry["id"]
    print("PASS v4 migration, history, restore, search, historical privacy, trash and legacy/current backup recovery")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-entry-history-test-") as directory:
        verify(command, Path(directory))
