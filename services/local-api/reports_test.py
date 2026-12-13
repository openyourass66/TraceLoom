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

        def raw_entry(title, day, summary, keywords=(), tags=(), *, private=False,
                      private_result=False):
            entry_id = str(uuid4())
            connection.execute(
                "INSERT INTO entries (id, kind, title, body, event_date, category, tags, "
                "is_private, version, created_at, updated_at) "
                "VALUES (?, 'note', ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (entry_id, title, "目标测试正文", day, "目标",
                 json.dumps(list(tags), ensure_ascii=False), int(private),
                 f"{day}T00:00:00.000000Z", f"{day}T00:00:00.000000Z"),
            )
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, result, "
                "is_private, updated_at) VALUES (?, ?, 1, 'ready', ?, ?, ?)",
                (str(uuid4()), entry_id, result(summary, keywords, tags, "目标"),
                 int(private_result), f"{day}T00:00:00.000000Z"),
            )
            return entry_id

        raw_entry("计划练习乐器", "2023-08-01", "计划排练", ["钢琴", "合奏"])
        raw_entry("独奏", "2023-08-02", "练习音阶", ["钢琴"])
        concert = raw_entry("演出", "2023-08-03", "登台", ["合奏"])

        # Cross-year and cap checks for comparison months.
        cross_nov = raw_entry("跨年主题一", "2025-11-20", "跨年记录一", ["跨年"])
        raw_entry("跨年主题二", "2025-12-15", "跨年记录二", ["跨年"])
        cross_jan = raw_entry("跨年主题三", "2026-01-10", "跨年记录三", ["跨年"])
        month_ids = [
            raw_entry(f"长月 {month}", f"{month}-15", f"长月记录 {month}", ["长月"])
            for month in (
                "2024-12", "2025-01", "2025-02", "2025-03", "2025-04", "2025-05",
                "2025-06", "2025-07", "2025-08", "2025-09", "2025-10", "2025-11",
                "2025-12",
            )
        ]

        # A full calendar year keeps every active month for cross-month themes
        # while entries just outside the year stay out of items, clues and goals.
        annual_ids = [
            raw_entry(
                f"年度主题 {month:02d}", f"2025-{month:02d}-08",
                f"年度记录 {month:02d}", ["年度主题"],
            )
            for month in range(1, 13)
        ]
        annual_before = raw_entry(
            "年度范围前", "2024-12-20", "年度范围外记录", ["年度主题"],
        )
        annual_after = raw_entry(
            "年度范围后", "2026-01-05", "年度范围外记录", ["年度主题"],
        )
        annual_private = raw_entry(
            "年度私密", "2025-07-09", "私密年度记录", ["年度主题"], private=True,
        )
        annual_private_result = raw_entry(
            "年度私密结果", "2025-08-09", "私密年度结果", ["年度主题"],
            private_result=True,
        )
        annual_plan = raw_entry(
            "计划年度写作", "2025-01-05", "计划全年写作", ["年度写作"],
        )
        annual_latest = raw_entry(
            "年度写作完成", "2025-11-18", "完成年度写作", ["年度写作"],
        )

        # Goal clues: follow-up, repeated plan, same-day exclusion, private
        # origin/follow-up exclusion and no follow-up.
        english = raw_entry("计划学习英语", "2026-06-01", "计划每天学习英语", ["英语"])
        english_later = raw_entry("英语学习进展", "2026-06-10", "完成英语打卡", ["英语"])
        run_plan = raw_entry("计划每周跑步", "2026-05-01", "计划每周跑步三次", ["跑步"])
        run_repeat = raw_entry("打算每天跑步", "2026-05-15", "打算每天跑步", ["跑步"])
        run_later = raw_entry("跑步完成记录", "2026-05-20", "跑步打卡三次", ["跑步"])
        travel = raw_entry("计划独自旅行", "2026-04-01", "计划独自旅行", ["旅行"], ["目标"])
        paint = raw_entry("决定学习绘画", "2026-03-01", "决定学习绘画", ["绘画"])
        raw_entry("绘画同日记录", "2026-03-01", "绘画同日记录", ["绘画"])
        fitness = raw_entry("计划健身", "2026-02-10", "计划开始健身", ["健身"])
        private_fitness = raw_entry(
            "健身私密记录", "2026-02-20", "私密健身记录", ["健身"], private=True,
        )
        garden = raw_entry("计划园艺", "2026-02-05", "计划整理花园", ["园艺"], ["目标"])
        private_garden = raw_entry(
            "园艺私密结果", "2026-02-25", "私密园艺记录", ["园艺"], ["目标"],
            private_result=True,
        )
        early = raw_entry("立志早起", "2026-01-15", "立志每天早起", ["早起"])

    with backend(command, data) as port:
        def report(**overrides):
            return call(port, "POST", ROUTE, {**RANGE, **overrides})

        def ids(page):
            return [item["entry_id"] for item in page["items"]]

        music = report(date_from="2023-08-01", date_to="2023-08-31")
        assert music["goals"][0]["topic"] == "合奏"
        assert music["goals"][0]["latest"]["entry_id"] == concert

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
            assert set(comparison) == {"name", "count", "days", "months", "first", "last"}
            assert set(comparison["first"]) == public_keys
            assert set(comparison["last"]) == public_keys
            assert comparison["days"] == 2
            assert all(set(month) == {"month", "count"} for month in comparison["months"])
        # "阅读" repeats as a keyword and tag in one record and across days;
        # both are counted once per record.
        assert (comparisons["阅读"]["count"], comparisons["阅读"]["days"]) == (2, 2)
        assert comparisons["阅读"]["months"] == [{"month": "2026-12", "count": 2}]
        assert comparisons["人物"]["months"] == [{"month": "2026-12", "count": 2}]
        assert comparisons["周报"]["months"] == [{"month": "2026-12", "count": 2}]
        assert first["goals"] == []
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
        assert weekly["comparisons"][0]["months"] == [{"month": "2026-12", "count": 2}]
        assert weekly["comparisons"][0]["first"] == by_id[a["id"]]
        assert weekly["comparisons"][0]["last"] == by_id[c["id"]]
        assert weekly["goals"] == []
        assert report(q="私密")["comparisons"] == []
        assert report(q="私密")["goals"] == []
        print("PASS NFKC keyword, title, summary, tag, category and direct entity filters", flush=True)

        scoped = report(date_from="2026-12-05", date_to="2026-12-09")
        assert ids(scoped) == [e["id"], f["id"], h["id"], b["id"]]
        scoped_items = {item["entry_id"]: item for item in scoped["items"]}
        assert [item["name"] for item in scoped["comparisons"]] == ["人物"]
        assert (scoped["comparisons"][0]["count"], scoped["comparisons"][0]["days"]) == (2, 2)
        assert scoped["comparisons"][0]["months"] == [{"month": "2026-12", "count": 2}]
        assert scoped["comparisons"][0]["first"] == scoped_items[f["id"]]
        assert scoped["comparisons"][0]["last"] == scoped_items[e["id"]]
        assert ids(report(date_from="2026-12-12", date_to="2026-12-12")) == [c["id"]]
        assert ids(report(date_from="2026-11-01", date_to="2026-11-30")) == [j["id"]]
        empty = report(date_from="2027-01-01", date_to="2027-01-31")
        assert empty["total"] == 0 and empty["topics"] == [] and empty["items"] == []
        assert empty["comparisons"] == [] and empty["goals"] == []
        rejected = call(port, "POST", ROUTE, {
            "date_from": "2027-01-01", "date_to": "2027-01-31",
            "action": "save", "fingerprint": empty["fingerprint"],
        }, expect=409)
        assert rejected["detail"] == "REPORT_EMPTY"
        same_day = report(date_from="2026-09-01", date_to="2026-09-30")
        assert same_day["total"] == 3 and len(same_day["items"]) == 3
        assert same_day["topics"] == [{"name": "同日", "count": 3}]
        assert same_day["comparisons"] == []
        assert same_day["goals"] == []
        bulk = report(date_from="2026-10-01", date_to="2026-10-02")
        assert bulk["total"] == 105 and len(bulk["items"]) == 100
        assert bulk["topics"] == [{"name": "批量", "count": 105}]
        assert len(bulk["comparisons"]) == 1
        batch = bulk["comparisons"][0]
        assert (batch["name"], batch["count"], batch["days"]) == ("批量", 105, 2)
        assert batch["months"] == [{"month": "2026-10", "count": 105}]
        assert set(batch["first"]) == public_keys and set(batch["last"]) == public_keys
        assert batch["first"]["day"] == "2026-10-01"
        assert batch["last"]["day"] == "2026-10-02"
        assert bulk["goals"] == []
        print("PASS inclusive dates, empty reports, same-day exclusion, 100-item cap and full-candidate comparisons", flush=True)

        cross_page = report(date_from="2025-11-01", date_to="2026-01-31")
        cross = {item["name"]: item for item in cross_page["comparisons"]}["跨年"]
        assert (cross["count"], cross["days"]) == (3, 3)
        assert cross["months"] == [
            {"month": "2025-11", "count": 1},
            {"month": "2025-12", "count": 1},
            {"month": "2026-01", "count": 1},
        ]
        assert cross["first"]["entry_id"] == cross_nov
        assert cross["last"]["entry_id"] == cross_jan
        print("PASS cross-year months stay in ascending order", flush=True)

        annual_page = report(date_from="2025-01-01", date_to="2025-12-31")
        annual_item_ids = ids(annual_page)
        assert all(entry_id in annual_item_ids for entry_id in annual_ids)
        assert annual_before not in annual_item_ids and annual_after not in annual_item_ids
        assert annual_private not in annual_item_ids
        assert annual_private_result not in annual_item_ids
        annual_comparison = {
            item["name"]: item for item in annual_page["comparisons"]
        }["年度主题"]
        assert (annual_comparison["count"], annual_comparison["days"]) == (12, 12)
        assert annual_comparison["months"] == [
            {"month": f"2025-{month:02d}", "count": 1} for month in range(1, 13)
        ]
        assert annual_comparison["first"]["entry_id"] == annual_ids[0]
        assert annual_comparison["last"]["entry_id"] == annual_ids[-1]
        assert annual_page["comparisons"][0]["name"] == "年度主题"
        annual_goals = {goal["topic"]: goal for goal in annual_page["goals"]}
        assert annual_goals["年度写作"]["origin"]["entry_id"] == annual_plan
        assert annual_goals["年度写作"]["latest"]["entry_id"] == annual_latest
        annual_filtered = report(
            date_from="2025-01-01", date_to="2025-12-31", q="年度主题",
        )
        assert set(ids(annual_filtered)) == set(annual_ids)
        assert annual_filtered["comparisons"][0]["months"] == annual_comparison["months"]
        print("PASS annual range keeps cross-month themes, goal clues and excludes outside data", flush=True)

        month_page = report(date_from="2024-12-01", date_to="2025-12-31")
        month_comparison = {
            item["name"]: item for item in month_page["comparisons"]
        }["长月"]
        assert (month_comparison["count"], month_comparison["days"]) == (13, 13)
        assert [item["month"] for item in month_comparison["months"]] == [
            f"2025-{month:02d}" for month in range(1, 13)
        ]
        assert all(item["count"] == 1 for item in month_comparison["months"])
        assert month_ids[0] in ids(month_page)
        print("PASS only the most recent 12 active months are kept", flush=True)

        goal_page = report(date_from="2026-01-01", date_to="2026-06-30")
        goals = goal_page["goals"]
        assert len(goals) == 5
        assert all(set(goal) == {"origin", "latest", "topic"} for goal in goals)
        goal_items = {item["entry_id"]: item for item in goal_page["items"]}
        assert [goal["origin"]["entry_id"] for goal in goals] == [
            english, run_plan, travel, paint, fitness,
        ]
        assert [goal["topic"] for goal in goals] == ["英语", "跑步", "", "", ""]
        assert goals[0]["origin"] == goal_items[english]
        assert goals[0]["latest"] == goal_items[english_later]
        assert goals[0]["origin"]["title"] == "计划学习英语"
        assert goals[0]["origin"]["summary"] == "计划每天学习英语"
        assert goals[0]["latest"]["title"] == "英语学习进展"
        assert goals[1]["origin"] == goal_items[run_plan]
        assert goals[1]["latest"] == goal_items[run_later]
        assert goals[1]["origin"]["entry_id"] != run_repeat
        assert sum(goal["origin"]["entry_id"] == run_repeat for goal in goals) == 0
        assert goals[2]["origin"]["entry_id"] == travel and goals[2]["latest"] is None
        assert goals[3]["origin"]["entry_id"] == paint and goals[3]["latest"] is None
        assert goals[4]["origin"]["entry_id"] == fitness and goals[4]["latest"] is None
        assert {garden, early}.isdisjoint({goal["origin"]["entry_id"] for goal in goals})
        print("PASS goal follow-ups, repeated plans, same-day exclusion, no follow-up and 5-item cap", flush=True)

        english_query = report(
            date_from="2026-01-01", date_to="2026-06-30", q="英语",
        )
        assert ids(english_query) == [english_later, english]
        assert len(english_query["goals"]) == 1
        assert english_query["goals"][0]["origin"]["entry_id"] == english
        assert english_query["goals"][0]["latest"]["entry_id"] == english_later
        assert english_query["goals"][0]["topic"] == "英语"

        fitness_query = report(
            date_from="2026-02-01", date_to="2026-02-28", q="健身",
        )
        assert ids(fitness_query) == [fitness]
        assert private_fitness not in ids(fitness_query)
        assert len(fitness_query["goals"]) == 1
        assert fitness_query["goals"][0]["origin"] == goal_items[fitness]
        assert fitness_query["goals"][0]["latest"] is None
        assert fitness_query["goals"][0]["topic"] == ""

        garden_query = report(
            date_from="2026-02-01", date_to="2026-02-28", q="园艺",
        )
        assert ids(garden_query) == [garden]
        assert private_garden not in ids(garden_query)
        assert len(garden_query["goals"]) == 1
        assert garden_query["goals"][0]["origin"]["entry_id"] == garden
        assert garden_query["goals"][0]["latest"] is None

        private_query = report(
            date_from="2026-01-01", date_to="2026-06-30", q="私密",
        )
        assert ids(private_query) == [] and private_query["goals"] == []
        print("PASS goal query filtering and private origin/follow-up exclusion", flush=True)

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
