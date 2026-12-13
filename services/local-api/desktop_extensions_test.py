"""Run the desktop extension endpoints against disposable source or bundled libraries."""
import argparse
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command, root, fixtures):
    data = root / "测试库"
    target = root / "外置目录"
    target.mkdir()
    export = root / "聊天.csv"
    export.write_text("time,sender,content\n2026-12-12 12:30,Alice,private-test-message\n", encoding="utf8")
    with backend(command, data) as port:
        def post(path, payload, expect=200):
            return call(port, "POST", path, payload, expect=expect)

        for path in ("/imports/chat", "/media/extract", "/questions/web", "/backups/offsite"):
            call(port, "POST", path, {}, authorized=False, expect=401)
        entry = post("/imports/chat", {"path": str(export), "format": "wechat"})
        assert entry["status"] == "imported", entry
        identifier = entry["id"]
        base = f"/entries/{identifier}"
        note = call(port, "GET", base)
        assert note["private"] and "private-test-message" in note["body"]
        original, = call(port, "GET", base + "/attachments")
        post("/media/extract", {"entry_id": identifier, "attachment_id": original["id"], "mode": "ocr"}, 400)
        status = call(port, "GET", "/media/status")
        assert sum(status["completed"].values()) == 0
        if fixtures:
            cases = [
                ("sample.png", "ocr", "SAMPLE"),
                ("scan.pdf", "ocr", "SAMPLE"),
                ("demo.mkv", "subtitles", "Zhiji subtitle test"),
                ("voice.wav", "transcribe", "audio system"),
            ]
            for name, mode, expected in cases:
                file = (fixtures / name).resolve(strict=True)
                result, = post(base + "/attachments", {"paths": [str(file)]})
                assert result["status"] == "added", result
                job = {"entry_id": identifier, "attachment_id": result["attachment"]["id"], "mode": mode}
                content = post("/media/extract", job)
                assert expected.casefold() in content["text"].casefold(), content
                assert call(port, "GET", base)["body"] == note["body"]
                print("PASS", name, mode, flush=True)
            assert call(port, "GET", "/media/status")["completed"] == {"ocr": 2, "transcribe": 1, "subtitles": 1}

        options = {"parent": str(target), "password": "temporary-test-only", "include_private": False}
        assert post("/backups/offsite", options, 409)["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        options["include_private"] = True
        post("/backups/offsite", {**options, "parent": str(data)}, 400)
        post("/backups/offsite", {**options, "password": ""}, 400)
        first = post("/backups/offsite", options)
        second = post("/backups/offsite", options)
        assert first["verified"] and second["verified"] and first["path"] != second["path"]
        archive = Path(first["path"])
        assert archive.parent == target and archive.suffix == ".zjb"
        assert b"private-test-message" not in archive.read_bytes()
        restore = {"parent": str(root), "path": str(archive), "password": options["password"]}
        post("/backups/restore", {**restore, "password": "incorrect"}, 400)
        restored = Path(post("/backups/restore", restore)["path"])
        with sqlite3.connect(restored / "zhiji.sqlite3") as db:
            assert db.execute("SELECT body FROM entries WHERE id=?", (identifier,)).fetchone()[0] == note["body"]
        db.close()
        print("PASS authenticated chat import, media isolation and verified encrypted backup restore", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    parser.add_argument("--fixtures", type=Path)
    args = parser.parse_args()
    command = [str(args.packaged.resolve(strict=True))] if args.packaged else [sys.executable, str(Path(__file__).with_name("main.py"))]
    with TemporaryDirectory(prefix="zhiji-desktop-extensions-") as tmp:
        verify(command, Path(tmp), args.fixtures)
