"""Verify the timeline against an isolated library through the local API.

Run from the project root with ``python services/local-api/timeline_test.py``.
Pass a packaged sidecar executable as the first argument to exercise a build.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from workspace_test import backend, call


def verify(command, root):
    data = root / "时间线 测试库"
    data.mkdir()
    database = data / "zhiji.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA user_version = 0")

    def create_entry(body, expect=201):
        return call(port, "POST", "/entries", body, expect=expect)

    with backend(command, data) as port:
        private_note = create_entry({
            "kind": "note", "title": "私密记录", "body": "高度私密内容",
            "event_date": "2026-02-03", "category": "生活", "tags": ["私密"],
            "private": True,
        })
        event_note = create_entry({
            "kind": "note", "title": "事件日笔记", "body": "时间线正文提到周岚",
            "event_date": "2026-02-02", "category": "工作",
            "tags": ["阅读", "时间线"],
        })
        created_note = create_entry({
            "kind": "note", "title": "创建日笔记", "body": "创建日正文提到周岚",
            "category": "生活", "tags": ["Ｒｅａｄ"],
        })
        same_a = create_entry({
            "kind": "note", "title": "同日甲", "body": "共同关键词",
            "event_date": "2026-02-01", "category": "工作", "tags": ["时间线"],
        })
        same_b = create_entry({
            "kind": "journal", "title": "同日乙", "body": "共同关键词",
            "event_date": "2026-02-01", "category": "生活", "tags": ["阅读"],
        })
        earlier = create_entry({
            "kind": "note", "title": "更早记录", "body": "归档内容",
            "event_date": "2026-01-31", "category": "工作", "tags": ["归档"],
        })
        assert call(port, "POST", "/timeline", expect=401, authorized=False)["detail"]

    # Creation timestamps are server-generated; pin them while the backend is
    # stopped so event-day and UTC-created-day cases are deterministic.
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "UPDATE entries SET created_at = ? WHERE id = ?",
            [
                ("2026-02-03T00:00:00.000000Z", private_note["id"]),
                ("2026-02-02T08:00:00.000000Z", event_note["id"]),
                ("2026-02-02T09:00:00.000000Z", created_note["id"]),
                ("2026-02-01T10:00:00.000000Z", same_a["id"]),
                ("2026-02-01T10:00:00.000000Z", same_b["id"]),
                ("2026-01-31T00:00:00.000000Z", earlier["id"]),
            ],
        )

    with backend(command, data) as port:
        def timeline(payload=None, expect=200, authorized=True):
            return call(port, "POST", "/timeline", payload or {}, expect=expect,
                        authorized=authorized)

        def ids(result):
            return [row["id"] for row in result["results"]]

        assert call(port, "POST", "/timeline", {}, expect=401, authorized=False)
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (22,)
        assert not list((data / "backups").glob("pre-v5-*"))

        tied = sorted([same_a["id"], same_b["id"]])
        expected = [
            private_note["id"], created_note["id"], event_note["id"], *tied, earlier["id"],
        ]
        full = timeline({"limit": 50})
        assert ids(full) == expected, full
        assert full["next_offset"] is None
        by_id = {row["id"]: row for row in full["results"]}
        assert by_id[event_note["id"]]["timeline_date"] == "2026-02-02"
        assert by_id[event_note["id"]]["date_source"] == "event"
        assert by_id[created_note["id"]]["timeline_date"] == "2026-02-02"
        assert by_id[created_note["id"]]["date_source"] == "created"
        assert by_id[private_note["id"]]["timeline_date"] == "2026-02-03"
        assert by_id[private_note["id"]]["date_source"] == "event"
        assert by_id[earlier["id"]]["timeline_date"] == "2026-01-31"
        assert by_id[earlier["id"]]["date_source"] == "event"
        assert all("body" not in row for row in full["results"])
        assert by_id[private_note["id"]]["private"]

        page_ids, offset, pages = [], 0, 0
        while True:
            page = timeline({"limit": 2, "offset": offset})
            pages += 1
            page_ids.extend(ids(page))
            if page["next_offset"] is None:
                assert len(page["results"]) <= 2
                break
            offset = page["next_offset"]
        assert page_ids == expected and pages == 3
        print("PASS event and UTC-created days, order, private visibility and stable pagination", flush=True)

        same_day = timeline({"date_from": "2026-02-02", "date_to": "2026-02-02"})
        assert ids(same_day) == [created_note["id"], event_note["id"]]
        assert ids(timeline({"date_to": "2026-02-01"})) == [*tied, earlier["id"]]
        assert ids(timeline({"date_from": "2026-02-02"})) == [
            private_note["id"], created_note["id"], event_note["id"],
        ]
        assert ids(timeline({"kind": "journal", "date_from": "2026-02-01",
                             "date_to": "2026-02-02"})) == [same_b["id"]]
        assert ids(timeline({"kind": "note", "date_from": "2026-02-01",
                             "date_to": "2026-02-02"})) == [
            created_note["id"], event_note["id"], same_a["id"],
        ]
        print("PASS inclusive date boundaries and combined kind/date filters", flush=True)

        assert ids(timeline({"q": "笔记"})) == [created_note["id"], event_note["id"]]
        assert ids(timeline({"q": "周岚"})) == [created_note["id"], event_note["id"]]
        assert ids(timeline({"q": "共同", "kind": "journal"})) == [same_b["id"]]
        assert ids(timeline({"tag": "read"})) == [created_note["id"]]
        assert ids(timeline({"tag": "时间线"})) == [event_note["id"], same_a["id"]]
        assert ids(timeline({"tag": "阅读"})) == [event_note["id"], same_b["id"]]
        assert ids(timeline({"tag": "工作"})) == [
            event_note["id"], same_a["id"], earlier["id"],
        ]
        assert ids(timeline({"category": "生活"})) == [
            same_b["id"],
        ]
        call(port, "POST", "/organization", {
            "action": "add_category", "ids": [same_a["id"]], "category": "阅读与兴趣",
        })
        assert ids(timeline({"category": "阅读与兴趣"})) == [same_a["id"]]
        assert ids(timeline({
            "q": "共同", "tag": "时间线", "category": "阅读与兴趣",
            "date_from": "2026-02-01", "date_to": "2026-02-01",
        })) == [same_a["id"]]
        assert ids(timeline({
            "q": "共同", "tag": "阅读", "category": "生活",
        })) == [same_b["id"]]
        assert timeline({"q": "共同", "tag": "时间线", "category": "生活"})[
            "results"
        ] == []
        assert ids(timeline({"q": "私密", "tag": "私密"})) == [private_note["id"]]
        assert timeline({"tag": ""})["results"] == []
        # A subsequent unfiltered request is the API-side reset baseline.
        assert ids(timeline({"limit": 50})) == expected
        print("PASS normalized keyword, exact knowledge tags, legacy journal categories and AND combinations", flush=True)

        def entity(name, kind="person"):
            return call(port, "POST", "/relationships/entity-create", {
                "kind": kind, "name": name, "description": "", "private": False,
            })

        def endpoint(kind, item):
            return {"kind": kind, "id": item["id"]}

        def relate(left, right, relation_type="involves"):
            return call(port, "POST", "/relationships/create", {
                "from": left, "to": right, "type": relation_type, "description": "",
            })

        person = entity("时间线人物")
        archived_person = entity("已归档人物")
        person_end = endpoint("entity", person)
        archived_end = endpoint("entity", archived_person)
        linked = {
            "event": endpoint("entry", event_note),
            "created": endpoint("entry", created_note),
            "same_a": endpoint("entry", same_a),
            "same_b": endpoint("entry", same_b),
            "earlier": endpoint("entry", earlier),
        }
        relate(linked["event"], person_end)
        # A second relation to the same entity must not duplicate the entry.
        relate(linked["event"], person_end, "related")
        # Reverse direction: the relation is stored canonicalized for ``related``.
        relate(person_end, linked["created"], "related")
        relate(linked["same_a"], person_end)
        relate(linked["same_b"], person_end)
        removed = relate(linked["earlier"], person_end)
        relate(linked["earlier"], archived_end)
        archived_person = call(port, "POST", "/relationships/entity-archive", {
            "id": archived_person["id"], "expected_version": archived_person["version"],
        })
        call(port, "POST", "/relationships/remove", {
            "id": removed["id"], "expected_version": removed["version"],
        })

        person_rows = timeline({"entity_id": person["id"]})
        person_ids = ids(person_rows)
        assert person_ids == [
            created_note["id"], event_note["id"], *tied,
        ], person_rows
        assert len(person_ids) == len(set(person_ids))
        assert timeline({"entity_id": archived_person["id"]})["results"] == []
        assert timeline({"entity_id": str(uuid4())})["results"] == []
        combined = timeline({
            "entity_id": person["id"], "kind": "note",
            "date_from": "2026-02-01", "date_to": "2026-02-02",
        })
        assert ids(combined) == [created_note["id"], event_note["id"], same_a["id"]]
        print("PASS bidirectional entity relations, dedup, removed and archived filtering", flush=True)

        call(port, "PUT", f"/entries/{created_note['id']}", {
            "kind": "note", "title": created_note["title"], "body": "正文已经修改",
            "expected_version": created_note["version"],
        })
        unchanged = timeline({"limit": 50})
        assert ids(unchanged) == expected
        assert {row["id"]: row for row in unchanged["results"]}[created_note["id"]][
            "timeline_date"
        ] == "2026-02-02"

        call(port, "PUT", f"/entries/{event_note['id']}", {
            "kind": "note", "title": event_note["title"], "event_date": "2026-02-04",
            "expected_version": event_note["version"],
        })
        after_move = timeline({"limit": 50})
        assert ids(after_move) == [
            event_note["id"], private_note["id"], created_note["id"], *tied, earlier["id"],
        ]
        assert {row["id"]: row for row in after_move["results"]}[event_note["id"]][
            "timeline_date"
        ] == "2026-02-04"
        print("PASS body edits keep position and event-date edits move the entry", flush=True)

        trashed = call(port, "POST", f"/entries/{private_note['id']}/trash", {
            "expected_version": private_note["version"],
        })
        assert private_note["id"] not in ids(timeline({"limit": 50}))
        call(port, "POST", f"/entries/{private_note['id']}/restore", {
            "expected_version": trashed["version"],
        })
        assert private_note["id"] in ids(timeline({"limit": 50}))

        trashed = call(port, "POST", f"/entries/{same_a['id']}/trash", {
            "expected_version": same_a["version"],
        })
        assert same_a["id"] not in ids(timeline({"entity_id": person["id"]}))
        call(port, "POST", f"/entries/{same_a['id']}/restore", {
            "expected_version": trashed["version"],
        })
        assert same_a["id"] in ids(timeline({"entity_id": person["id"]}))
        print("PASS trash hides timeline rows and restore returns them", flush=True)

        memory = call(port, "POST", "/memories", {
            "kind": "memory", "title": "时间线记忆", "body": "长期内容", "nature": "fact",
            "event_date": "2026-02-05",
            "sources": [{
                "entry_id": same_b["id"], "version": same_b["version"],
                "start": None, "end": None,
            }],
        }, expect=201)
        relate(endpoint("entry", memory), person_end)
        memory_row = next(row for row in timeline({"limit": 50})["results"]
                          if row["id"] == memory["id"])
        assert memory_row["timeline_date"] == "2026-02-05"
        assert memory_row["date_source"] == "event"
        assert memory["id"] in ids(timeline({"entity_id": person["id"]}))
        call(port, "POST", f"/memories/{memory['id']}/forget", {
            "expected_version": memory["version"],
        })
        assert memory["id"] not in ids(timeline({"limit": 50}))
        assert memory["id"] not in ids(timeline({"entity_id": person["id"]}))
        print("PASS memory appears on its event day and forgetting hides it everywhere", flush=True)

        for invalid in [
            {"date_from": "2026-02-02", "date_to": "2026-02-01"},
            {"date_from": "2026-02-30"},
            {"date_to": "2026-2-1"},
            {"kind": "diary"},
            {"limit": 0},
            {"limit": 51},
            {"offset": -1},
            {"entity_id": "../person"},
            {"q": "字" * 257},
            {"tag": "字" * 65},
            {"category": "字" * 101},
            {"deleted": True},
        ]:
            timeline(invalid, expect=422)
        assert timeline({"limit": 1})["next_offset"] == 1
        assert timeline({"limit": 50})["next_offset"] is None
        print("PASS authentication, strict request fields and rejected invalid filters", flush=True)

    with backend(command, data) as port:
        persisted = call(port, "POST", "/timeline", {"limit": 50})
        assert persisted["results"][0]["id"] == event_note["id"]
        assert memory["id"] not in [row["id"] for row in persisted["results"]]
    print("PASS the current library reopens without migration and keeps the timeline stable", flush=True)


def verify_material(command, root):
    data = root / "资料时间线"
    source = root / "外部资料"
    data.mkdir()
    source.mkdir()
    (source / "湖边.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"linked-image-bytes")
    with backend(command, data) as port:
        started = call(port, "POST", "/knowledge/sources", {
            "path": str(source), "recursive": False, "index_text": False,
        })
        assert started["item_count"] == 1, started
        entries = call(port, "GET", "/entries")
        assert len(entries) == 1 and entries[0]["material"]["type"] == "image"
        results = call(port, "POST", "/timeline", {"limit": 50})["results"]
        row = next(item for item in results if item["id"] == entries[0]["id"])
        assert row["material"]["type"] == "image", row
        assert "body" not in row
    print("PASS timeline rows expose material details for knowledge items", flush=True)


if __name__ == "__main__":
    executable = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(executable)] if executable.suffix == ".py" else [str(executable)]
    with TemporaryDirectory(prefix="zhiji-timeline-") as scratch:
        verify(command, Path(scratch))
    with TemporaryDirectory(prefix="zhiji-timeline-material-") as scratch:
        verify_material(command, Path(scratch))
