"""Exercise the folder-watch import API through a live source or packaged sidecar."""

from hashlib import sha256
from pathlib import Path
import argparse
import sys
from tempfile import TemporaryDirectory
import time

from workspace_test import backend, call

FIRST = "# 监控笔记\r\n\r\n第一版正文\r\n".encode()
SECOND = "# 监控笔记\r\n\r\n第二版正文，已修改。\r\n".encode()


def watch_status(payload):
    assert {"enabled", "pending", "imported", "duplicates", "failed"} <= payload.keys(), payload
    assert isinstance(payload["pending"], int) and payload["pending"] >= 0
    assert isinstance(payload["imported"], int) and payload["imported"] >= 0
    assert isinstance(payload["duplicates"], int) and payload["duplicates"] >= 0
    assert isinstance(payload["failed"], int) and payload["failed"] >= 0
    return payload


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    folder = root / "监控目录"
    nested = folder / "子目录"
    nested.mkdir(parents=True)
    note = nested / "笔记.md"
    note.write_bytes(FIRST)

    with backend(command, data) as port:
        def scan():
            return watch_status(call(port, "POST", "/imports/watch/scan", {}))

        def wait_and_scan():
            time.sleep(1.2)
            return scan()

        assert call(port, "GET", "/imports/watch")["enabled"] is False
        assert call(port, "POST", "/imports/watch/start", {"path": str(data)}, expect=400)
        started = watch_status(call(port, "POST", "/imports/watch/start", {"path": str(folder)}))
        assert started["enabled"] is True
        assert started["pending"] >= 1, started

        first = wait_and_scan()
        assert first["enabled"] is True and first["pending"] == 0, first
        assert (first["imported"], first["duplicates"], first["failed"]) == (1, 0, 0), first
        entries = call(port, "GET", "/entries")
        assert len(entries) == 1, entries
        original = call(port, "GET", f"/entries/{entries[0]['id']}")
        assert original["private"] is True
        assert "第一版正文" in original.get("body", ""), original
        digest = sha256(FIRST).hexdigest()
        attachment, = call(port, "GET", f"/entries/{original['id']}/attachments")
        assert attachment["sha256"] == digest
        print("PASS watch start, initial pending, nested private import and stored original", flush=True)

        duplicate = nested / "副本.md"
        duplicate.write_bytes(FIRST)
        time.sleep(1.2)
        detected = scan()
        assert detected["pending"] == 1 and detected["imported"] == 1, detected
        deduplicated = wait_and_scan()
        assert (deduplicated["imported"], deduplicated["duplicates"], deduplicated["failed"]) == (1, 1, 0)
        assert len(call(port, "GET", "/entries")) == 1
        print("PASS identical content is recorded as a duplicate", flush=True)

        note.write_bytes(SECOND)
        time.sleep(1.2)
        detected = scan()
        assert detected["pending"] == 1 and detected["imported"] == 1, detected
        modified = wait_and_scan()
        assert (modified["imported"], modified["duplicates"], modified["failed"]) == (2, 1, 0)
        entries = call(port, "GET", "/entries")
        assert len(entries) == 2, entries
        assert call(port, "GET", f"/entries/{original['id']}")["body"] == original["body"]
        changed = next(entry for entry in entries if entry["id"] != original["id"])
        assert "第二版正文" in call(port, "GET", f"/entries/{changed['id']}")["body"]
        print("PASS modified source is saved as a separate entry and the old entry is unchanged", flush=True)

        note.unlink()
        duplicate.unlink()
        removed = watch_status(call(port, "POST", "/imports/watch/scan", {}))
        assert (removed["imported"], removed["duplicates"], removed["failed"]) == (2, 1, 0)
        assert len(call(port, "GET", "/entries")) == 2
        for entry in entries:
            assert call(port, "GET", f"/entries/{entry['id']}")["deleted_at"] is None
        print("PASS removing watched files does not delete library entries", flush=True)

        stopped = watch_status(call(port, "POST", "/imports/watch/stop", {}))
        assert stopped["enabled"] is False
        assert (stopped["imported"], stopped["duplicates"], stopped["failed"]) == (2, 1, 0), stopped
        assert call(port, "GET", "/imports/watch")["enabled"] is False
        print("PASS stop disables watching and reports cumulative session counts", flush=True)

    with backend(command, data) as port:
        assert call(port, "GET", "/imports/watch")["enabled"] is False
        assert len(call(port, "GET", "/entries")) == 2
        note.write_text("incomplete", encoding="utf8")
        call(port, "POST", "/imports/watch/start", {"path": str(folder)})
        note.write_text("finished document", encoding="utf8")
        assert call(port, "POST", "/imports/watch/scan", {})["pending"] == 1
        moved = root / "offline"
        folder.rename(moved)
        assert call(port, "POST", "/imports/watch/scan", {})["last_error"] == "unavailable"
        moved.rename(folder)
        deadline = time.monotonic() + 34
        while time.monotonic() < deadline:
            result = call(port, "GET", "/imports/watch")
            if result["imported"]:
                break
            time.sleep(0.5)
        assert result["imported"] == 1 and not result["last_error"], result
        entries = call(port, "GET", "/entries")
        assert len(entries) == 3
        assert any(call(port, "GET", f"/entries/{item['id']}")["body"] == "finished document" for item in entries)
    print("PASS restart disabled, automatic recovery and stable background import", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-folder-watch-test-") as directory:
        verify(command, Path(directory))
