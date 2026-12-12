"""Exercise local comparison, privacy and visibility through a real isolated workspace."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command, directory):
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
        record("我不喜欢阅读", day, title="无关内容", tags=["其他"])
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

        quantity = record("每天跑３公里", day, "运动")
        for text in ("每天跑4公里", "每天跑3.0公里", "每天走4公里", "每天跑4米"):
            record(text, day, "运动")
        amounts = post("/memories/" + quantity["id"] + "/evolution", {})["results"]
        assert [item["excerpt"] for item in amounts if item["signal"] == "quantity"] == ["每天跑4公里"]
        # A different unit or equal decimal amount must not create a conflict.
        assert not any(row["signal"] == "opposite" for row in amounts)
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
        print("PASS default page boundary, NFKC tags and long content cutoff")
        print("PASS chronological paging, shared tags, explicit dates, privacy, polarity and numeric changes")
        post("/entries/" + unknown["id"] + "/trash", {"expected_version": 1})
        post("/memories/" + opposite["id"] + "/forget", {"expected_version": 1})
        assert [item["id"] for item in post(path, {})["results"]] == [first["id"], base["id"]]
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
