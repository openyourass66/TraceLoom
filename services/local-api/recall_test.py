"""Exercise related recall through the live local API."""

from argparse import ArgumentParser
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command, root):
    data = root / "关联 检索库"

    with backend(command, data) as port:
        def note(title, body="", **extra):
            return call(port, "POST", "/entries", {
                "kind": "note", "title": title, "body": body, **extra,
            }, expect=201)

        def entity(name):
            return call(port, "POST", "/relationships/entity-create", {
                "kind": "person", "name": name, "description": "", "private": False,
            })

        def relate(left, right, relation_type="related", left_kind="entry", right_kind="entry"):
            return call(port, "POST", "/relationships/create", {
                "from": {"kind": left_kind, "id": left["id"]},
                "to": {"kind": right_kind, "id": right["id"]},
                "type": relation_type,
                "description": "",
            })

        def search(q="", **filters):
            return call(port, "POST", "/search", {"q": q, **filters})

        def recall(q, **filters):
            page = search(q, related=True, **filters)
            return [(row["id"], row["recall_reason"]) for row in page["results"]], page

        def ids(page):
            return [row["id"] for row in page["results"]]

        def reasons(page):
            return {row["id"]: row["recall_reason"] for row in page["results"]}

        # Entry-to-entry relations are effective in both directions.
        seed = note("关系种子", "关系种子直接命中")
        neighbour = note("邻居条目", "没有共同词", tags=["邻居"])
        relate(seed, neighbour)
        direct = search("关系种子")
        assert [(row["id"], row["recall_reason"]) for row in direct["results"]] == [(seed["id"], "direct")]
        associated, _ = recall("关系种子")
        assert associated == [(seed["id"], "direct"), (neighbour["id"], "relation")], associated
        reverse, _ = recall("邻居条目")
        assert reverse[0] == (neighbour["id"], "direct")
        assert (seed["id"], "relation") in reverse
        short_query, _ = recall("种子")
        assert short_query[0] == (seed["id"], "direct")
        assert (neighbour["id"], "relation") in short_query
        filtered, _ = recall("关系种子", tag="邻居")
        assert filtered == [(neighbour["id"], "relation")], filtered
        call(port, "POST", f"/entries/{neighbour['id']}/trash", {"expected_version": neighbour["version"]})
        assert [row for row in recall("关系种子")[0] if row[0] == neighbour["id"]] == []
        restored = call(port, "POST", f"/entries/{neighbour['id']}/restore", {"expected_version": neighbour["version"] + 1})
        assert restored["deleted_at"] is None
        print("PASS bidirectional entry relations, filters, dedupe and trash exclusion", flush=True)

        # Entity-name hits are normalized and archived entities are excluded.
        person = entity("ＡＢＣ人物")
        linked = note("实体连线", "正文不含查询词")
        relate(linked, person, "involves", right_kind="entity")
        assert ids(search("abc人物")) == []
        by_entity, _ = recall("abc人物")
        assert by_entity == [(linked["id"], "entity")], by_entity
        call(port, "POST", "/relationships/entity-archive", {
            "id": person["id"], "expected_version": person["version"],
        })
        assert recall("abc人物")[0] == []
        print("PASS normalized entity-name recall and archived-entity exclusion", flush=True)

        # Current memory sources are followed in both directions, not history.
        source_a = note("旧来源", "只被替换掉的来源")
        source_b = note("新来源", "当前来源正文")
        memory = call(port, "POST", "/memories", {
            "kind": "memory", "title": "记忆卡片", "body": "由来源得出的结论",
            "nature": "fact",
            "sources": [{"entry_id": source_a["id"], "version": 1, "start": None, "end": None}],
        }, expect=201)
        memory = call(port, "PUT", f"/memories/{memory['id']}", {
            "kind": "memory", "title": "记忆卡片", "body": "由来源得出的结论",
            "nature": "fact", "event_date": None, "category": None, "tags": [],
            "sources": [{"entry_id": source_b["id"], "version": 1, "start": None, "end": None}],
            "expected_version": memory["version"],
        })
        from_memory, _ = recall("记忆卡片")
        assert from_memory[0] == (memory["id"], "direct"), from_memory
        assert (source_b["id"], "source") in from_memory
        assert source_a["id"] not in [row[0] for row in from_memory]
        old_source, _ = recall("旧来源")
        assert [row for row in old_source if row[0] == memory["id"]] == []
        from_source, _ = recall("新来源")
        assert from_source[0] == (source_b["id"], "direct"), from_source
        assert (memory["id"], "source") in from_source

        call(port, "POST", f"/memories/{memory['id']}/forget", {"expected_version": memory["version"]})
        assert recall("记忆卡片")[0] == []
        print("PASS current memory sources in both directions and forgotten-memory exclusion", flush=True)

        # Pagination keeps direct hits first and never repeats an entry.
        paged_seed = note("分页种子", "分页直接命中")
        neighbours = [note(f"分页邻居 {number}", "无关正文") for number in range(5)]
        for neighbour in neighbours:
            relate(paged_seed, neighbour)
        complete = search("分页种子", related=True)
        complete_ids = ids(complete)
        assert complete_ids[0] == paged_seed["id"]
        assert len(complete_ids) == len(set(complete_ids)) == 1 + len(neighbours)
        first = search("分页种子", related=True, limit=2)
        second = search("分页种子", related=True, limit=2, offset=first["next_offset"])
        third = search("分页种子", related=True, limit=2, offset=second["next_offset"])
        paged_ids = ids(first) + ids(second) + ids(third)
        assert paged_ids == complete_ids, (paged_ids, complete_ids)
        assert first["next_offset"] == 2 and second["next_offset"] == 4 and third["next_offset"] is None
        assert reasons(first)[paged_seed["id"]] == "direct"
        print("PASS direct-first pagination without duplicates", flush=True)

        empty = search("", related=True)
        assert empty["results"] and all(row["recall_reason"] == "direct" for row in empty["results"])
        print("PASS empty query remains a compatibility listing", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", type=Path, default=Path(__file__).with_name("main.py"))
    args = parser.parse_args()
    target = args.target.resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-recall-") as scratch:
        verify(command, Path(scratch))
