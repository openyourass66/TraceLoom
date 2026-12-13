"""Round-trip a synthetic Windows library through the authenticated sidecar."""

from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from entries import WorkspaceError, open_workspace, write_transaction
from workspace_test import backend, call


def verify(root: Path) -> None:
    command = [sys.executable, str(Path(__file__).with_name("main.py"))]
    plain = root / "普通库"
    marker = "vaultsecretcontent"
    source = root / "原件.md"
    source.write_text(marker, encoding="utf-8")
    media = root / "附件.bin"
    media.write_bytes(b"secretMediaContent" * 80000)
    digest = sha256(media.read_bytes()).hexdigest()
    relative = f"originals/{digest[:2]}/{digest}"
    endpoint = "/backups/encrypt-library"
    location = {"parent": str(root)}
    with backend(command, plain) as port:
        call(port, "POST", endpoint, location, authorized=False, expect=401)
        call(port, "POST", endpoint, {"parent": str(plain)}, expect=400)
        first = call(port, "POST", "/imports", {"paths": [str(source)]})[0]["id"]
        copy = call(port, "POST", endpoint, location)
        assert (copy["entries"], copy["originals"]) == (1, 1)
        assert call(port, "GET", f"/entries/{first}")["body"] == marker
    directory = Path(copy["path"])
    backup = {"path": str(root / "backup.zjb"), "password": "test password only"}
    with backend(command, directory) as port:
        call(port, "POST", endpoint, location, expect=409)
        call(port, "POST", "/backup-schedule/enable", location, expect=409)
        assert call(port, "POST", "/search", {"q": marker})["results"][0]["id"] == first
        note = call(port, "POST", "/entries", {
            "title": "私密测试", "kind": "note", "body": marker, "private": True,
        }, expect=201)
        source.write_text(marker + "second", encoding="utf-8")
        second = call(port, "POST", "/imports", {"paths": [str(source)]})[0]["id"]
        attachments = f"/entries/{note['id']}/attachments"
        add = {"paths": [str(media)]}
        item = call(port, "POST", attachments, add)[0]["attachment"]
        assert call(port, "POST", attachments, add)[0]["status"] == "duplicate"
        save = f"{attachments}/{item['id']}/save"
    database = directory / "zhiji.sqlite3"
    wrapper = directory / "zhiji.vault"
    assert not list(directory.rglob("*.md"))
    for path in directory.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert marker.encode() not in data and b"secretMediaContent" not in data, path
    original = database.read_bytes()
    with write_transaction(open_workspace(directory)):
        pass
    assert database.read_bytes() == original
    with backend(command, directory) as port:
        assert call(port, "GET", f"/entries/{second}")["body"] == marker + "second"
        out = root / "另存.bin"
        call(port, "POST", save, {"path": str(out)})
        assert out.read_bytes() == media.read_bytes()
        export = root / "export.zip"
        call(port, "POST", "/exports", {"path": str(export), "include_private": True})
        with ZipFile(export) as archive:
            assert archive.read(relative) == media.read_bytes()
        call(port, "POST", "/backups/create", backup, expect=409)
        call(port, "POST", "/backups/create", {**backup, "include_private": True})
        restored = call(port, "POST", "/backups/restore", {**backup, **location})
        assert (Path(restored["path"]) / relative).read_bytes() == media.read_bytes()
        encrypted = directory / relative
        payload = encrypted.read_bytes()
        encrypted.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        out.write_bytes(b"preserve")
        call(port, "POST", save, {"path": str(out)}, expect=500)
        assert out.read_bytes() == b"preserve"
    for path in (database, wrapper):
        saved = path.read_bytes()
        for damaged in (None, saved[:-1] + bytes([saved[-1] ^ 1])):
            if damaged is None:
                path.unlink()
            else:
                path.write_bytes(damaged)
            try:
                open_workspace(directory)
            except WorkspaceError as error:
                assert error.label == "E_DB_UNREADABLE"
            else:
                raise AssertionError("accepted a missing or corrupt vault file")
            assert (path.read_bytes() if path.exists() else None) == damaged
            path.write_bytes(saved)
    assert open_workspace(directory).vault is not None
    print("PASS encrypted copy, restart, search, attachments, export, backup and corruption")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-vault-") as temporary:
        verify(Path(temporary))
