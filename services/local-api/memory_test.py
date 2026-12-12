"""Exercise memory through the HTTP interface using an isolated Windows library."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import uuid
from zipfile import ZipFile

from entries import SCHEMA_V1
from search import rebuild_search_index
from workspace_test import backend, call


def seed_v2(root):
    root.mkdir()
    database = root / "zhiji.sqlite3"
    entry_id = str(uuid.uuid4())
    body = "甲😀乙\r\n来源原文"
    raw = body.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    relative = f"originals/{digest[:2]}/{digest}"
    blob = root / relative
    blob.parent.mkdir(parents=True)
    blob.write_bytes(raw)
    stamp = "2026-12-11T00:00:00.000000Z"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.row_factory = sqlite3.Row
        for statement in SCHEMA_V1:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO entries (id,kind,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            (entry_id, "note", "旧库笔记", body, stamp, stamp),
        )
        connection.execute(
            "INSERT INTO entry_originals VALUES (?,?,?,?,?,?,?)",
            (digest, entry_id, "旧文件.md", "text/markdown", len(raw), relative, stamp),
        )
        rebuild_search_index(connection)
        connection.execute("PRAGMA user_version = 2")
    return database, entry_id, blob, raw


def verify(command, root):
    data = root / "记忆 测试库"
    database, source_id, blob, raw = seed_v2(data)
    export_path = root / "记忆导出.zip"

    def find(port, term):
        return [row["id"] for row in call(port, "POST", "/search", {"q": term, "kind": "memory"})["results"]]

    with backend(command, data) as port:
        (backup,) = (data / "backups").glob("pre-v3-*.sqlite3")
        with closing(sqlite3.connect(backup)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (2,)
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (14,)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            assert connection.execute("SELECT entry_id FROM entry_originals").fetchone() == (source_id,)
        assert blob.read_bytes() == raw
        assert call(port, "POST", "/search", {"q": "来源原文"})["results"][0]["id"] == source_id
        print("PASS v2 upgrade, original bytes, foreign keys and existing search index", flush=True)

        old_source = {"entry_id": source_id, "version": 1, "start": 1, "end": 3}
        journal = call(port, "POST", "/entries", {
            "kind": "journal", "title": "第二来源", "body": "整条正文", "event_date": "2026-12-11",
        }, expect=201)
        whole_source = {"entry_id": journal["id"], "version": 1, "start": None, "end": None}
        data_v1 = {
            "kind": "memory", "title": "长期手记", "body": "较早的记忆",
            "memory_type": "idea", "nature": "opinion", "event_date": "2026-11-03", "tags": ["旅行"],
            "sources": [old_source, whole_source],
        }
        call(port, "POST", "/memories", data_v1, expect=401, authorized=False)
        call(port, "POST", "/memories", {**data_v1, "sources": []}, expect=422)
        call(port, "POST", "/memories", {**data_v1, "sources": [{**old_source, "version": 2}]}, expect=409)
        call(port, "POST", "/memories", {**data_v1, "sources": [{**old_source, "end": 200}]}, expect=422)
        call(port, "POST", "/memories", {**data_v1, "memory_type": "invalid"}, expect=422)
        first = call(port, "POST", "/memories", data_v1, expect=201)
        assert first["memory"]["memory_type"] == "idea"
        for endpoint in ("/search", "/timeline"):
            query = {"memory_type": "idea", "date_from": "2026-11-03", "kind": "memory"}
            matches = call(port, "POST", endpoint, query)["results"]
            assert [(item["id"], item["memory_type"]) for item in matches] == [(first["id"], "idea")]
            assert not call(port, "POST", endpoint, {**query, "memory_type": "person"})["results"]
        assert next(item for item in call(port, "GET", "/entries") if item["id"] == first["id"])["memory_type"] == "idea"
        memory_id = first["id"]
        path = f"/memories/{memory_id}"
        entry_path = f"/entries/{memory_id}"
        assert first["memory"]["sources"][0]["excerpt"] == "😀乙"
        assert len(first["memory"]["sources"]) == 2 and find(port, "较早的记忆") == [memory_id]
        assert call(port, "GET", entry_path) == first
        call(port, "PUT", entry_path, {"kind": "note", "title": "越过记忆规则", "expected_version": 1}, expect=409)

        source_private = call(port, "PUT", f"/entries/{source_id}", {
            "kind": "note", "title": "旧库笔记", "body": "现行版本改写过", "privacy_level": "private",
            "expected_version": 1,
        })
        temporarily_private = call(port, "GET", entry_path)
        assert temporarily_private["privacy_level"] == "private"
        assert temporarily_private["version"] > first["version"]
        source_local = call(port, "PUT", f"/entries/{source_id}", {
            "kind": "note", "title": "旧库笔记", "body": "现行版本改写过", "privacy_level": "local_only",
            "expected_version": source_private["version"],
        })
        call(port, "PUT", f"/entries/{source_id}", {
            "kind": "note", "title": "旧库笔记", "body": "现行版本改写过", "privacy_level": "normal",
            "expected_version": source_local["version"],
        })
        call(port, "POST", f"/entries/{journal['id']}/trash", {"expected_version": 1})
        promoted = call(port, "GET", entry_path)
        sources = promoted["memory"]["sources"]
        assert promoted["private"] and promoted["version"] > first["version"]
        assert promoted["privacy_level"] == "local_only" and promoted["version"] > temporarily_private["version"]
        assert [row["status"] for row in sources] == ["changed", "unavailable"]
        assert sources[0]["excerpt"] == "😀乙"
        call(port, "PUT", path, {**data_v1, "expected_version": first["version"]}, expect=409)

        locked = call(port, "POST", path + "/lock", {"locked": True, "expected_version": promoted["version"]})
        assert locked["memory"]["locked"]
        next_input = {**data_v1, "body": "手工修订内容", "event_date": "2026-12-11",
                      "memory_type": "state", "nature": "fact", "expected_version": locked["version"]}
        second = call(port, "PUT", path, next_input)
        assert second["memory"]["memory_type"] == "state"
        assert second["memory"]["locked"] and second["private"]
        assert find(port, "手工修订内容") == [memory_id] and find(port, "较早的记忆") == []
        history = call(port, "GET", path + "/history")
        assert [row["version"] for row in history] == [second["version"], first["version"]]
        old = call(port, "POST", path + "/revision", {"version": first["version"]})
        assert old["snapshot"]["memory_type"] == "idea"
        assert old["snapshot"]["body"] == first["body"]
        assert old["snapshot"]["privacy_level"] == "local_only"
        assert old["snapshot"]["sources"][0]["excerpt"] == "😀乙"

        # A failure while recording a revision must undo the entry and index changes.
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER test_failed_revision BEFORE INSERT ON memory_revisions "
                "BEGIN SELECT RAISE(ABORT, 'forced'); END"
            )
        call(port, "PUT", path, {**next_input, "body": "写入不应留下", "expected_version": second["version"]}, expect=500)
        assert call(port, "GET", entry_path) == second
        assert call(port, "GET", path + "/history") == history
        assert find(port, "写入不应留下") == []
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP TRIGGER test_failed_revision")
        restored = call(port, "POST", path + "/restore-revision", {
            "version": first["version"], "expected_version": second["version"],
        })
        assert restored["id"] == memory_id and restored["version"] > second["version"]
        assert restored["body"] == first["body"] and restored["event_date"] == first["event_date"]
        assert restored["memory"]["memory_type"] == "idea"
        assert restored["private"] and restored["memory"]["locked"]
        assert len(call(port, "GET", path + "/history")) == 3
        print("PASS Unicode fragments, source changes, privacy, lock, history, conflict and rollback", flush=True)

        call(port, "POST", "/exports", {"path": str(export_path), "include_private": False}, expect=409)
        call(port, "POST", "/exports", {"path": str(export_path), "include_private": True})
        with ZipFile(export_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            exported = next(row for row in manifest["entries"] if row["id"] == memory_id)
            assert exported["memory"]["sources"][0]["entry_id"] == source_id
            assert exported["memory"]["sources"][0]["version"] == 1
            assert exported["memory"]["memory_type"] == "idea"
            assert "history" not in exported["memory"]

        deleted = call(port, "POST", entry_path + "/trash", {"expected_version": restored["version"]})
        assert find(port, "较早的记忆") == []
        assert memory_id in [row["id"] for row in call(port, "GET", "/entries?deleted=true")]
        assert len(call(port, "GET", path + "/history")) == 3
        active = call(port, "POST", entry_path + "/restore", {"expected_version": deleted["version"]})
        assert find(port, "较早的记忆") == [memory_id]
        call(port, "POST", path + "/forget", {"expected_version": active["version"]})
        call(port, "GET", entry_path, expect=404)
        call(port, "GET", path + "/history", expect=404)
        call(port, "POST", entry_path + "/restore", {"expected_version": active["version"] + 1}, expect=404)
        assert memory_id not in [row["id"] for row in call(port, "GET", "/entries?deleted=true")]
        call(port, "POST", "/search/rebuild")
        assert find(port, "较早的记忆") == []

        current_source = call(port, "GET", f"/entries/{source_id}")
        other_input = {
            **data_v1, "title": "另一种解释", "body": "对同一记录的不同看法",
            "sources": [{"entry_id": source_id, "version": current_source["version"]}],
        }
        other = call(port, "POST", "/memories", other_input, expect=201)
        other_path = f"/memories/{other['id']}"

        def concurrent_save(body):
            return call(port, "PUT", other_path, {
                **other_input, "body": body, "expected_version": other["version"],
            }, expect=(200, 409))

        with ThreadPoolExecutor(max_workers=2) as workers:
            edits = list(workers.map(concurrent_save, ("并发修改甲", "并发修改乙")))
        assert sum(edit.get("detail") == "VERSION_CONFLICT" for edit in edits) == 1
        winner = next(edit for edit in edits if "version" in edit)
        assert len(call(port, "GET", other_path + "/history")) == 2
        call(port, "POST", other_path + "/lock", {"locked": True, "expected_version": winner["version"]})

    with backend(command, data) as port:
        assert find(port, "较早的记忆") == []
        call(port, "GET", f"/entries/{source_id}")
        assert call(port, "GET", f"/entries/{other['id']}")["memory"]["locked"]
        call(port, "POST", "/exports", {"path": str(export_path), "include_private": True})
        with ZipFile(export_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert memory_id not in [row["id"] for row in manifest["entries"]]
        with closing(sqlite3.connect(database)) as connection:
            marker, sources = connection.execute(
                "SELECT forgotten_at,sources FROM memory_state WHERE entry_id=?", (memory_id,),
            ).fetchone()
            assert marker and json.loads(sources)[0]["start"] == 1
    print("PASS export, trash, restore and durable forgetting after rebuild and restart", flush=True)


if __name__ == "__main__":
    executable = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(executable)] if executable.suffix == ".py" else [str(executable)]
    with TemporaryDirectory(prefix="zhiji-memory-") as scratch:
        verify(command, Path(scratch))
