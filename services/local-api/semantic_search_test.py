"""Exercise local Chinese semantic search through a source or packaged sidecar.

The test uses real BGE embeddings from ``build/bge`` (or ``bge`` next to a
packaged executable).  It covers a synonym-versus-lexical-overlap contrast,
combined metadata filters, incremental indexing, stable pagination, entry
updates, trash and forgotten-memory isolation.
"""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

from semantic_search import SemanticIndex, SemanticUnavailable
from workspace_test import backend, call


def backend_python():
    """Use the project's sidecar build environment when the caller lacks the model runtime."""
    try:
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except ImportError:
        candidate = (
            Path(__file__).resolve().parents[2]
            / "apps/desktop/.sidecar-build/venv/Scripts/python.exe"
        )
        if candidate.is_file():
            return str(candidate)
        raise
    return sys.executable


def create_entry(port, *, kind="note", title, body, **fields):
    return call(port, "POST", "/entries", {
        "kind": kind, "title": title, "body": body, **fields,
    }, expect=201)


def semantic(port, q, *, expect_ready=True, **filters):
    payload = {"q": q, "semantic": True, **filters}
    page = call(port, "POST", "/search", payload)
    for _ in range(20):
        if "indexing" not in page:
            return page
        assert not page["results"] and page["next_offset"] is None, page
        if not expect_ready:
            return page
        page = call(port, "POST", "/search", payload)
    raise AssertionError(page)


def ids(page):
    return [result["id"] for result in page["results"]]


