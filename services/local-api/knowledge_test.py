"""Exercise managed material previews and linked folder sources."""

from pathlib import Path
import argparse
import json
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from workspace_test import TOKEN, backend, call

IMAGE = b"\x89PNG\r\n\x1a\n" + b"linked-image-bytes"
FIRST = "# 关联笔记\n\n第一版。\n"
SECOND = "# 关联笔记\n\n第二版。\n"


def content(port: int, entry_id: str, *, range_value: str | None = None) -> tuple[int, dict, bytes]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if range_value:
        headers["Range"] = range_value
    request = Request(
        f"http://127.0.0.1:{port}/knowledge/materials/{entry_id}/content",
        headers=headers,
    )
    try:
        with urlopen(request, timeout=12) as response:
            return response.status, dict(response.headers), response.read()
    except HTTPError as error:
        with error:
            return error.code, dict(error.headers), error.read()


def verify(command: list[str], root: Path) -> None:
    data = root / "资料库"
    source = root / "已有资料"
    nested = source / "子目录"
    nested.mkdir(parents=True)
    image = source / "湖岸.png"
    image.write_bytes(IMAGE)
    note = nested / "笔记.md"
    note.write_text(FIRST, encoding="utf-8")

    with backend(command, data) as port:
        assert call(port, "GET", "/knowledge/sources") == []
        started = call(
            port,
            "POST",
            "/knowledge/sources",
            {"path": str(source), "recursive": True, "index_text": True},
        )
        assert started["name"] == "已有资料" and started["item_count"] == 2, started
        source_id = started["id"]
        entries = call(port, "GET", "/entries")
        assert len(entries) == 2, entries
        image_entry = next(entry for entry in entries if entry["title"] == "湖岸")
        note_entry = next(entry for entry in entries if entry["title"] == "笔记")
        assert image_entry["material"]["storage"] == "linked"
        assert image_entry["material"]["type"] == "image"
        assert note_entry["material"]["source_id"] == source_id
        assert "第一版" in call(port, "GET", f"/entries/{note_entry['id']}")["body"]
        found = call(port, "POST", "/search", {"q": "第一版"})
        assert [item["id"] for item in found["results"]] == [note_entry["id"]]
        assert not list((data / "originals").glob("*/*")), "linked files must not be copied"
        exported = root / "关联资料导出.zip"
        call(port, "POST", "/exports", {"path": str(exported), "include_private": True})
        with ZipFile(exported) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            exported_image = next(
                item for item in manifest["entries"] if item["id"] == image_entry["id"]
            )
            assert exported_image["linked_material"]["state"] == "available"
            assert not any(name.startswith("originals/") for name in archive.namelist())

        status, headers, body = content(port, image_entry["id"])
        assert status == 200 and body == IMAGE
        assert next(
            value for name, value in headers.items() if name.lower() == "content-type"
        ).startswith("image/png")
        status, headers, body = content(port, image_entry["id"], range_value="bytes=0-7")
        assert status == 206 and body == IMAGE[:8], (status, headers, body)
        print("PASS linked source creates browsable entries without copying originals", flush=True)

        moved = root / "临时移走的资料"
        source.rename(moved)
        unavailable = call(port, "POST", f"/knowledge/sources/{source_id}/scan", {})
        assert unavailable["last_error"] == "unavailable"
        assert call(port, "GET", f"/entries/{image_entry['id']}")["material"]["state"] == "missing"
        moved.rename(source)
        recovered = call(port, "POST", f"/knowledge/sources/{source_id}/scan", {})
        assert recovered["last_error"] is None
        assert call(port, "GET", f"/entries/{image_entry['id']}")["material"]["state"] == "available"
        print("PASS unavailable roots and recovered roots update linked material status", flush=True)

        note.write_text(SECOND, encoding="utf-8")
        rescanned = call(port, "POST", f"/knowledge/sources/{source_id}/scan", {})
        assert rescanned["item_count"] == 2
        assert "第二版" in call(port, "GET", f"/entries/{note_entry['id']}")["body"]
        assert len(call(port, "GET", f"/entries/{note_entry['id']}/history")) >= 1
        print("PASS linked source updates are reindexed without creating duplicate entries", flush=True)

        image.unlink()
        call(port, "POST", f"/knowledge/sources/{source_id}/scan", {})
        missing = call(port, "GET", f"/entries/{image_entry['id']}")
        assert missing["material"]["state"] == "missing"
        assert content(port, image_entry["id"])[0] == 409
        assert call(port, "GET", f"/entries/{image_entry['id']}")["deleted_at"] is None
        print("PASS missing external files remain as item metadata with explicit unavailable state", flush=True)

        converted = call(port, "POST", f"/knowledge/materials/{note_entry['id']}/import", {})
        assert converted["storage"] == "managed" and converted["state"] == "available"
        assert len(list((data / "originals").glob("*/*"))) == 1
        assert call(port, "GET", "/knowledge/sources")[0]["item_count"] == 1
        converted_content = content(port, note_entry["id"])
        assert converted_content[2] == note.read_bytes(), converted_content
        print("PASS selected linked material can be converted into a managed original", flush=True)

        stopped = call(port, "POST", f"/knowledge/sources/{source_id}/toggle", {"enabled": False})
        assert stopped["enabled"] is False
        assert call(port, "GET", f"/entries/{image_entry['id']}")["material"]["state"] == "detached"

    with backend(command, data) as port:
        sources = call(port, "GET", "/knowledge/sources")
        assert len(sources) == 1 and sources[0]["enabled"] is False
        entries = call(port, "GET", "/entries")
        assert len(entries) == 2
        managed = next(entry for entry in entries if entry["id"] == note_entry["id"])
        assert managed["material"]["storage"] == "managed"
        assert content(port, note_entry["id"])[2] == note.read_bytes()
    print("PASS linked sources and item relationships persist across restart", flush=True)

    encrypted_data = root / "加密资料库"
    encrypted_parent = root / "加密副本"
    encrypted_parent.mkdir()
    with backend(command, encrypted_data) as port:
        imported = call(port, "POST", "/imports", {"paths": [str(source / "子目录" / "笔记.md")]})[0]
        encrypted = call(
            port,
            "POST",
            "/backups/encrypt-library",
            {"parent": str(encrypted_parent)},
        )
    with backend(command, Path(encrypted["path"])) as port:
        status, _, body = content(port, imported["id"])
        assert status == 200 and body == note.read_bytes(), (status, body)
    print("PASS managed material preview decrypts on demand inside an encrypted library", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--packaged", type=Path)
    target = (parser.parse_args().packaged or Path(__file__).with_name("main.py")).resolve(strict=True)
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-knowledge-test-") as directory:
        verify(command, Path(directory))
