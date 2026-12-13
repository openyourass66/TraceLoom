"""Verify private, versioned and user-approved suggestions using the desktop API."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command, root):
    def action(name, data, expect=200):
        return call(port, "POST", "/relationships/" + name, data, expect=expect)

    def offers():
        return {item["label"]: item for item in action("suggest", {"id": note["id"]})["items"]}

    def decide(item, accept=True, expect=200, kind=None):
        return action("decide", {
            "id": note["id"], "key": item["key"], "accept": accept, "type": kind or item["type"],
            "description": "核对原文后确认",
        }, expect)

    with backend(command, root) as port:
        person = action("entity-create", {"name": "林晓", "kind": "person", "privacy_level": "local_only"})
        original = call(port, "POST", "/entries", {"kind": "note", "title": "项目章程", "body": "项目说明"}, expect=201)
        memory = call(port, "POST", "/memories", {
            "kind": "memory", "title": "周会惯例", "body": "固定开会", "memory_type": "event", "nature": "fact",
            "sources": [{"entry_id": original["id"], "version": 1}],
        }, expect=201)
        text = "😀林晓提到项目章程和周会惯例。\n地点：荷花厅\n项目：青松\n时间：周三\n事件：发布会"
        data = {"kind": "journal", "title": "今日", "body": text, "event_date": "2026-12-12", "privacy_level": "private"}
        note = call(port, "POST", "/entries", data, expect=201)
        ref = {"endpoint": {"kind": "entry", "id": note["id"]}}
        call(port, "POST", "/relationships/suggest", {"id": note["id"]}, authorized=False, expect=401)
        found = offers()
        assert set(found) == {"林晓", "项目章程", "周会惯例", "荷花厅", "青松", "周三", "发布会"}
        assert action("list", ref) == [] and len(action("entity-list", {})) == 1
        assert found["林晓"]["privacy_level"] == "local_only" and found["林晓"]["source"]["start"] == 1
        assert found["青松"]["privacy_level"] == "private" and found["青松"]["target_id"] is None
        call(port, "POST", "/memories/" + memory["id"] + "/lock", {"expected_version": 1, "locked": True})
        decide(found["周会惯例"], expect=409)
        assert "周会惯例" not in offers()
        decide(found["林晓"], kind="belongs_to", expect=422)
        assert not action("list", ref)
        relation = decide(found["林晓"])["relation"]
        assert relation["source"]["excerpt"] == "林晓" and relation["privacy_level"] == "local_only"
        assert relation["to"]["id"] == person["id"] and relation["description"] == "核对原文后确认"
        action("remove", {"id": relation["id"], "expected_version": 1})
        assert "林晓" not in offers()
        decide(found["荷花厅"], kind="belongs_to")
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda _: decide(found["青松"], expect=(200, 409)), range(2)))
        assert sum(bool(item.get("accepted")) for item in results) == 1
        entities = action("entity-list", {})
        assert len(entities) == 3 and all(item["private"] for item in entities)
        assert len(action("list", ref)) == 2
        decide(found["周三"], False)
        assert "周三" not in offers()
        stale = found["项目章程"]
        call(port, "PUT", "/entries/" + original["id"], {
            "expected_version": 1, "kind": "note", "title": "项目章程", "privacy_level": "local_only",
        })
        decide(stale, expect=409)
        assert decide(offers()["项目章程"])["relation"]["privacy_level"] == "local_only"
        print("PASS Unicode evidence, privacy, lock, manual removal, concurrency, target revalidation")
    with backend(command, root) as port:
        assert set(offers()) == {"发布会"}
        archive = root.parent / "relations.zip"
        call(port, "POST", "/backups/create", {"path": str(archive)}, expect=409)
        call(port, "POST", "/backups/create", {"path": str(archive), "include_private": True})
        restored = call(port, "POST", "/backups/restore", {"path": str(archive), "parent": str(root.parent)})
        assert len(action("list", ref)) == 3
        call(port, "PUT", "/entries/" + note["id"], {**data, "expected_version": 1, "body": text + "。"})
        decide(found["发布会"], expect=409)
        assert "周三" in offers()
        assert all(row["source"]["status"] == "changed" for row in action("list", ref))
        print("PASS persistent dismissal, source revalidation and historical evidence")
    with backend(command, Path(restored["path"])) as port:
        assert set(offers()) == {"发布会"} and len(action("list", ref)) == 3
        assert all(row["source"]["status"] == "current" for row in action("list", ref))
        current = call(port, "GET", "/entries/" + memory["id"])
        assert current["privacy_level"] == "local_only"
        unlocked = call(port, "POST", "/memories/" + memory["id"] + "/lock", {
            "expected_version": current["version"], "locked": False,
        })
        before = offers()["周会惯例"]
        call(port, "POST", "/memories/" + memory["id"] + "/forget", {"expected_version": unlocked["version"]})
        decide(before, expect=409)
        assert "周会惯例" not in offers()
        call(port, "POST", "/entries/" + note["id"] + "/trash", {"expected_version": 1})
        action("suggest", {"id": note["id"]}, 409)
        decide(found["发布会"], expect=409)
        print("PASS offline backup restore, private confirmation, forgotten and trashed entry guards")


def verify_natural_mentions(command, root):
    with backend(command, root) as port:
        body = "😀我拜访了「周青」，与「周青」见面，推进项目《北山》，参加了“秋季分享会”。读了《普通书名》。"
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "项目日记", "body": body, "privacy_level": "private",
        }, expect=201)
        offers = call(port, "POST", "/relationships/suggest", {"id": note["id"]})["items"]
        assert len(offers) == 3
        assert {item["label"]: item["item_kind"] for item in offers} == {
            "周青": "person", "北山": "project", "秋季分享会": "topic",
        }
        for item in offers:
            source = item["source"]
            assert body[source["start"]:source["end"]] == item["label"]
            assert item["privacy_level"] == "private"
            result = call(port, "POST", "/relationships/decide", {
                "id": note["id"], "key": item["key"], "type": item["type"], "accept": True,
            })
            assert result["relation"]["source"]["excerpt"] == item["label"]
        assert not call(port, "POST", "/relationships/suggest", {"id": note["id"]})["items"]
        print("PASS natural person, project and event mentions with review, privacy and exact Unicode evidence")


def verify_marked_and_repeated(command, root):
    with backend(command, root) as port:
        def action(name, data, expect=200):
            return call(port, "POST", "/relationships/" + name, data, expect=expect)

        def decide(item, note_id, accept=True):
            return action("decide", {
                "id": note_id, "key": item["key"], "accept": accept, "type": item["type"],
            })

        def offered(note_id):
            return {item["label"]: item for item in action("suggest", {"id": note_id})["items"]}

        person = action("entity-create", {"name": "林晓", "kind": "person", "privacy_level": "local_only"})
        body = (
            "😀今天见到了“王芳”，正在推进《远山计划》，还参加了“年度发布会”。\n"
            "- **项目**：星河\n"
            "## 事件：春季发布会\n"
            "**主题：** 春游\n"
            "| 人物 | 赵强 |\n"
            "| --- | --- |\n"
            "再次见到“王芳”，并联系“林晓”。\n"
            "人物：林\n"
            "见到了“陈”。"
        )
        note = call(port, "POST", "/entries", {
            "kind": "journal", "title": "自然表达", "body": body,
            "event_date": "2026-12-12", "privacy_level": "private",
        }, expect=201)
        found = offered(note["id"])
        assert set(found) == {
            "王芳", "远山计划", "年度发布会", "星河", "春季发布会", "春游", "赵强", "林", "林晓",
        }
        assert "陈" not in found
        assert [item["label"] for item in action("suggest", {"id": note["id"]})["items"]
                if item["label"] == "王芳"] == ["王芳"]
        starts = {
            "王芳": body.index("王芳"),
            "远山计划": body.index("远山计划"),
            "年度发布会": body.index("年度发布会"),
            "星河": body.index("星河"),
            "春季发布会": body.index("春季发布会"),
            "春游": body.index("春游"),
            "赵强": body.index("赵强"),
            "林": body.index("人物：林") + len("人物："),
            "林晓": body.index("林晓"),
        }
        for label, start in starts.items():
            source = found[label]["source"]
            assert source["start"] == start and source["end"] == start + len(label), label
            assert body[source["start"]:source["end"]] == label
            expected_privacy = "local_only" if label == "林晓" else "private"
            assert found[label]["privacy_level"] == expected_privacy, (label, found[label])
        assert found["王芳"]["reason"] == "人物提及" and found["远山计划"]["reason"] == "项目提及"
        assert found["年度发布会"]["reason"] == "事件提及" and found["春季发布会"]["reason"] == "事件标注"
        assert found["星河"]["reason"] == "项目标注" and found["春游"]["reason"] == "主题标注"
        assert found["赵强"]["reason"] == "人物标注"
        assert found["林"]["reason"] == "人物标注" and found["林晓"]["target_id"] == person["id"]
        assert found["春季发布会"]["item_kind"] == "topic" and found["春游"]["item_kind"] == "topic"
        assert found["赵强"]["item_kind"] == "person"
        decide(found["林"], note["id"], False)
        decide(found["赵强"], note["id"], False)
        assert "林" not in offered(note["id"]) and "赵强" not in offered(note["id"])
        targets = {}
        for label in ("王芳", "远山计划", "年度发布会"):
            relation = decide(found[label], note["id"])["relation"]
            assert relation["source"]["excerpt"] == label and relation["privacy_level"] == "private"
            targets[label] = relation["to"]["id"]
        entities = {item["id"]: item for item in action("entity-list", {})}
        assert entities[targets["王芳"]]["kind"] == "person"
        assert entities[targets["远山计划"]]["kind"] == "project"
        assert entities[targets["年度发布会"]]["kind"] == "topic"
        assert all(entities[target]["private"] for target in targets.values())
        remaining = offered(note["id"])
        assert not {"王芳", "远山计划", "年度发布会"} & set(remaining)
        other = call(port, "POST", "/entries", {
            "kind": "note", "title": "项目复盘", "body": "复盘时再次讨论远山计划。",
        }, expect=201)
        reused = offered(other["id"])["远山计划"]
        assert reused["target_id"] == targets["远山计划"] and reused["item_kind"] == "project"
        relation = decide(reused, other["id"])["relation"]
        assert relation["to"]["id"] == targets["远山计划"]
        assert relation["source"]["excerpt"] == "远山计划" and relation["privacy_level"] == "private"
        archived = action("entity-create", {"name": "旧友", "kind": "person"})
        action("entity-archive", {"id": archived["id"], "expected_version": archived["version"]})
        stale = call(port, "POST", "/entries", {
            "kind": "note", "title": "旧友记录", "body": "今天见到了“旧友”。",
        }, expect=201)
        assert "旧友" not in offered(stale["id"])
        print("PASS Markdown forms, natural expressions, exact offsets, duplicates, known/short names and reuse")


if __name__ == "__main__":
    command = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else [sys.executable, str(Path(__file__).with_name("main.py"))]
    with TemporaryDirectory(prefix="zhiji-suggest-") as tmp:
        verify(command, Path(tmp) / "library")
        verify_natural_mentions(command, Path(tmp) / "natural")
        verify_marked_and_repeated(command, Path(tmp) / "marked")
