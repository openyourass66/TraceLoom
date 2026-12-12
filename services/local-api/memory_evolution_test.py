"""Exercise local comparison, privacy and visibility through a real isolated workspace."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from memory_evolution import _signal
from workspace_test import backend, call


def check_short_signals():
    cases = (
        ("我喜欢阅读", "我喜爱阅读", "same"),
        ("我居住在杭州", "我住在杭州", "same"),
        ("我打算周末去爬山", "我计划周末去爬山", "same"),
        ("我喜欢阅读", "我不喜欢阅读", "opposite"),
        ("我支持这个方案", "我反对这个方案", "opposite"),
        ("我同意这个方案", "我拒绝这个方案", "opposite"),
        ("我喜欢咖啡", "我讨厌咖啡", "opposite"),
        ("我支持这个方案", "她反对这个方案", "different"),
        ("我支持这个方案", "我反对那个方案", "different"),
        ("我不支持这个方案", "我不反对这个方案", "different"),
        ("我不喜欢不喜欢阅读", "我喜欢阅读", "different"),
        ("你支持这个方案吗？", "你反对这个方案吗？", "different"),
        ("你不喜欢阅读吗", "我喜欢阅读", "different"),
        ("每天跑3公里", "每天跑3.0公里", "same"),
        ("每天跑3公里", "每天跑3000米", "same"),
        ("每天跑1.5小时", "每天跑90分钟", "same"),
        ("每天喝2000毫升水", "每天喝2升水", "same"),
        ("每天吃2000克", "每天吃2公斤", "same"),
        ("每天跑3公里", "每天跑4米", "quantity"),
        ("我跑3公里", "他跑3000米", "different"),
        ("每天跑3公里", "每天跑4小时", "different"),
        ("每天跑3公里", "每天走3000米", "different"),
    )
    for left, right, expected in cases:
        actual = _signal(left, right)
        assert actual == expected, (left, right, actual, expected)
    print("PASS synonym rewrites, constrained opposites, unit conversions and rejected counterexamples")


def verify(command, directory):
    check_short_signals()
    with backend(command, directory) as port:
        def post(path, data, expect=200):
            return call(port, "POST", path, data, expect=expect)

        def record(body, date, title="阅读计划", level="normal", tags=None):
            note = post("/entries", {
                "kind": "note", "title": title, "body": body, "privacy_level": level,
            }, 201)
            return post("/memories", {
                "title": title, "body": body, "event_date": date, "kind": "memory",
                "memory_type": "state", "nature": "fact", "tags": tags or ["兴趣"],
                "sources": [{"entry_id": note["id"], "version": 1}],
            }, 201)

        day = "2026-03-01"
        first = record("我不喜欢阅读", "2025-01-01")
        base = record("我喜欢阅读。", day)
        opposite = record("我不喜欢阅读。", day, level="private")
        other = record("我喜欢阅读", None, title="近况", level="local_only")
        unknown = record("我不喜欢阅读", None)
        unrelated = record("我不喜欢阅读", day, title="无关内容", tags=["其他"])
        path = "/memories/" + base["id"] + "/evolution"
        call(port, "POST", path, {}, expect=401, authorized=False)
        post(path, {"tag": "其他"}, 422)
        post(path, {"limit": 0}, 422)
        post(path, {"offset": -1}, 422)
        page = post(path, {"limit": 2})
        assert page["next_offset"] == 2 and page["results"][0]["id"] == first["id"]
        tail = post(path, {"limit": 2, "offset": 2})
        assert tail["next_offset"] is None
        rows = page["results"] + tail["results"]
        assert rows == post(path, {})["results"] and len(rows) == 4
        by_id = {row["id"]: row for row in rows}
        assert by_id[base["id"]]["signal"] == "anchor"
        assert by_id[first["id"]]["timing"] == "different_day"
        assert by_id[first["id"]]["signal"] == "opposite"
        assert by_id[unknown["id"]]["timing"] == "unknown"
        match = by_id[opposite["id"]]
        assert (match["signal"], match["timing"], match["privacy_level"]) == ("opposite", "same_day", "private")
        tagged = post(path, {"tag": "兴趣"})["results"]
        assert len(tagged) == 5
        extra, = [row for row in tagged if row["id"] == other["id"]]
        assert extra["signal"] == "same" and extra["privacy_level"] == "local_only"

        # Cross-source comparison ignores titles and tags, but never compares a
        # memory with one citing the same original entry.
        base_source = base["memory"]["sources"][0]["entry_id"]
        same_source = post("/memories", {
            "title": "转载", "body": "我不喜欢阅读", "event_date": day, "kind": "memory",
            "memory_type": "state", "nature": "fact", "tags": ["兴趣"],
            "sources": [{"entry_id": base_source, "version": 1}],
        }, 201)
        orphan = record("我不喜欢阅读", day, title="失效出处")
        call(port, "POST", "/entries/" + orphan["memory"]["sources"][0]["entry_id"] + "/trash",
             {"expected_version": 1})
        unavailable = post("/memories/" + orphan["id"] + "/evolution", {"cross_source": True})
        assert [r["id"] for r in unavailable["results"]] == [orphan["id"]]
        cross = post(path, {"cross_source": True})
        ids = [row["id"] for row in cross["results"]]
        assert cross["next_offset"] is None and len(ids) == 6
        assert ids[0] == first["id"] and ids.count(base["id"]) == 1
        assert same_source["id"] not in ids and orphan["id"] not in ids
        cross_by_id = {row["id"]: row for row in cross["results"]}
        assert cross_by_id[base["id"]]["signal"] == "anchor"
        assert cross_by_id[other["id"]]["signal"] == "same"
        assert cross_by_id[unrelated["id"]]["signal"] == "opposite"
        assert cross_by_id[first["id"]]["timing"] == "different_day"
        assert (cross_by_id[opposite["id"]]["signal"], cross_by_id[opposite["id"]]["timing"]) == (
            "opposite", "same_day")
        assert {row["signal"] for row in cross["results"]} == {"anchor", "same", "opposite"}
        assert post(path, {"cross_source": True, "tag": "兴趣"}, 422)
        pages = [post(path, {"cross_source": True, "limit": 2})]
        while pages[-1]["next_offset"] is not None:
            pages.append(post(path, {"cross_source": True, "limit": 2,
                                     "offset": pages[-1]["next_offset"]}))
        assert [page["next_offset"] for page in pages] == [2, 4, None]
        assert [row["id"] for page in pages for row in page["results"]] == ids

        quantity = record("每天跑３公里", day, "运动")
        for text in ("每天跑4公里", "每天跑3.0公里", "每天走4公里", "每天跑4米",
                     "每天跑3000米", "每天跑4小时"):
            record(text, day, "运动")
        amounts = post("/memories/" + quantity["id"] + "/evolution", {})["results"]
        assert [item["excerpt"] for item in amounts if item["signal"] == "quantity"] == [
            "每天跑4公里", "每天跑4米"]
        assert [item["excerpt"] for item in amounts if item["signal"] == "same"] == [
            "每天跑3.0公里", "每天跑3000米"]
        # Equivalent converted amounts stay same, same-dimension changes are
        # quantities, and other dimensions or contexts are not compared.
        assert not any(row["signal"] == "opposite" for row in amounts)
        cross_amounts = post("/memories/" + quantity["id"] + "/evolution",
                             {"cross_source": True})["results"]
        assert {row["signal"] for row in cross_amounts} == {"anchor", "same", "quantity"}
        assert [row["excerpt"] for row in cross_amounts if row["signal"] == "quantity"] == [
            "每天跑4公里", "每天跑4米"]
        many = record("我喜欢阅读", day, "多页", tags=["ＡＢＣ"])
        for index in range(21):
            record(f"样例 {index}", day, "多页", tags=["abc"])
        more = "/memories/" + many["id"] + "/evolution"
        head = post(more, {"tag": "ＡＢＣ"})
        rest = post(more, {"tag": "ＡＢＣ", "offset": head["next_offset"]})
        assert head["next_offset"] == 20 and rest["next_offset"] is None
        assert len({item["id"] for item in head["results"] + rest["results"]}) == 22
        assert len(head["results"]) == 20 and len(rest["results"]) == 2
        long = record("文" * 4100 + "喜欢阅读", day, "长文")
        record("文" * 4100 + "不喜欢阅读", day, "长文")
        long_rows = post("/memories/" + long["id"] + "/evolution", {})["results"]
        assert all(item["truncated"] and len(item["excerpt"]) == 240 for item in long_rows)
        assert {item["signal"] for item in long_rows} == {"anchor", "different"}
        long_cross = post("/memories/" + long["id"] + "/evolution", {"cross_source": True})["results"]
        assert [item["id"] for item in long_cross] == [long["id"]]
        print("PASS default page boundary, NFKC tags and long content cutoff")
        print("PASS chronological paging, shared tags, explicit dates, privacy, polarity and numeric changes")
        post("/entries/" + unknown["id"] + "/trash", {"expected_version": 1})
        post("/memories/" + opposite["id"] + "/forget", {"expected_version": 1})
        assert [item["id"] for item in post(path, {})["results"]] == [first["id"], base["id"]]
        cross_after = {item["id"] for item in post(path, {"cross_source": True})["results"]}
        assert base["id"] in cross_after
        assert unknown["id"] not in cross_after and opposite["id"] not in cross_after
        post("/memories/" + unknown["id"] + "/evolution", {}, 409)
        post("/memories/" + opposite["id"] + "/evolution", {}, 404)
        source_id = first["memory"]["sources"][0]["entry_id"]
        call(port, "PUT", "/entries/" + source_id, {
            "kind": "note", "title": "新版", "body": "不同的内容", "expected_version": 1, "privacy_level": "local_only",
        })
        assert post(path, {})["results"][0]["privacy_level"] == "local_only"
        assert call(port, "GET", "/entries/" + first["id"])["memory"]["sources"][0]["status"] == "changed"
    with backend(command, directory) as port:
        assert len(post(path, {})["results"]) == 2
        assert call(port, "GET", "/entries/" + base["id"]) == base
    print("PASS source updates, hidden entries, restart and read-only comparison")


if __name__ == "__main__":
    command = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(Path(__file__).with_name("main.py"))]
    with TemporaryDirectory(prefix="zhiji-evolution-") as tmp:
        verify(command, Path(tmp))
