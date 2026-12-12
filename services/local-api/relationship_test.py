"""Verify relationships against an isolated v3 library through the local API."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from entries import _migrate_memory_schema
from memory_test import seed_v2
from search import sync_search_entry
from workspace_test import backend, call


def verify(command, root):
    data_dir = root / "实体 测试库"
    database, source_id, original, original_bytes = seed_v2(data_dir)
    selected_source = {"entry_id": source_id, "version": 1, "start": 1, "end": 3}
    memory_id = str(uuid4())
    stamp = "2026-12-11T00:00:00.000000Z"
    evidence = {**selected_source, "title": "旧库笔记", "excerpt": "😀乙"}
    snapshot = {
        "title": "旧库记忆", "body": "旧版本结论", "nature": "fact", "sources": [evidence],
        "event_date": None, "category": None, "tags": [], "private": False,
    }
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.row_factory = sqlite3.Row
        _migrate_memory_schema(connection)
        connection.execute(
            "INSERT INTO entries (id, kind, title, body, created_at, updated_at) VALUES (?, 'memory', ?, ?, ?, ?)",
            (memory_id, snapshot["title"], snapshot["body"], stamp, stamp),
        )
        connection.execute(
            "INSERT INTO memory_state (entry_id, nature, sources) VALUES (?, 'fact', ?)",
            (memory_id, json.dumps([evidence])),
        )
        connection.execute(
            "INSERT INTO memory_revisions (memory_id, version, saved_at, snapshot) VALUES (?, 1, ?, ?)",
            (memory_id, stamp, json.dumps(snapshot)),
        )
        connection.execute("INSERT INTO memory_source_history VALUES (?, ?)", (memory_id, source_id))
        sync_search_entry(connection, memory_id)
        connection.execute("PRAGMA user_version = 3")
    export_path = root / "关系导出.zip"

    with backend(command, data_dir) as port:
        def action(name, values=None, **kwargs):
            return call(port, "POST", f"/relationships/{name}", values or {}, **kwargs)

        def endpoint(kind, item):
            return {"kind": kind, "id": item["id"]}

        def revision(item):
            return {"id": item["id"], "expected_version": item["version"]}

        def relations(item):
            return action("list", {"endpoint": item})

        def draft(left, right, kind="related", source=None):
            return {"from": left, "to": right, "type": kind, "description": "手工注明", "source": source}

        def entity(name, kind="person", private=False):
            return action("entity-create", {"kind": kind, "name": name, "description": "", "private": private})

        def edit_entity(item, name, private=False):
            return action("entity-update", {
                **revision(item), "name": name, "description": "已编辑", "private": private,
            })

        def export(private=False, expect=200):
            return call(port, "POST", "/exports", {"path": str(export_path), "include_private": private}, expect=expect)

        (backup,) = (data_dir / "backups").glob("pre-v4-*.sqlite3")
        for path, version in ((backup, 3), (database, 12)):
            with closing(sqlite3.connect(path)) as connection:
                assert connection.execute("PRAGMA user_version").fetchone() == (version,)
                assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
                assert connection.execute("SELECT entry_id FROM entry_originals").fetchone() == (source_id,)
        assert original.read_bytes() == original_bytes
        assert call(port, "POST", "/search", {"q": "来源原文"})["results"][0]["id"] == source_id
        assert call(port, "POST", "/search", {"q": "旧版本结论"})["results"][0]["id"] == memory_id
        old_revision = call(port, "POST", f"/memories/{memory_id}/revision", {"version": 1})
        assert old_revision["snapshot"]["sources"][0]["excerpt"] == "😀乙"
        action("entity-list", expect=401, authorized=False)
        action("list", {"endpoint": {"kind": "entity", "id": "../"}}, expect=422)
        action("entity-create", {"kind": "person", "name": " ", "description": "", "private": False}, expect=422)
        print("PASS v3 backup and migration, existing originals and search, auth and invalid input", flush=True)

        note = call(port, "POST", "/entries", {"kind": "note", "title": "访谈笔记"}, expect=201)
        journal = call(port, "POST", "/entries", {
            "kind": "journal", "title": "访谈日记", "event_date": "2026-12-11",
        }, expect=201)
        memory = call(port, "GET", f"/entries/{memory_id}")
        person = entity("林知")
        namesake = entity("林知")
        topic = entity("地方口述史", "topic")
        project = entity("访谈记录", "project")
        secret = entity("独立私密实体", private=True)
        assert export(expect=409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert not export_path.exists()
        assert {item["id"] for item in action("entity-list", {"query": "林知"})} == {person["id"], namesake["id"]}
        n, j, m = [endpoint("entry", item) for item in (note, journal, memory)]
        p, t, project_end = [endpoint("entity", item) for item in (person, topic, project)]
        involved = action("create", draft(n, p, "involves", selected_source))
        assert involved["source"]["excerpt"] == "😀乙" and involved["source"]["status"] == "current"
        assert relations(n) == relations(p) == [involved]
        person = edit_entity(person, "林知（负责访谈）")
        assert relations(n)[0]["to"]["label"] == person["name"]
        assert relations(n)[0]["id"] == involved["id"]
        assert action("create", draft(n, n), expect=422)["detail"] == "RELATION_SELF_LINK"
        assert action("create", draft(n, p, "belongs_to"), expect=422)["detail"] == "RELATION_TYPE_INVALID"
        assert action("create", draft(p, j, "involves"), expect=422)["detail"] == "RELATION_TYPE_INVALID"
        missing = {"id": str(uuid4()), "kind": "entity"}
        assert action("create", draft(n, missing), expect=422)["detail"] == "RELATION_ENDPOINT_UNAVAILABLE"
        assert action("create", draft(n, p, "involves"), expect=409)["detail"] == "RELATION_DUPLICATE"
        assert action("create", draft(n, j, source={**selected_source, "version": 999}), expect=409)["detail"] == "SOURCE_CHANGED"
        assert action("create", draft(n, j, source={**selected_source, "end": 999}), expect=422)["detail"] == "SOURCE_RANGE_INVALID"
        assert action("create", draft(j, p, source={"entry_id": memory["id"], "version": 1}), expect=422)["detail"] == "SOURCE_UNAVAILABLE"

        # Reverse submissions from two clients converge on exactly one edge.
        with ThreadPoolExecutor(max_workers=2) as pool:
            pair = list(pool.map(lambda d: action("create", d, expect=(200, 409)), (draft(j, n), draft(n, j))))
        assert sum(item.get("detail") == "RELATION_DUPLICATE" for item in pair) == 1
        shared = next(item for item in pair if "id" in item)
        assert shared in relations(n) and shared in relations(j)
        belongs = action("create", draft(p, t, "belongs_to"))
        forgotten = action("create", draft(m, t, "belongs_to"))
        later_private = action("create", draft(n, project_end, "belongs_to"))
        # An undirected edge can be converted to a legal directed edge on the same pair.
        undirected = action("create", draft(j, project_end))
        directed = action("update", {
            **revision(undirected), "type": "belongs_to", "reverse": True,
            "description": "改成有向关系", "source": None,
        })
        assert directed["from"]["id"] == j["id"] and directed["to"]["id"] == project_end["id"]
        print("PASS duplicate names, stable IDs, bidirectional lists, direction, race and invalid links", flush=True)

        revised_source = call(port, "PUT", f"/entries/{source_id}", {
            "kind": "note", "title": "来源改版", "body": "现行原文", "expected_version": 1, "private": True,
        })
        revised_source = call(port, "PUT", f"/entries/{source_id}", {
            "kind": "note", "title": "来源改版", "body": "现行原文", "expected_version": revised_source["version"],
        })
        by_id = lambda item, relation: next(row for row in relations(item) if row["id"] == relation["id"])
        changed = by_id(n, involved)
        assert changed["source"]["status"] == "changed" and changed["private"]
        call(port, "POST", f"/entries/{source_id}/trash", {"expected_version": revised_source["version"]})
        unavailable = by_id(n, involved)
        assert unavailable["source"]["status"] == "unavailable"
        updated = action("update", {
            **revision(unavailable), "type": "involves", "description": "来源不可用时仍可编辑说明",
            "source": selected_source,
        })
        assert updated["source"]["excerpt"] == "😀乙"
        assert action("update", {
            **revision(unavailable), "type": "involves", "description": "", "source": None,
        }, expect=409)["detail"] == "VERSION_CONFLICT"
        print("PASS Unicode excerpt, stale and unavailable source, retained evidence and edit version conflict", flush=True)

        action("remove", revision(belongs))
        person = action("entity-archive", revision(person))
        assert not any(row["id"] == involved["id"] for row in relations(n))
        assert action("entity-list", {"archived": True}) == [person]
        person = action("entity-restore", revision(person))
        assert by_id(n, involved) == updated
        assert belongs["id"] not in {item["id"] for item in relations(p)}
        call(port, "POST", f"/entries/{note['id']}/trash", {"expected_version": note["version"]})
        assert relations(p) == [] and shared["id"] not in {item["id"] for item in relations(j)}
        trashed = call(port, "GET", f"/entries/{note['id']}")
        call(port, "POST", f"/entries/{note['id']}/restore", {"expected_version": trashed["version"]})
        assert by_id(j, shared) == shared
        remembered = call(port, "GET", f"/entries/{memory['id']}")
        call(port, "POST", f"/memories/{memory['id']}/forget", {"expected_version": remembered["version"]})
        assert forgotten["id"] not in {item["id"] for item in relations(t)}
        assert relations(m) == []
        project = edit_entity(project, project["name"], private=True)
        project = edit_entity(project, project["name"])
        assert by_id(n, later_private)["private"]
        namesake = action("entity-archive", revision(namesake))
        assert export(expect=409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert not export_path.exists()
        result = export(private=True)
        assert result["entities"] == 4 and result["relations"] == 4
        with ZipFile(export_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        assert namesake["id"] not in {item["id"] for item in manifest["entities"]}
        assert next(x for x in manifest["entities"] if x["id"] == secret["id"])["privacy_level"] == "local_only"
        assert next(x for x in manifest["relations"] if x["id"] == later_private["id"])["privacy_level"] == "local_only"
        assert secret["id"] in {item["id"] for item in manifest["entities"]}
        assert {shared["id"], updated["id"], later_private["id"], directed["id"]} == {
            item["id"] for item in manifest["relations"]
        }
        assert memory["id"] not in {item["id"] for item in manifest["entries"]}
        assert manifest["sources"] == [{**updated["source"], "relation_id": updated["id"]}]
        action("entity-archive", revision(secret))

        # With no private entry or entity in the export, a restricted edge still requires consent.
        assert export(expect=409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert not list(root.glob(".zhiji-export-*.tmp"))
        print("PASS archive and restore, trash and restore, forgetting, sticky privacy and ZIP filtering", flush=True)

        src = call(port, "POST", "/entries", {"kind": "note", "title": "evidence", "body": "abc"}, expect=201)
        obj = action("entity-create", {"kind": "topic", "name": "privacy", "privacy_level": "normal"})
        target = endpoint("entity", obj)
        edge = action("create", draft(n, target, source={"entry_id": src["id"], "version": 1}))
        assert edge["privacy_level"] == "normal" and not edge["private"]
        obj = action("entity-update", {**revision(obj), "name": obj["name"], "privacy_level": "private"})
        assert obj["private"] and by_id(n, edge)["privacy_level"] == "private"
        obj = edit_entity(obj, obj["name"])
        assert by_id(n, edge)["privacy_level"] == "private"
        for level in ("private", "local_only", "normal"):
            if level == "local_only":
                obj = action("entity-archive", revision(obj))
            src = call(port, "PUT", f"/entries/{src['id']}", {
                "kind": "note", "title": "evidence", "body": "abc",
                "expected_version": src["version"], "privacy_level": level,
            })
            if level == "local_only":
                obj = action("entity-restore", revision(obj))
            expected = "private" if level == "private" else "local_only"
            assert by_id(n, edge)["privacy_level"] == expected
            if level == "private":
                direct = action("create", draft(endpoint("entry", src), target))
                assert direct["privacy_level"] == "private" and direct["private"]
        assert by_id(target, direct)["privacy_level"] == "local_only"
        edited = action("update", {**revision(edge), "type": "related", "source": None})
        assert edited["privacy_level"] == "local_only" and edited["private"]
        print("PASS exact privacy, source and endpoint promotion, sticky edits", flush=True)

    with backend(command, data_dir) as port:
        rows = call(port, "POST", "/relationships/list", {"endpoint": t})
        assert not rows
        persisted = call(port, "POST", "/relationships/list", {"endpoint": n})
        assert by_id(n, edge)["privacy_level"] == "local_only"
        assert any(row["id"] == updated["id"] and row["private"] for row in persisted)
    print("PASS persistence and forgotten relation stays hidden after restart", flush=True)


if __name__ == "__main__":
    executable = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(executable)] if executable.suffix == ".py" else [str(executable)]
    with TemporaryDirectory(prefix="zhiji-relations-") as scratch:
        verify(command, Path(scratch))
