"""Exercise the search API, including a genuine v1 database and the packaged sidecar."""

from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import json
import math
import sqlite3
import sys
import uuid

from entries import DATA_VERSION, SCHEMA_V1
from workspace_test import backend, call


STAMP = "2026-12-11T00:00:00.000000Z"
LEGACY_ID = str(uuid.UUID(int=1))
TRASH_ID = str(uuid.UUID(int=2))
INSERT_V1 = (
    "INSERT INTO entries "
    "(id, kind, title, body, event_date, tags, is_private, "
    "created_at, updated_at, deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def seed_v1(data, rows):
    data.mkdir()
    database = data / "zhiji.sqlite3"
    with closing(sqlite3.connect(database)) as connection, connection:
        for statement in SCHEMA_V1:
            connection.execute(statement)
        connection.executemany(INSERT_V1, rows)
        connection.execute("PRAGMA user_version = 1")
    return database


def item(entry_id, title, body, *, kind="note", event=None, tags=(), private=False, deleted=False):
    return entry_id, kind, title, body, event, json.dumps(tags), private, STAMP, STAMP, STAMP if deleted else None


def search(port, q="", **filters):
    return call(port, "POST", "/search", {"q": q, **filters})


def ids(page):
    return [result["id"] for result in page["results"]]


def verify(command, root):
    data = root / "检索 升级库"
    legacy_body = "# 日记\r\n带着周岚的旧版记录。"
    database = seed_v1(data, [
        item(LEGACY_ID, "周岚的中文资料", legacy_body, kind="journal", event="2026-12-11", tags=["ＡＢＣ"], private=True),
        item(TRASH_ID, "中文资料留档", "旧版已删除。", deleted=True),
    ])

    with backend(command, data) as port:
        call(port, "POST", "/search", {}, expect=401, authorized=False)
        call(port, "POST", "/search/rebuild", expect=401, authorized=False)
        assert ids(search(port, "中文资料")) == [LEGACY_ID]
        assert call(port, "GET", f"/entries/{LEGACY_ID}")["body"] == legacy_body
        (backup,) = (data / "backups").glob("pre-v2-*.sqlite3")
        with closing(sqlite3.connect(backup)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (1,)
            assert connection.execute("SELECT body FROM entries WHERE id=?", (LEGACY_ID,)).fetchone() == (legacy_body,)
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (DATA_VERSION,)
        print("PASS v1 migration, backup, private local search and excluded legacy trash", flush=True)

        body = "旧册" * 100 + "末尾 Straße 与 ＡＢＣ，其中有 “甲” 和 \"乙%_、(OR)。周岚读中文资料。"
        note = call(port, "POST", "/entries", {
            "kind": "note", "title": "索引测试", "body": body, "tags": ["Ｒｅａｄ", "阅读"],
        }, expect=201)
        note_path = f"/entries/{note['id']}"
        old_title = call(port, "POST", "/entries", {
            "kind": "note", "title": "包含 % 的记录", "body": "不匹配下划线和引号。",
        }, expect=201)
        for q in ("岚", "周岚", "中文资料"):
            page = search(port, q)
            assert ids(page) == [LEGACY_ID, note["id"]], (q, page)
            assert "body" not in page["results"][0]
        for q in ("ＡbＣ", "abc", "STRASSE", "\"乙%", "%_", "_", '"', "(or)"):
            assert ids(search(port, q)) == [note["id"]], q
        assert set(ids(search(port, "%"))) == {note["id"], old_title["id"]}
        assert ids(search(port, "ab_")) == []
        assert ids(search(port, "ＡＢＣ", kind="journal")) == []
        assert ids(search(port, "并不存在的字词")) == []
        hit = search(port, "ＡＢＣ")["results"][0]
        assert "ＡＢＣ" in hit["snippet"] and hit["snippet"].startswith("…"), hit
        assert ids(search(port, "中文资料", kind="journal", date_from="2026-12-11", date_to="2026-12-11", tag="abc")) == [LEGACY_ID]
        assert ids(search(port, "中文资料", date_from="2026-12-12")) == []
        assert ids(search(port, tag="read")) == [note["id"]]
        assert ids(search(port, tag="rea")) == []
        call(port, "POST", "/search", {"date_from": "2026-12-12", "date_to": "2026-12-11"}, expect=422)
        call(port, "POST", "/search", {"q": "字" * 257}, expect=422)
        call(port, "POST", "/search", {"offset": 1 << 64}, expect=422)
        print("PASS single and double characters, literal FTS, Unicode, original excerpt, exact filters and bounds", flush=True)

        unicode_note = call(port, "POST", "/entries", {
            "kind": "note", "title": "组合", "body": "ﬃ" * 180 + "展开后的 E\u0301 和目标\0终端罕见词",
        }, expect=201)
        for q in ("终端罕见词", "标\0终", "é 和", "罕见"):
            unicode_hit = search(port, q)["results"]
            assert [hit["id"] for hit in unicode_hit] == [unicode_note["id"]], q
            assert "终端罕见词" in unicode_hit[0]["snippet"], q

        full = search(port, limit=50)
        first = search(port, limit=2)
        second = search(port, limit=2, offset=first["next_offset"])
        assert ids(first) + ids(second) == ids(full)
        assert second["next_offset"] is None

        update = {**{key: note[key] for key in ("kind", "title", "category", "event_date", "tags", "private")},
                  "body": "探索新关键词", "expected_version": note["version"]}
        current = call(port, "PUT", note_path, update)
        assert ids(search(port, "中文资料")) == [LEGACY_ID]
        assert ids(search(port, "新关键词")) == [note["id"]]
        rejected = {**update, "body": "拒绝更新"}
        call(port, "PUT", note_path, rejected, expect=409)
        assert ids(search(port, "拒绝更新")) == []
        deleted = call(port, "POST", note_path + "/trash", {"expected_version": current["version"]})
        assert ids(search(port, "新关键词")) == []
        call(port, "POST", note_path + "/restore", {"expected_version": deleted["version"]})
        assert ids(search(port, "新关键词")) == [note["id"]]

        source = root / "检索 导入.md"
        source.write_text("导入成功后才能命中。", encoding="utf-8")
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER test_search_failure BEFORE INSERT ON entry_search "
                "WHEN new.title_norm = '检索 导入' BEGIN SELECT RAISE(ABORT, 'test'); END"
            )
        result = call(port, "POST", "/imports", {"paths": [str(source)]})[0]
        assert result["detail"] == "transaction_failed"
        assert not ids(search(port, "导入成功"))
        assert not any(entry["title"] == source.stem for entry in call(port, "GET", "/entries"))
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP TRIGGER test_search_failure")
        imported = call(port, "POST", "/imports", {"paths": [str(source)]})[0]
        assert ids(search(port, "导入成功")) == [imported["id"]]
        print("PASS stable pages, update, conflict, trash, restore and transactional import retry", flush=True)

        snapshot = search(port, "中文资料")
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP TABLE entry_search_fts")
        assert call(port, "POST", "/search", {"q": "中文资料"}, expect=500)["detail"] == "SEARCH_FAILED"
        assert call(port, "POST", "/search/rebuild") == {"indexed": 5}
        assert search(port, "中文资料") == snapshot
        assert ids(search(port, "导入成功")) == [imported["id"]]
    with backend(command, data) as port:
        assert ids(search(port, "新关键词")) == [note["id"]]
        assert ids(search(port, "中文资料")) == [LEGACY_ID]
    print("PASS explicit index rebuild repairs loss and survives a restart", flush=True)


def seed_benchmark(data):
    themes = ("周岚写了离线检索测试。", "Markdown 阅读笔记。", "桌面窗口设置。", "历史版本回顾。", "本地资料归档。")
    contents = ("今天整理旧资料并核对日期与原件。", " A note about the archive, paths and photos. ")
    rows = (
        item(str(uuid.UUID(int=number + 1)), f"条目 {number:05d} {themes[number % len(themes)]}",
             themes[number % len(themes)] + (contents[number % 2] + "\n") * (5 + number % 10))
        for number in range(10_000)
    )
    seed_v1(data, rows)


def benchmark(command, root):
    data = root / "一万条混合语料"
    seed_benchmark(data)
    start = perf_counter()
    with backend(command, data) as port:
        ready_ms = (perf_counter() - start) * 1000
        cases = ("离线检索", "周岚")
        for _ in range(5):
            for term in cases:
                assert len(search(port, term)["results"]) == 30
        timings = {term: [] for term in cases}
        for _ in range(50):
            for term in cases:
                start = perf_counter()
                found = search(port, term)
                timings[term].append((perf_counter() - start) * 1000)
                assert len(found["results"]) == 30 and found["next_offset"] == 30
        for term, goal in zip(cases, (300, 500)):
            samples = sorted(timings[term])
            p95 = samples[math.ceil(len(samples) * 0.95) - 1]
            print(f"{term}: HTTP first-page P95 {p95:.1f} ms (target {goal} ms)", flush=True)
            assert p95 <= goal
        print(f"10,000 entries: upgrade and sidecar ready {ready_ms:.0f} ms", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", type=Path, default=Path(__file__).with_name("main.py"))
    parser.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    target = args.target.resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-search-") as scratch:
        verify(command, Path(scratch))
        if args.benchmark:
            benchmark(command, Path(scratch))
