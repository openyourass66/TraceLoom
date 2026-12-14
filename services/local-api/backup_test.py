"""Exercise complete backup and restore through a source or packaged sidecar."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from zipfile import ZipFile

from memory_test import seed_v2
from workspace_test import TOKEN, backend, call


def verify(command: list[str], root: Path) -> None:
    data = root / "使用中的资料库"
    parent = root / "恢复位置"
    parent.mkdir()
    marker = parent / "保留.txt"
    marker.write_text("existing", encoding="utf-8")
    backup = root / "完整 备份.zip"
    backup.write_bytes(b"previous backup")
    payload = {"path": str(backup)}
    source = root / "原件 原文.md"
    source_bytes = b"\xef\xbb\xbf" + "# 备份测试原件\r\n\r\n原始中文数据\r\n".encode()
    source.write_bytes(source_bytes)
    digest = sha256(source_bytes).hexdigest()
    object_name = f"originals/{digest[:2]}/{digest}"
    original = data / object_name

    with backend(command, data) as port:
        def request(method, path, body=None, **expectation):
            return call(port, method, path, body, **expectation)

        def restore(path, **expectation):
            return request("POST", "/backups/restore", {
                "path": str(path), "parent": str(parent),
            }, **expectation)

        request("POST", "/backups/create", payload, expect=401, authorized=False)
        restore(backup, expect=401, authorized=False)
        result = request("POST", "/imports", {"paths": [str(source)]})[0]
        entry_path = f"/entries/{result['id']}"
        entry = request("GET", entry_path)
        source_ref = {"entry_id": entry["id"], "version": entry["version"], "start": 0, "end": 3}
        memory_draft = {
            "kind": "memory", "title": "记忆备份测试", "body": "首版记忆",
            "nature": "fact", "sources": [source_ref],
        }
        memory = request("POST", "/memories", memory_draft, expect=201)
        memory_path = f"/memories/{memory['id']}"
        updated = request("PUT", memory_path, {
            **memory_draft, "body": "修订后的记忆正文", "expected_version": memory["version"],
        })
        assert updated["version"] > memory["version"]
        history = request("GET", memory_path + "/history")
        forgotten = request("POST", "/memories", {
            **memory_draft, "title": "已遗忘的测试记忆",
        }, expect=201)
        request("POST", f"/memories/{forgotten['id']}/forget", {"expected_version": forgotten["version"]})
        entity = request("POST", "/relationships/entity-create", {"kind": "person", "name": "备份测试人物"})
        endpoint = {"kind": "entity", "id": entity["id"]}
        relation = request("POST", "/relationships/create", {
            "from": {"kind": "entry", "id": entry["id"]}, "to": endpoint,
            "type": "involves", "source": source_ref,
        })
        private_note = request("POST", "/entries", {
            "kind": "note", "title": "废纸篓里的私密记录", "private": True,
        }, expect=201)
        request("POST", f"/entries/{private_note['id']}/trash", {"expected_version": private_note["version"]})
        assert not any(row["private"] for row in request("GET", "/entries"))
        assert request("POST", "/backups/create", payload, expect=409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert backup.read_bytes() == b"previous backup"
        request("POST", "/backups/create", {"path": str(data / "内部.zip"), "include_private": True}, expect=(400, 422))

        encrypted = root / "加密备份.zjb"
        encrypted.write_bytes(b"previous")
        password = " 测试备份🔐密码 1234 "
        protected = {"path": str(encrypted), "password": password}
        request("POST", "/backups/create", protected, expect=409)
        request("POST", "/backups/create", {"path": str(encrypted)}, expect=400)
        request("POST", "/backups/create", {**payload, "password": password}, expect=400)
        for invalid_password in ("", "too short", "密" * 257):
            reply = request("POST", "/backups/create", {
                **protected, "password": invalid_password,
            }, expect=400)
            assert reply == {"detail": "BACKUP_PASSWORD_INVALID"}
        assert encrypted.read_bytes() == b"previous"

        original.unlink()
        request("POST", "/backups/create", {**protected, "include_private": True}, expect=409)
        assert encrypted.read_bytes() == b"previous"
        assert request("POST", "/backups/create", {**payload, "include_private": True}, expect=(409, 500))[
            "detail"
        ] == "BACKUP_ORIGINAL_UNAVAILABLE"
        assert backup.read_bytes() == b"previous backup"
        original.write_bytes(source_bytes)
        for attempt in range(2):
            result = request("POST", "/backups/create", {**protected, "include_private": True})
            assert result["path"] == str(encrypted)
            content = encrypted.read_bytes()
            assert content.startswith(b"ZHIJI-BACKUP")
            assert all(item not in content for item in (password.encode(), source_bytes, b"manifest.json"))
            if attempt:
                assert content[:40] != previous_header
            previous_header = content[:40]
        destination = root / "解密验证"
        destination.mkdir()
        restore_request = {**protected, "parent": str(destination)}
        reply = request("POST", "/backups/restore", {
            **restore_request, "password": password.strip(),
        }, expect=400)
        assert reply == {"detail": "RESTORE_DECRYPT_FAILED"}
        damaged = bytearray(content)
        damaged[len(content) // 2] ^= 1
        for broken in (content[:12], content[:-1], bytes(damaged), content + b"x"):
            encrypted.write_bytes(broken)
            reply = request("POST", "/backups/restore", restore_request, expect=400)
            assert reply == {"detail": "RESTORE_DECRYPT_FAILED"}
            assert not list(destination.iterdir())
        encrypted.write_bytes(content)
        restored_path = Path(request("POST", "/backups/restore", restore_request)["path"])
        assert (restored_path / object_name).read_bytes() == source_bytes
        with closing(sqlite3.connect(restored_path / "zhiji.sqlite3")) as restored_db:
            assert restored_db.execute(
                "SELECT title FROM entries WHERE id = ?", (private_note["id"],)
            ).fetchone() == (private_note["title"],)
        print("PASS encrypted backup, private consent, wrong password, tampering and restore", flush=True)
        print("PASS private trash requires confirmation, denied and failed backups preserve the prior file", flush=True)

        second_source = root / "并发导入.txt"
        second_source.write_text("备份时并发导入的新文本", encoding="utf-8")
        start = Barrier(2)
        # A valid database can still have a missing derived search row.
        with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection, connection:
            connection.execute("DELETE FROM entry_search WHERE entry_id = ?", (entry["id"],))
        assert request("POST", "/search", {"q": "原始中文数据"})["results"] == []

        def take_backup():
            start.wait()
            return request("POST", "/backups/create", {**payload, "include_private": True})

        def concurrent_import():
            start.wait()
            return request("POST", "/imports", {"paths": [str(second_source)]})[0]

        with ThreadPoolExecutor(max_workers=2) as workers:
            backup_task = workers.submit(take_backup)
            import_task = workers.submit(concurrent_import)
            summary = backup_task.result()
            concurrent = import_task.result()
        assert concurrent["status"] == "imported"
        assert summary["path"] == str(backup)
        assert summary["entries"] == summary["originals"] + 3
        with ZipFile(backup) as archive:
            assert archive.testzip() is None
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files["manifest.json"])
        assert manifest["format"] == "zhiji-backup" and manifest["format_version"] == 1
        assert manifest["data_version"] == 20
        assert set(files) == {"manifest.json", *(member["path"] for member in manifest["files"])}
        assert files[object_name] == source_bytes
        for member in manifest["files"]:
            content = files[member["path"]]
            assert member["size"] == len(content) and member["sha256"] == sha256(content).hexdigest()
        assert sum(name.startswith("originals/") for name in files) == summary["originals"]
        print("PASS concurrent import and SQLite snapshot have matching original bytes and references", flush=True)

        invalid = root / "无法恢复.zip"

        def reject(replacements, error="RESTORE_INVALID"):
            with ZipFile(invalid, "w") as archive:
                for name, content in (files | replacements).items():
                    archive.writestr(name, content)
            reply = restore(invalid, expect=(400, 409, 422))
            assert reply["detail"] == error, reply
            assert list(parent.iterdir()) == [marker]
            assert request("GET", entry_path) == entry

        reject({object_name: b"x" * len(source_bytes)})
        reject({"../out-of-folder.txt": b"forbidden"})
        assert not (root / "out-of-folder.txt").exists()
        reject({"manifest.json": json.dumps({**manifest, "format_version": 999}).encode()},
               "RESTORE_UNSUPPORTED_VERSION")
        modified_db = root / "修改过的数据库.sqlite3"

        def reject_database(*statements):
            modified_db.write_bytes(files["zhiji.sqlite3"])
            with closing(sqlite3.connect(modified_db)) as connection, connection:
                for statement in statements:
                    connection.execute(statement)
            bad_database = modified_db.read_bytes()
            amended = [
                {**member, "size": len(bad_database), "sha256": sha256(bad_database).hexdigest()}
                if member["path"] == "zhiji.sqlite3" else member
                for member in manifest["files"]
            ]
            reject({
                "zhiji.sqlite3": bad_database,
                "manifest.json": json.dumps({**manifest, "files": amended}).encode(),
            })

        reject_database("UPDATE relations SET to_id = 'missing-entity'")
        reject_database("DROP TRIGGER entry_search_ai", "CREATE TABLE entry_search_ai (unexpected TEXT)")
        request("POST", "/backups/restore", {"path": str(backup), "parent": str(data)}, expect=(400, 422))
        print("PASS invalid hashes, unexpected paths, unsupported versions and dangling references reject cleanly", flush=True)

        restored = restore(backup)
        restored_dir = Path(restored["path"])
        assert restored_dir.parent == parent and restored_dir != data
        assert restored["entries"] == summary["entries"] and restored["originals"] == summary["originals"]
        assert marker.read_text(encoding="utf-8") == "existing"
        assert (restored_dir / object_name).read_bytes() == source_bytes
        assert request("GET", entry_path) == entry

        with backend(command, restored_dir) as restored_port:
            assert call(restored_port, "GET", entry_path) == entry
            assert call(restored_port, "GET", memory_path + "/history") == history
            revision = call(restored_port, "POST", memory_path + "/revision", {"version": memory["version"]})
            assert revision["snapshot"]["body"] == "首版记忆"
            assert call(restored_port, "POST", "/relationships/list", {"endpoint": endpoint}) == [relation]
            found = call(restored_port, "POST", "/search", {"q": "原始中文数据"})["results"]
            assert [row["id"] for row in found] == [entry["id"]]
            assert call(restored_port, "POST", "/search", {"q": "已遗忘的测试记忆"})["results"] == []
            call(restored_port, "GET", f"/entries/{forgotten['id']}", expect=404)
            trash_ids = {row["id"] for row in call(restored_port, "GET", "/entries?deleted=true")}
            assert private_note["id"] in trash_ids and forgotten["id"] not in trash_ids
            restore_original = call(restored_port, "POST", "/imports", {"paths": [str(source)]})[0]
            assert restore_original["status"] == "duplicate" and restore_original["id"] == entry["id"]
            if summary["originals"] == 2:
                call(restored_port, "GET", f"/entries/{concurrent['id']}")
            else:
                call(restored_port, "GET", f"/entries/{concurrent['id']}", expect=404)
        with closing(sqlite3.connect(restored_dir / "zhiji.sqlite3")) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            assert connection.execute(
                "SELECT forgotten_at FROM memory_state WHERE entry_id = ?", (forgotten["id"],)
            ).fetchone()[0]
        print("PASS a new library reopens with search, relationships, original bytes, history and forgetting", flush=True)


def verify_chat_privacy(command: list[str], root: Path) -> None:
    data = root / "对话 资料库"
    parent = root / "对话恢复位置"
    parent.mkdir()
    backup = root / "对话备份.zip"
    payload = {"path": str(backup)}
    stamp = "2026-12-12T00:00:00.000000Z"
    turn = (
        "thread-a", 1, "library", "合成问题", "合成回答", "deepseek-chat", stamp,
        json.dumps([], ensure_ascii=False), json.dumps(["第一段"], ensure_ascii=False),
    )

    def rewrite_snapshot(
        source: Path,
        destination: Path,
        *,
        data_version: int,
        drop_tables: tuple[str, ...],
    ) -> None:
        # Build a package whose SQLite snapshot has only that version's tables.
        with ZipFile(source) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        with TemporaryDirectory(prefix="zhiji-chat-snapshot-") as temporary:
            database = Path(temporary) / "zhiji.sqlite3"
            database.write_bytes(files["zhiji.sqlite3"])
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("PRAGMA foreign_keys = OFF")
                if data_version < 20:
                    connection.execute("DROP TABLE IF EXISTS knowledge_copy_sources")
                    connection.execute("DROP TABLE IF EXISTS knowledge_folder_entries")
                    connection.execute("DROP TABLE IF EXISTS knowledge_folders")
                    connection.execute("DROP TABLE IF EXISTS automatic_consent")
                    connection.execute("""
                        CREATE TABLE automatic_consent (
                            id INTEGER PRIMARY KEY CHECK (id = 1),
                            profile_id TEXT NOT NULL,
                            fingerprint TEXT NOT NULL,
                            since TEXT NOT NULL,
                            categories TEXT NOT NULL
                        )
                    """)
                if data_version < 19:
                    connection.execute("DROP TABLE IF EXISTS linked_materials")
                    connection.execute("DROP TABLE IF EXISTS knowledge_sources")
                for table in drop_tables:
                    connection.execute(f"DROP TABLE IF EXISTS {table}")
                connection.execute(f"PRAGMA user_version = {data_version}")
            database_bytes = database.read_bytes()
        manifest = json.loads(files["manifest.json"])
        manifest["data_version"] = data_version
        manifest["files"] = [
            {**member, "size": len(database_bytes), "sha256": sha256(database_bytes).hexdigest()}
            if member["path"] == "zhiji.sqlite3" else member
            for member in manifest["files"]
        ]
        files["zhiji.sqlite3"] = database_bytes
        files["manifest.json"] = json.dumps(manifest).encode()
        with ZipFile(destination, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)

    with backend(command, data) as port:
        def request(method, path, body=None, **expectation):
            return call(port, method, path, body, **expectation)

        request("POST", "/entries", {"kind": "note", "title": "公开笔记"}, expect=201)
        with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection, connection:
            connection.execute(
                "INSERT INTO chat_turns "
                "(thread_id, seq, mode, question, answer, model, created_at, sources, paragraphs) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                turn,
            )
            assert connection.execute("PRAGMA user_version").fetchone() == (20,)
        assert request("POST", "/backups/create", payload, expect=409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert not backup.exists()
        summary = request("POST", "/backups/create", {**payload, "include_private": True})
        with ZipFile(backup) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            with TemporaryDirectory(prefix="zhiji-chat-check-") as temporary:
                snapshot = Path(temporary) / "snapshot.sqlite3"
                snapshot.write_bytes(archive.read("zhiji.sqlite3"))
                with closing(sqlite3.connect(snapshot)) as connection:
                    assert connection.execute(
                        "SELECT thread_id, seq, question, answer FROM chat_turns"
                    ).fetchall() == [("thread-a", 1, "合成问题", "合成回答")]
        assert manifest["data_version"] == 20

        restored = request("POST", "/backups/restore", {
            "path": str(backup), "parent": str(parent),
        })
        restored_dir = Path(restored["path"])
        assert restored["entries"] == summary["entries"]
        with closing(sqlite3.connect(restored_dir / "zhiji.sqlite3")) as connection:
            assert connection.execute(
                "SELECT thread_id, seq, question, answer FROM chat_turns"
            ).fetchall() == [("thread-a", 1, "合成问题", "合成回答")]

        # A genuine v16 package has chat_turns but not chat_note_sources.
        v16 = root / "合法 v16 对话备份.zip"
        rewrite_snapshot(backup, v16, data_version=16, drop_tables=("chat_note_sources", "chat_note_source_snapshots"))
        v16_restored = request("POST", "/backups/restore", {
            "path": str(v16), "parent": str(parent),
        })
        v16_path = Path(v16_restored["path"])
        with backend(command, v16_path) as v16_port:
            with closing(sqlite3.connect(v16_path / "zhiji.sqlite3")) as connection:
                assert connection.execute("PRAGMA user_version").fetchone() == (20,)
                assert connection.execute(
                    "SELECT thread_id, seq, question, answer FROM chat_turns"
                ).fetchall() == [("thread-a", 1, "合成问题", "合成回答")]
                assert connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'chat_note_sources'"
                ).fetchone() == ("chat_note_sources",)
            assert call(v16_port, "GET", "/entries")[0]["title"] == "公开笔记"

        # A v15 package legitimately lacks chat_turns and still restores.
        legacy = root / "旧版对话备份.zip"
        rewrite_snapshot(
            backup, legacy, data_version=15, drop_tables=("chat_turns", "chat_note_sources", "chat_note_source_snapshots"),
        )
        legacy_restored = request("POST", "/backups/restore", {
            "path": str(legacy), "parent": str(parent),
        })
        with backend(command, Path(legacy_restored["path"])) as legacy_port:
            with closing(sqlite3.connect(Path(legacy_restored["path"]) / "zhiji.sqlite3")) as connection:
                assert connection.execute("PRAGMA user_version").fetchone() == (20,)
                assert connection.execute("SELECT COUNT(*) FROM chat_turns").fetchone() == (0,)
            assert call(legacy_port, "GET", "/entries")[0]["title"] == "公开笔记"

        # A v16 package must carry the chat schema.
        broken = root / "缺少对话表.zip"
        rewrite_snapshot(
            backup, broken, data_version=16, drop_tables=("chat_turns", "chat_note_sources", "chat_note_source_snapshots"),
        )
        assert request("POST", "/backups/restore", {
            "path": str(broken), "parent": str(parent),
        }, expect=400)["detail"] == "RESTORE_INVALID"

        # A valid v17 archive restores before newer chat and knowledge schemas.
        v17 = root / "legacy-v17.zip"
        rewrite_snapshot(backup, v17, data_version=17, drop_tables=("chat_note_source_snapshots",))
        v17_restored = request("POST", "/backups/restore", {"path": str(v17), "parent": str(parent)})
        with backend(command, Path(v17_restored["path"])):
            with closing(sqlite3.connect(Path(v17_restored["path"]) / "zhiji.sqlite3")) as connection:
                assert connection.execute("PRAGMA user_version").fetchone() == (20,)
                assert connection.execute("SELECT COUNT(*) FROM chat_note_source_snapshots").fetchone() == (0,)

        broken_v18 = root / "incomplete-v18.zip"
        rewrite_snapshot(backup, broken_v18, data_version=18, drop_tables=("chat_note_source_snapshots",))
        assert request("POST", "/backups/restore", {
            "path": str(broken_v18), "parent": str(parent),
        }, expect=400)["detail"] == "RESTORE_INVALID"

        # A v17 package must carry the note-source schema.
        broken_v17 = root / "缺少来源表.zip"
        rewrite_snapshot(backup, broken_v17, data_version=17, drop_tables=("chat_note_sources", "chat_note_source_snapshots"))
        assert request("POST", "/backups/restore", {
            "path": str(broken_v17), "parent": str(parent),
        }, expect=400)["detail"] == "RESTORE_INVALID"

        # The restored chat data still blocks an unconfirmed backup.
        assert request("POST", "/backups/create", {"path": str(root / "再次备份.zip")}, expect=409)[
            "detail"
        ] == "PRIVATE_CONFIRMATION_REQUIRED"
        with backend(command, restored_dir) as restored_port:
            assert call(restored_port, "POST", "/backups/create", {"path": str(root / "再次备份.zip")}, expect=409)[
                "detail"
            ] == "PRIVATE_CONFIRMATION_REQUIRED"
    print("PASS synthetic chat turns force private backups and survive v15-v20 restore validation", flush=True)


def verify_migration_rollback(command: list[str], root: Path) -> None:
    data = root / "迁移回滚资料库"
    database, source_id, original, original_bytes = seed_v2(data)
    # Foreign key checks run after creating the new schema, inside the same transaction.
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE entry_originals SET entry_id = 'missing-entry'")
    result = subprocess.run(
        [*command, "--data-dir", str(data)], input=TOKEN + "\n",
        capture_output=True, text=True, encoding="utf-8", timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert result.returncode == 1 and result.stderr.strip() == "E_DB_UNREADABLE", result.stderr
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)
        assert connection.execute("SELECT name FROM sqlite_schema WHERE name = 'memory_state'").fetchone() is None
        assert connection.execute("SELECT entry_id FROM entry_originals").fetchone() == ("missing-entry",)
    (migration_backup,) = (data / "backups").glob("pre-v3-*.sqlite3")
    with closing(sqlite3.connect(migration_backup)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)
    assert original.read_bytes() == original_bytes
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE entry_originals SET entry_id = ?", (source_id,))
    with backend(command, data) as port:
        assert call(port, "GET", f"/entries/{source_id}")["id"] == source_id
    print("PASS a failed legacy migration rolls back and the corrected library can retry", flush=True)


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    executable = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-backup-test-") as directory:
        root = Path(directory)
        verify(executable, root)
        verify_chat_privacy(executable, root)
        verify_migration_rollback(executable, root)
