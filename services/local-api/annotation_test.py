"""Verify the independent "my note" annotation field through the live API."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from entries import DATA_VERSION, open_workspace
from workspace_test import backend, call

NOTE = {"kind": "note", "title": "带说明的资料", "body": "提取正文内容。\n"}


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    sample = root / "附件.txt"
    sample.write_text("原件字节", encoding="utf-8")

    with backend(command, data) as port:
        created = call(
            port, "POST", "/entries",
            NOTE | {"annotation": "这是我自己写的用途说明。"},
            expect=201,
        )
        assert created["annotation"] == "这是我自己写的用途说明。"
        stored = call(port, "GET", f"/entries/{created['id']}")
        assert stored["body"] == "提取正文内容。\n"
        assert stored["annotation"] == "这是我自己写的用途说明。"

        listed = call(port, "GET", "/entries")[0]
        assert listed["annotation"] == "这是我自己写的用途说明。"

        found = call(port, "POST", "/search", {"q": "用途说明"})
        assert [item["id"] for item in found["results"]] == [created["id"]]
        print("PASS local search matches text that only exists in the annotation", flush=True)

        call(
            port, "PUT", f"/entries/{created['id']}",
            NOTE | {"annotation": "第二版的说明。", "expected_version": 1},
        )
        call(
            port, "PUT", f"/entries/{created['id']}",
            NOTE | {"annotation": "冲突版本。", "expected_version": 1},
            expect=409,
        )
        print("PASS annotation is stored separately and protected by the entry version", flush=True)

        imported = call(port, "POST", "/imports", {"paths": [str(sample)]}, expect=(200, 201))[0]
        fresh = call(port, "GET", f"/entries/{imported['id']}")
        assert fresh["annotation"] == ""
        assert fresh["body"].strip()
        print("PASS imported materials keep an empty annotation by default", flush=True)

    with backend(command, data) as port:
        reopened = call(port, "GET", f"/entries/{created['id']}")
        assert reopened["annotation"] == "第二版的说明。"
    print("PASS annotation survives a restart", flush=True)

    # Simulate an older library that never had the column and reopen it.
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        connection.execute("ALTER TABLE entries DROP COLUMN annotation")
        connection.execute("PRAGMA user_version = 20")
        connection.commit()
    open_workspace(data)
    with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
        body = connection.execute(
            "SELECT body, annotation FROM entries WHERE id = ?", (created["id"],)
        ).fetchone()
    assert version == DATA_VERSION == 21
    assert "annotation" in columns
    assert body == ("提取正文内容。\n", "")
    print("PASS opening a v20 library adds the annotation column without touching the body", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-annotation-test-") as directory:
        verify(command, Path(directory))
