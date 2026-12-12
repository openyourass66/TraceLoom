"""Verify attachments, original sharing and backup round trips through the sidecar."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from workspace_test import backend, call


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    media = root / "样例录音.wav"
    media_bytes = b"RIFF" + b"\x12\x34\x56\x78" * (3 * 1024 * 1024)
    media.write_bytes(media_bytes)
    digest = sha256(media_bytes).hexdigest()
    media_object = f"originals/{digest[:2]}/{digest}"
    text = root / "原件.txt"
    text.write_text("同一原件", encoding="utf-8")
    text_hash = sha256(text.read_bytes()).hexdigest()
    text_object = f"originals/{text_hash[:2]}/{text_hash}"
    backup = root / "附件备份.zip"
    exported = root / "开放导出.zip"
    download = root / "另存.wav"
    parent = root / "恢复位置"
    parent.mkdir()

    with backend(command, data) as port:
        note = call(port, "POST", "/entries", {"title": "附件笔记", "kind": "note"}, expect=201)
        note_path = f"/entries/{note['id']}/attachments"
        journal = call(port, "POST", "/entries", {
            "title": "附件日记", "kind": "journal", "event_date": "2026-12-10", "private": True,
        }, expect=201)
        journal_path = f"/entries/{journal['id']}/attachments"
        call(port, "POST", "/imports", {"paths": [str(text)]})
        call(port, "GET", note_path, expect=401, authorized=False)
        added = call(port, "POST", note_path, {"paths": [str(media), str(text), str(root / "missing.md")]})
        assert [item["status"] for item in added] == ["added", "added", "failed"]
        assert added[0]["attachment"]["sha256"] == digest
        assert added[2]["detail"] == "not_a_file"
        note_media = added[0]["attachment"]
        duplicate = call(port, "POST", note_path, {"paths": [str(media)]})[0]
        assert duplicate["status"] == "duplicate" and duplicate["attachment"] == note_media
        journal_media = call(port, "POST", journal_path, {"paths": [str(media)]})[0]["attachment"]
        assert note_media["id"] != journal_media["id"] and journal_media["sha256"] == digest
        assert len(list((data / "originals").glob("*/*"))) == 2
        assert (data / media_object).read_bytes() == media_bytes

        note_save = f"{note_path}/{note_media['id']}/save"
        journal_save = f"{journal_path}/{journal_media['id']}/save"
        call(port, "POST", note_save, {"path": str(download)})
        assert download.read_bytes() == media_bytes
        call(port, "POST", note_save, {"path": str(data / "zhiji.sqlite3")}, expect=400)
        call(port, "POST", f"{note_path}/{journal_media['id']}/save", {"path": str(download)}, expect=404)
        (data / media_object).write_bytes(b"broken")
        call(port, "POST", journal_save, {"path": str(download)}, expect=500)
        assert download.read_bytes() == media_bytes
        (data / media_object).write_bytes(media_bytes)

        call(port, "POST", "/exports", {"path": str(exported)}, expect=409)
        export = call(port, "POST", "/exports", {"path": str(exported), "include_private": True})
        assert export["originals"] == 2
        with ZipFile(exported) as archive:
            assert archive.namelist().count(media_object) == archive.namelist().count(text_object) == 1
            assert archive.read(media_object) == media_bytes
            manifest = json.loads(archive.read("manifest.json"))
            by_id = {entry["id"]: entry for entry in manifest["entries"]}
            assert len(by_id[note["id"]]["attachments"]) == 2
            assert by_id[journal["id"]]["attachments"][0]["sha256"] == digest

        call(port, "DELETE", f"{note_path}/{note_media['id']}")
        assert len(call(port, "GET", note_path)) == 1
        assert call(port, "GET", journal_path) == [journal_media]
        trashed = call(port, "POST", f"/entries/{journal['id']}/trash", {"expected_version": journal["version"]})
        call(port, "POST", journal_path, {"paths": [str(text)]}, expect=409)
        assert call(port, "GET", journal_path) == [journal_media]
        call(port, "POST", f"/entries/{journal['id']}/restore", {"expected_version": trashed["version"]})
        call(port, "POST", "/backups/create", {"path": str(backup)}, expect=409)
        assert call(port, "POST", "/backups/create", {"path": str(backup), "include_private": True})["originals"] == 2
        recovered = call(port, "POST", "/backups/restore", {"path": str(backup), "parent": str(parent)})

    with backend(command, Path(recovered["path"])) as port:
        assert call(port, "GET", journal_path) == [journal_media]
        call(port, "POST", journal_save, {"path": str(download)})
        assert download.read_bytes() == media_bytes
    print("PASS attachment bytes, large files, duplicate sharing, partial failure, export and backup round trip")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-attachments-test-") as directory:
        verify(command, Path(directory))
