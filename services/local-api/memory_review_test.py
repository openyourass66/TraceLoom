"""Review a selection offline through the same endpoints used by the desktop."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command: list[str], root: Path) -> None:
    def post(action, data=None, expect=200):
        return call(port, "POST", "/memory-candidates/" + action, data or {}, expect=expect)

    def note(title, level="normal"):
        return call(port, "POST", "/entries", {
            "kind": "note", "title": title, "body": "青松计划每周三例会", "privacy_level": level,
        }, expect=201)

    def selection(entry):
        return {"entry_id": entry["id"], "version": 1, "start": 0, "end": 4}

    def enqueue(source):
        return post("queue", {**source, "title": "审核标题", "body": "独立候选内容"})["id"]

    with backend(command, root) as port:
        src = selection(note("例会"))
        rid = enqueue(src)
        assert enqueue(src) == rid
        assert not call(port, "POST", "/search", {"q": "独立候选内容"})["results"]
    with backend(command, root) as port:
        pending, = post("reviews")
        assert pending["source"]["excerpt"] == "青松计划" and pending["id"] == rid
        data = {"kind": "memory", "title": "例会", "body": "周三例会", "nature": "fact",
                "memory_type": "event", "event_date": "2026-01-03", "review_id": rid, "sources": [src]}
        post_source = selection(note("新来源", "private"))
        call(port, "POST", "/memories", {**data, "sources": [post_source]}, expect=409)
        assert post("reviews") == [pending]
        first = call(port, "POST", "/memories", data, expect=201)
        assert not post("reviews")
        call(port, "POST", "/memories", data, expect=409)
        path = "/memories/" + first["id"]
        rev = call(port, "POST", path + "/revision", {"version": 1})
        assert rev["snapshot"]["review"]["id"] == rid
        other = post("queue", {**post_source, "title": "另一标题", "body": "周三例会"})["id"]
        match, = post("compare", {"id": other})
        assert match["id"] == first["id"] and match["same_body"] and match["event_date"] == "2026-01-03"
        assert post("reviews")[0]["private"]
        merged = {**data, "review_id": other, "body": "新证据", "sources": [src, post_source]}
        locked = call(port, "POST", path + "/lock", {"expected_version": 1, "locked": True})
        call(port, "PUT", path, {**merged, "expected_version": locked["version"]}, expect=409)
        active = call(port, "POST", path + "/lock", {"expected_version": locked["version"], "locked": False})
        merged["expected_version"] = active["version"]
        call(port, "PUT", path, {**merged, "sources": [post_source]}, expect=409)
        call(port, "PUT", path, {**merged, "expected_version": 1}, expect=409)
        assert post("reviews")[0]["id"] == other
        result = call(port, "PUT", path, merged)
        assert len(result["memory"]["sources"]) == 2 and result["privacy_level"] == "private"
        assert not post("reviews") and len(call(port, "GET", path + "/history")) == 2
        history = call(port, "GET", path + "/history")
        assert all(item["reviewed"] for item in history)
        rid = post("queue", {**src, "title": "例会", "body": "另一记录"})["id"]
        match, = post("compare", {"id": rid})
        assert not match["same_body"] and match["privacy_level"] == "private"
        call(port, "POST", path + "/forget", {"expected_version": result["version"]})
        post("compare", {"id": rid}, expect=409)
        blocked, = post("reviews")
        assert blocked["blocked"] == "CANDIDATE_FORGOTTEN" and "body" not in blocked
        call(port, "POST", "/memories", {**data, "review_id": rid}, expect=409)
        assert post("dismiss", {"id": rid})["dismissed"]
        stale = note("改版")
        rid = enqueue(selection(stale))
        call(port, "PUT", "/entries/" + stale["id"], {
            "kind": "note", "title": "已改版", "body": "更新", "expected_version": 1,
        })
        assert post("reviews")[0]["blocked"] == "CANDIDATE_SOURCE_CHANGED"
        post("dismiss", {"id": rid})
        assert not post("reviews")
        source = selection(note("五类样本"))
        for topic in ("person", "event", "idea", "state", "knowledge"):
            saved = call(port, "POST", "/memories", {
                **data, "review_id": None, "sources": [source], "title": "五类样本", "memory_type": topic,
            }, expect=201)
            for route in ("/search", "/timeline"):
                rows = call(port, "POST", route, {"kind": "memory", "memory_type": topic})["results"]
                assert [item["id"] for item in rows] == [saved["id"]]
        rid = enqueue(selection(note("备份待审", "private")))
        backup = {"path": str(root.parent / "reviews.zip"), "include_private": True}
        call(port, "POST", "/backups/create", backup)
        restored = call(port, "POST", "/backups/restore", {"path": backup["path"], "parent": str(root.parent)})
    with backend(command, Path(restored["path"])) as port:
        pending, = post("reviews")
        assert pending["id"] == rid and pending["private"]
        assert {row["memory_type"] for row in call(port, "GET", "/entries") if row["kind"] == "memory"} == {
            "person", "event", "idea", "state", "knowledge",
        }
        print("PASS all five types, search, timeline and review backup restore")
        print("PASS queue persistence, idempotency, review, merge, locking, privacy, forgetting and stale sources")


if __name__ == "__main__":
    command = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(Path(__file__).with_name("main.py"))]
    with TemporaryDirectory(prefix="zhiji-review-") as tmp:
        verify(command, Path(tmp) / "library")
