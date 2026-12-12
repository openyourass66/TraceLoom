"""Verify the local review report API against an isolated real workspace.

Run from the project root with ``python services/local-api/reports_test.py``.
Pass a packaged sidecar executable as the first argument to exercise a build.
"""

from argparse import ArgumentParser
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from workspace_test import backend, call

ROUTE = "/automatic-organization/reports"
RANGE = {"date_from": "2026-12-01", "date_to": "2026-12-31"}


def verify(command, root: Path) -> None:
    data = root / "回顾 报告库"
    data.mkdir()
    database = data / "zhiji.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA user_version = 0")

    with backend(command, data) as port:
        call(port, "POST", ROUTE, dict(RANGE), expect=401, authorized=False)

        def reject(body):
            call(port, "POST", ROUTE, body, expect=422)

        reject({})
        reject({"date_from": "2026-12-01"})
        reject({**RANGE, "date_to": "2026-12-32"})
        reject({**RANGE, "date_from": "2026-12-31", "date_to": "2026-12-01"})
        reject({**RANGE, "unexpected": True})
        reject({**RANGE, "q": "字" * 129})
        reject({**RANGE, "action": "delete"})
        reject({**RANGE, "action": "save"})
        reject({**RANGE, "action": "save", "fingerprint": "0" * 63})

        def note(title, **extra):
            return call(port, "POST", "/entries", {
                "kind": "note", "title": title, "body": extra.pop("body", ""), **extra,
            }, expect=201)

        a = note("周报种子", body="正文包含隐藏词", event_date="2026-12-11",
                 category="工作", tags=["项目甲"])
        b = note("月报阅读", event_date="2026-12-05", category="生活", tags=["阅读"])
        c = note("无事件记录", category="生活", tags=["周报"])
        d = note("私密周报", event_date="2026-12-10", privacy_level="private")
        e = note("实体连接", event_date="2026-12-09", category="工作")
        f = note("归档实体", event_date="2026-12-08", category="工作")
        g = note("删除记录", event_date="2026-12-07", category="工作")
        h = note("版本更新", event_date="2026-12-06", category="工作")
        i = note("撤回结果", event_date="2026-12-04", category="工作")
        j = note("范围外", event_date="2026-11-30", category="工作")
        k = note("私密结果", event_date="2026-12-03", category="工作")
        l = note("实体标签", event_date="2026-12-02", category="工作")
        m = note("损坏结果", event_date="2026-12-01", category="工作")
        call(port, "POST", f"/entries/{g['id']}/trash", {"expected_version": g["version"]})

        def entity(name, **extra):
            return call(port, "POST", "/relationships/entity-create", {
                "kind": "person", "name": name, "description": "", **extra,
            })

        def relate(entry, target):
            return call(port, "POST", "/relationships/create", {
                "from": {"kind": "entry", "id": entry["id"]},
                "to": {"kind": "entity", "id": target["id"]},
                "type": "involves", "description": "",
            })

        person = entity("回顾人物")
        relate(e, person)
        archived = entity("已归档人物")
        relate(f, archived)
        call(port, "POST", "/relationships/entity-archive", {
            "id": archived["id"], "expected_version": archived["version"],
        })
        private_person = entity("私密人物", privacy_level="private")
        relate(l, private_person)

    def result(summary, keywords=(), tags=(), category="工作"):
        return json.dumps({
            "summary": summary, "keywords": list(keywords),
            "tags": list(tags), "category": category,
        }, ensure_ascii=False)

    with closing(sqlite3.connect(database)) as connection, connection:
        # Pin the created day for the entry that has no event date.
        connection.execute(
            "UPDATE entries SET created_at = ? WHERE id = ?",
            ("2026-12-12T23:59:00.000000Z", c["id"]),
        )

        def add(entry, content, *, status="ready", private=False, version=None):
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, result, "
                "is_private, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (str(uuid4()), entry["id"], version or entry["version"], status, content,
                 int(private), "2026-12-12T12:00:00.000000Z"),
            )

        add(a, result("完成项目甲复盘", ["复盘", "项目甲"], ["周报"], "工作"))
        add(b, result("阅读了历史书籍", ["阅读", "阅读", "ＡＢＣ"], ["阅读", "月报"], "生活"))
        add(c, result("无事件日记录", ["记录", "阅读"], ["周报"], "生活"))
        add(d, result("私密条目不应出现", ["私密"], ["私密"], "工作"))
        add(e, result("参与一次讨论", ["讨论"], ["人物"], "工作"))
        add(f, result("归档实体旧连接", ["归档"], ["人物"], "工作"))
        add(g, result("删除后不应出现", ["删除"], ["删除"], "工作"))
        add(h, result("旧版本回顾", ["旧版本"], ["版本"], "工作"))
        add(i, None, status="withdrawn")
        add(j, result("范围外记录", ["范围"], ["范围"], "工作"))
        add(k, result("私密结果不应出现", ["私密结果"], ["私密"], "工作"), private=True)
        add(l, result("实体连接正常", ["实体"], ["实体"], "工作"))
        add(m, "{not-json")

        # A separate month verifies the 100-item display cap while topics and
        # comparisons still count every available record.
        for index in range(105):
            entry_id = str(uuid4())
            day = "2026-10-02" if index == 0 else "2026-10-01"
            connection.execute(
                "INSERT INTO entries (id, kind, title, body, event_date, category, tags, "
                "is_private, version, created_at, updated_at) "
                "VALUES (?, 'note', ?, ?, ?, ?, '[]', 0, 1, ?, ?)",
                (entry_id, f"批量 {index}", "批量正文", day, "批量",
                 f"{day}T00:00:00.000000Z", f"{day}T00:00:00.000000Z"),
            )
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, result, "
                "is_private, updated_at) VALUES (?, ?, 1, 'ready', ?, 0, ?)",
                (str(uuid4()), entry_id,
                 result(f"批量摘要 {index}", ["批量"], ["批量"], "批量"),
                 f"{day}T00:00:00.000000Z"),
            )

        # Three records on one day only: the topic is not a comparison.
        for index in range(3):
            entry_id = str(uuid4())
            connection.execute(
                "INSERT INTO entries (id, kind, title, body, event_date, category, tags, "
                "is_private, version, created_at, updated_at) "
                "VALUES (?, 'note', ?, ?, ?, ?, '[]', 0, 1, ?, ?)",
                (entry_id, f"同日 {index}", "同日正文", "2026-09-15", "同日",
                 "2026-09-15T00:00:00.000000Z", "2026-09-15T00:00:00.000000Z"),
            )
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, result, "
                "is_private, updated_at) VALUES (?, ?, 1, 'ready', ?, 0, ?)",
                (str(uuid4()), entry_id,
                 result(f"同日摘要 {index}", ["同日"], ["同日"], "同日"),
                 "2026-09-15T00:00:00.000000Z"),
            )

    with backend(command, data) as port:
        def report(**overrides):
            return call(port, "POST", ROUTE, {**RANGE, **overrides})

        def ids(page):
            return [item["entry_id"] for item in page["items"]]

        first = report()
        assert first["total"] == 7 and len(first["items"]) == 7, first
        assert ids(first) == [c["id"], a["id"], e["id"], f["id"], h["id"], b["id"], l["id"]]
        assert len(ids(first)) == len(set(ids(first)))
        assert first["status"] == "new"
        assert len(first["fingerprint"]) == 64
        assert all(character in "0123456789abcdef" for character in first["fingerprint"])
        assert all(set(item) == {
            "entry_id", "version", "title", "day", "summary",
            "category", "keywords", "tags",
        } for item in first["items"])
        by_id = {item["entry_id"]: item for item in first["items"]}
        assert by_id[c["id"]]["day"] == "2026-12-12"
        assert by_id[b["id"]]["keywords"] == ["阅读", "ＡＢＣ"]
        assert by_id[b["id"]]["tags"] == ["阅读", "月报"]
        assert by_id[a["id"]]["version"] == a["version"]
        assert len(first["topics"]) == 8
        topics = {topic["name"]: topic["count"] for topic in first["topics"]}
        assert {topic["name"] for topic in first["topics"][:3]} == {"人物", "周报", "阅读"}
        assert (topics["人物"], topics["周报"], topics["阅读"]) == (2, 2, 2)
        assert [comparison["name"] for comparison in first["comparisons"]] == [
            "人物", "周报", "阅读",
        ]
        comparisons = {
            comparison["name"]: comparison for comparison in first["comparisons"]
        }
        public_keys = set(by_id[a["id"]])
        for comparison in first["comparisons"]:
            assert set(comparison) == {"name", "count", "days", "first", "last"}
            assert set(comparison["first"]) == public_keys
            assert set(comparison["last"]) == public_keys
            assert comparison["days"] == 2
        # "阅读" repeats as a keyword and tag in one record and across days;
        # both are counted once per record.
        assert (comparisons["阅读"]["count"], comparisons["阅读"]["days"]) == (2, 2)
        assert comparisons["阅读"]["first"] == by_id[b["id"]]
        assert comparisons["阅读"]["last"] == by_id[c["id"]]
        assert comparisons["人物"]["first"] == by_id[f["id"]]
        assert comparisons["人物"]["last"] == by_id[e["id"]]
        assert comparisons["周报"]["first"] == by_id[a["id"]]
        assert comparisons["周报"]["last"] == by_id[c["id"]]
        compared_ids = {
            comparison[key]["entry_id"]
            for comparison in first["comparisons"] for key in ("first", "last")
        }
        assert d["id"] not in compared_ids and k["id"] not in compared_ids
        assert not {"私密", "私密结果"} & set(comparisons)
        print("PASS privacy, withdrawal, deletion, stale versions, fallback day, order, topics and comparisons", flush=True)

        assert ids(report(q="周报")) == [c["id"], a["id"]]
        assert ids(report(q="项目甲")) == [a["id"]]
        assert ids(report(q="记录")) == [c["id"]]
        assert ids(report(q="abc")) == [b["id"]]
        assert ids(report(q="工作")) == [a["id"], e["id"], f["id"], h["id"], l["id"]]
        assert ids(report(q="回顾人物")) == [e["id"]]
        assert ids(report(q="已归档人物")) == []
        assert ids(report(q="私密人物")) == []
        assert ids(report(q="私密")) == []
        assert ids(report(q="隐藏词")) == []
        assert ids(report(q=" ")) == ids(first)
        weekly = report(q="周报")
        assert ids(weekly) == [c["id"], a["id"]]
        assert [item["name"] for item in weekly["comparisons"]] == ["周报"]
        assert (weekly["comparisons"][0]["count"], weekly["comparisons"][0]["days"]) == (2, 2)
        assert weekly["comparisons"][0]["first"] == by_id[a["id"]]
        assert weekly["comparisons"][0]["last"] == by_id[c["id"]]
        assert report(q="私密")["comparisons"] == []
        print("PASS NFKC keyword, title, summary, tag, category and direct entity filters", flush=True)

        scoped = report(date_from="2026-12-05", date_to="2026-12-09")
        assert ids(scoped) == [e["id"], f["id"], h["id"], b["id"]]
        scoped_items = {item["entry_id"]: item for item in scoped["items"]}
        assert [item["name"] for item in scoped["comparisons"]] == ["人物"]
        assert (scoped["comparisons"][0]["count"], scoped["comparisons"][0]["days"]) == (2, 2)
        assert scoped["comparisons"][0]["first"] == scoped_items[f["id"]]
        assert scoped["comparisons"][0]["last"] == scoped_items[e["id"]]
        assert ids(report(date_from="2026-12-12", date_to="2026-12-12")) == [c["id"]]
        assert ids(report(date_from="2026-11-01", date_to="2026-11-30")) == [j["id"]]
        empty = report(date_from="2027-01-01", date_to="2027-01-31")
        assert empty["total"] == 0 and empty["topics"] == [] and empty["items"] == []
        assert empty["comparisons"] == []
        rejected = call(port, "POST", ROUTE, {
            "date_from": "2027-01-01", "date_to": "2027-01-31",
            "action": "save", "fingerprint": empty["fingerprint"],
        }, expect=409)
        assert rejected["detail"] == "REPORT_EMPTY"
        same_day = report(date_from="2026-09-01", date_to="2026-09-30")
        assert same_day["total"] == 3 and len(same_day["items"]) == 3
        assert same_day["topics"] == [{"name": "同日", "count": 3}]
        assert same_day["comparisons"] == []
        bulk = report(date_from="2026-10-01", date_to="2026-10-02")
        assert bulk["total"] == 105 and len(bulk["items"]) == 100
        assert bulk["topics"] == [{"name": "批量", "count": 105}]
        assert len(bulk["comparisons"]) == 1
        batch = bulk["comparisons"][0]
        assert (batch["name"], batch["count"], batch["days"]) == ("批量", 105, 2)
        assert set(batch["first"]) == public_keys and set(batch["last"]) == public_keys
        assert batch["first"]["day"] == "2026-10-01"
        assert batch["last"]["day"] == "2026-10-02"
        print("PASS inclusive dates, empty reports, same-day exclusion, 100-item cap and full-candidate comparisons", flush=True)

        saved = report(action="save", fingerprint=first["fingerprint"])
        assert saved["status"] == "saved" and saved["fingerprint"] == first["fingerprint"]
        assert saved["comparisons"] == first["comparisons"]
        assert report()["status"] == "saved"
        assert report(action="save", fingerprint=first["fingerprint"])["status"] == "saved"

    with backend(command, data) as port:
        def report(**overrides):
            return call(port, "POST", ROUTE, {**RANGE, **overrides})

        def ids(page):
            return [item["entry_id"] for item in page["items"]]

        persisted = report()
        assert persisted["status"] == "saved"
        assert persisted["fingerprint"] == saved["fingerprint"]
        assert persisted["comparisons"] == first["comparisons"]
        call(port, "PUT", f"/entries/{h['id']}", {
            "kind": "note", "title": h["title"], "body": "版本已经更新",
            "event_date": "2026-12-06", "category": "工作", "tags": [],
            "expected_version": h["version"],
        })
        changed = report()
        assert changed["fingerprint"] != persisted["fingerprint"]
        assert changed["status"] == "new" and changed["total"] == 6 and h["id"] not in ids(changed)
        stale = call(port, "POST", ROUTE, {
            **RANGE, "action": "save", "fingerprint": persisted["fingerprint"],
        }, expect=409)
        assert stale["detail"] == "REPORT_STALE"
        call(port, "POST", ROUTE, {**RANGE, "action": "reset"}, expect=422)
        ignored = report(action="ignore", fingerprint=changed["fingerprint"])
        assert ignored["status"] == "ignored" and ignored["fingerprint"] == changed["fingerprint"]
        assert report()["status"] == "ignored"

    with backend(command, data) as port:
        def report(**overrides):
            return call(port, "POST", ROUTE, {**RANGE, **overrides})

        persisted = report()
        assert persisted["status"] == "ignored"
        assert persisted["fingerprint"] == ignored["fingerprint"]
        reset = report(action="reset", fingerprint=persisted["fingerprint"])
        assert reset["status"] == "new" and reset["fingerprint"] == persisted["fingerprint"]
        assert report()["status"] == "new"

    with backend(command, data) as port:
        final = call(port, "POST", ROUTE, dict(RANGE))
        assert final["status"] == "new"
        assert final["fingerprint"] == reset["fingerprint"]
    print("PASS save/ignore/reset persistence, restart recovery and stale-decision rejection", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", type=Path, default=Path(__file__).with_name("main.py"))
    target = parser.parse_args().target.resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-reports-") as scratch:
        verify(command, Path(scratch))