def verify(command, root):
    data = root / "语义 检索库"

    with backend(command, data) as port:
        call(port, "POST", "/search", {
            "q": "空气", "semantic": True, "related": True,
        }, expect=422)

        synonym = create_entry(
            port,
            title="室内空气",
            body="经常开窗通风并摆放绿植可以改善房间气味。",
            tags=["空气"], category="生活",
        )
        lexical = create_entry(
            port,
            title="空气清新剂",
            body="空气清新剂的主要化学成分和安全隐患。",
            tags=["空气", "化学"],
        )
        unrelated = create_entry(
            port, title="公园跑步", body="今天下午去公园跑步。", tags=["运动"],
        )
        page = semantic(port, "怎样让室内空气更清新")
        assert ids(page)[0] == synonym["id"], page
        first = page["results"][0]
        assert first["recall_reason"] == "semantic" and "body" not in first
        assert isinstance(first["similarity"], (int, float))
        assert first["snippet"].startswith("经常开窗通风")
        assert lexical["id"] in ids(page) and unrelated["id"] in ids(page)
        assert synonym["id"] in ids(call(port, "POST", "/search", {"q": "开窗"}))
        print("PASS real Chinese synonym outranks lexical overlap and literal search still works", flush=True)

        journal = create_entry(
            port, kind="journal", title="通风日记",
            body="开窗通风后房间的空气明显清新。",
            event_date="2026-12-10", tags=["空气"], category="生活",
        )
        tagged = semantic(port, "室内空气清新", tag="空气")
        assert set(ids(tagged)) == {synonym["id"], lexical["id"], journal["id"]}
        only_journal = semantic(
            port, "室内空气清新", tag="空气", kind="journal",
            date_from="2026-12-10", date_to="2026-12-10",
        )
        assert ids(only_journal) == [journal["id"]], only_journal
        assert ids(semantic(
            port, "室内空气清新", tag="空气", date_from="2026-12-11",
        )) == []
        print("PASS exact tag, kind and event-date filters combine with semantic ranking", flush=True)

        coffee = create_entry(
            port, title="手冲咖啡的方法",
            body="将研磨好的咖啡粉放入滤杯，分次注入热水。",
            tags=["更新对照"],
        )
        tax = create_entry(
            port, title="个人所得税年度汇算",
            body="在手机应用里填写专项附加扣除后提交年度汇算。",
            tags=["更新对照"],
        )
        assert ids(semantic(
            port, "怎样做手冲咖啡", tag="更新对照",
        ))[0] == coffee["id"]
        current = call(port, "PUT", f"/entries/{coffee['id']}", {
            "kind": "note", "title": "夜间灯光对睡眠的影响",
            "body": "城市夜间灯光过亮会影响睡眠质量和观星体验。",
            "category": None, "event_date": None, "tags": ["更新对照"],
            "private": False, "expected_version": coffee["version"],
        })
        page = semantic(port, "怎样做手冲咖啡", tag="更新对照")
        assert ids(page)[0] == tax["id"], page
        assert ids(semantic(
            port, "城市夜间灯光影响睡眠", tag="更新对照",
        ))[0] == current["id"]
        print("PASS content update invalidates the cached vector and reindexes", flush=True)

        paged = [
            create_entry(
                port, title=f"分页条目 {number:02d}",
                body=f"这是第 {number} 条关于日常记录和整理思路的笔记。",
                tags=["分页语料"],
            )
            for number in range(70)
        ]
        pending = semantic(port, "整理日常记录", tag="分页语料", limit=20, expect_ready=False)
        assert pending["indexing"] == {"done": 64, "total": 70}, pending
        first_page = semantic(port, "整理日常记录", tag="分页语料", limit=20)
        second_page = semantic(
            port, "整理日常记录", tag="分页语料", limit=20,
            offset=first_page["next_offset"],
        )
        third_page = semantic(
            port, "整理日常记录", tag="分页语料", limit=20,
            offset=second_page["next_offset"],
        )
        fourth_page = semantic(
            port, "整理日常记录", tag="分页语料", limit=20, offset=60,
        )
        pages = (first_page, second_page, third_page, fourth_page)
        assert [len(page["results"]) for page in pages] == [20, 20, 10, 0], pages
        assert [page["next_offset"] for page in pages] == [20, 40, None, None]
        seen = [entry_id for page in pages[:3] for entry_id in ids(page)]
        assert len(seen) == len(set(seen)) == 50
        assert set(seen).issubset({entry["id"] for entry in paged})
        scores = [result["similarity"] for page in pages[:3] for result in page["results"]]
        assert scores == sorted(scores, reverse=True), scores
        print("PASS 64-entry indexing batches, top-50 window and stable pages", flush=True)

        removable = create_entry(
            port, title="萤火虫观测", body="夏夜在河边观察萤火虫。",
            tags=["删除隔离"],
        )
        assert ids(semantic(port, "夜晚观察萤火虫", tag="删除隔离")) == [removable["id"]]
        call(port, "POST", f"/entries/{removable['id']}/trash", {
            "expected_version": removable["version"],
        })
        assert ids(semantic(port, "夜晚观察萤火虫", tag="删除隔离")) == []
        print("PASS trashed entries are removed from the active semantic cache", flush=True)

        source = create_entry(
            port, title="夜间光源", privacy_level="local_only", body="城市路灯和广告牌在夜间持续发光。",
            tags=["来源"],
        )
        memory = call(port, "POST", "/memories", {
            "kind": "memory", "title": "夜间光污染",
            "body": "我认为城市夜间灯光过亮会影响睡眠和观星。",
            "memory_type": "idea", "nature": "opinion",
            "event_date": "2026-11-30", "tags": ["遗忘隔离"],
            "sources": [{
                "entry_id": source["id"], "version": source["version"],
                "start": None, "end": None,
            }],
        }, expect=201)
        private_page = semantic(port, "夜间灯光影响睡眠", kind="memory")
        assert ids(private_page) == [memory["id"]]
        assert private_page["results"][0]["private"]
        call(port, "POST", f"/memories/{memory['id']}/forget", {
            "expected_version": memory["version"],
        })
        assert ids(semantic(port, "夜间灯光影响睡眠", kind="memory")) == []
        print("PASS forgotten memories stay out of semantic results", flush=True)

    missing = SemanticIndex(root / "不存在的模型目录")
    try:
        missing.rank("测试", {"entry": 1}, {"entry": 1}, lambda _: [
            ("entry", 1, "标题", "正文"),
        ])
    except SemanticUnavailable as error:
        assert "不存在的模型目录" not in str(error)
    else:
        raise AssertionError("missing model did not fail safely")
    print("PASS missing local model fails with a path-free label", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "target", nargs="?", type=Path,
        default=Path(__file__).with_name("main.py"),
    )
    args = parser.parse_args()
    target = args.target.resolve(strict=True)
    command = (
        [backend_python(), str(target)] if target.suffix == ".py" else [str(target)]
    )
    with TemporaryDirectory(prefix="zhiji-semantic-") as scratch:
        verify(command, Path(scratch))
