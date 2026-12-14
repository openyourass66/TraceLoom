"""Exercise batch trash, restore and permanent delete through the live API."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from workspace_test import backend, call

JOURNAL = {"kind": "journal", "title": "批量日记", "body": "批量处理正文。\n", "event_date": "2026-12-14"}
NOTE = {"kind": "note", "title": "批量笔记", "body": "批量处理笔记。\n"}


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    sample = root / "附件.txt"
    sample.write_text("原件字节", encoding="utf-8")

    with backend(command, data) as port:
        first = call(port, "POST", "/entries", JOURNAL, expect=201)
        second = call(port, "POST", "/entries", NOTE, expect=201)
        third = call(port, "POST", "/entries", NOTE | {"title": "批量笔记二"}, expect=201)

        trashed = call(
            port, "POST", "/entries/bulk",
            {"action": "trash", "ids": [first["id"], second["id"], third["id"]]},
        )
        assert trashed["action"] == "trash" and len(trashed["ids"]) == 3
        assert call(port, "GET", "/entries") == []
        assert len(call(port, "GET", "/entries?deleted=true")) == 3
        print("PASS batch trash moves every selected entry to the trash", flush=True)

        restored = call(
            port, "POST", "/entries/bulk",
            {"action": "restore", "ids": [first["id"], second["id"]]},
        )
        assert restored["ids"] == [first["id"], second["id"]]
        active = {entry["id"] for entry in call(port, "GET", "/entries")}
        assert active == {first["id"], second["id"]}
        assert len(call(port, "GET", "/entries?deleted=true")) == 1
        print("PASS batch restore returns the selected entries to the workspace", flush=True)

        call(port, "POST", "/entries/bulk", {"action": "trash", "ids": [third["id"]]}, expect=409)
        call(port, "POST", "/entries/bulk", {"action": "restore", "ids": [first["id"]]}, expect=409)
        call(port, "POST", "/entries/bulk", {"action": "purge", "ids": [first["id"]]}, expect=409)
        print("PASS state conflicts are refused per entry", flush=True)

        imported = call(port, "POST", "/imports", {"paths": [str(sample)]}, expect=(200, 201))[0]
        with closing(sqlite3.connect(data / "zhiji.sqlite3")) as connection:
            stored = connection.execute(
                "SELECT relative_path FROM entry_originals WHERE entry_id = ?",
                (imported["id"],),
            ).fetchone()[0]
        assert (data / stored).exists()
        call(port, "POST", "/entries/bulk", {"action": "trash", "ids": [imported["id"]]})
        purged = call(port, "POST", "/entries/bulk", {"action": "purge", "ids": [imported["id"]]})
        assert purged["purged_files"] == 1
        assert not (data / stored).exists()
        print("PASS permanent delete removes the stored original bytes", flush=True)

        journal = call(port, "POST", "/entries", JOURNAL, expect=201)
        copied = call(
            port, "POST", "/knowledge/copies",
            {"journal_id": journal["id"], "folder_id": None, "include_summary": False},
            expect=201,
        )
        call(
            port, "POST", "/entries/bulk",
            {"action": "trash", "ids": [journal["id"], copied["id"]]},
        )
        call(port, "POST", "/entries/bulk", {"action": "purge", "ids": [journal["id"]]}, expect=409)
        print("PASS purging a source with live dependents is refused", flush=True)

    with backend(command, data) as port:
        remaining = {entry["id"] for entry in call(port, "GET", "/entries?deleted=true")}
        assert remaining == {third["id"], journal["id"], copied["id"]}, remaining
    print("PASS batch state survives a restart", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-bulk-entries-test-") as directory:
        verify(command, Path(directory))
