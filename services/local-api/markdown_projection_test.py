"""Test independently readable bodies, delayed repair, and backup restore."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from entries import EntryCreate, create_entry_router, open_workspace
from workspace_test import backend, call


def wait_for(check):
    until = monotonic() + 8
    while monotonic() < until:
        if check():
            return
        sleep(0.1)
    raise AssertionError("Markdown projection did not become consistent")


def verify(command, root: Path) -> None:
    library = root / "library"
    workspace = open_workspace(library)
    create = next(route.endpoint for route in create_entry_router(workspace).routes
                  if route.path == "/entries" and "POST" in route.methods)
    entry = create(EntryCreate(kind="journal", title="旧日记", body="# 独立正文\r\n\r\n", event_date="2026-12-12"))
    entry_id = entry["id"]
    markdown = library / "markdown" / f"{entry_id}.md"
    body = b"# " + "独立正文".encode() + b"\r\n\r\n"
    with backend(command, library) as port:
        wait_for(markdown.is_file)
        raw = markdown.read_bytes()
        assert raw.startswith(f"---\nid: \"{entry_id}\"\nversion: 1\n".encode())
        assert raw.endswith(body)
        markdown.unlink()
        markdown.mkdir()
        updated = call(port, "PUT", f"/entries/{entry_id}", {
            "kind": "journal", "title": "旧日记", "body": "更新正文",
            "event_date": "2026-12-12", "expected_version": entry["version"],
        })
        assert updated["body"] == "更新正文"
        sleep(1.2)
        markdown.rmdir()
        wait_for(markdown.is_file)
        assert markdown.read_text(encoding="utf-8").endswith("更新正文")
        assert "version: 2\n" in markdown.read_text(encoding="utf-8")

        trashed = call(port, "POST", f"/entries/{entry_id}/trash", {"expected_version": updated["version"]})
        wait_for(lambda: not markdown.exists())
        call(port, "POST", f"/entries/{entry_id}/restore", {"expected_version": trashed["version"]})
        wait_for(markdown.is_file)
        backup = root / "backup.zip"
        call(port, "POST", "/backups/create", {"path": str(backup)})
        parent = root / "restored"
        parent.mkdir()
        restored = call(port, "POST", "/backups/restore", {"path": str(backup), "parent": str(parent)})
        restored_file = Path(restored["path"]) / "markdown" / markdown.name
        assert restored_file.read_bytes() == markdown.read_bytes()

    markdown.write_text("外部覆盖", encoding="utf-8")
    with backend(command, library):
        wait_for(lambda: markdown.read_text(encoding="utf-8").endswith("更新正文"))


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-markdown-test-") as temporary:
        verify(command, Path(temporary))
    print("PASS open Markdown, queued filesystem recovery, trash, restore and restart repair")
