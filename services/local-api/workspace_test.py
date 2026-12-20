"""Exercise the workspace API through a live source or packaged sidecar."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
from queue import Queue
import secrets
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from entries import DATA_VERSION

TOKEN = secrets.token_hex(32)
MODIFY_DATE = "2026-12-12"
BODY = "# 周岚\r\n\r\n- [ ] 中文\r\n\r\n"
SOURCE = b"\xef\xbb\xbf" + "# 事务失败样例\r\n\r\n原始字节\r\n".encode()
SOURCE_DIGEST = sha256(SOURCE).hexdigest()


@contextmanager
def backend(command, data):
    process = subprocess.Popen(
        [*command, "--data-dir", str(data)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        process.stdin.write(TOKEN + "\n")
        process.stdin.flush()
        lines = Queue()
        Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
        line = lines.get(timeout=20)
        assert line, process.stderr.read()
        ready = json.loads(line)
        assert ready["event"] == "ready"
        yield ready["port"]
    finally:
        if process.poll() is None:
            process.stdin.write("stop\n")
            process.stdin.flush()
            try:
                assert process.wait(timeout=10) == 0, process.stderr.read()
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise


def call(port, method, path, body=None, *, expect=200, authorized=True):
    headers = {"Connection": "close"}
    if authorized:
        headers["Authorization"] = f"Bearer {TOKEN}"
    payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = Request(f"http://127.0.0.1:{port}{path}", payload, headers, method=method)
    try:
        with urlopen(request, timeout=12) as response:
            status = response.status
            data = json.load(response)
    except HTTPError as error:
        with error:
            status = error.code
            data = json.load(error)
    allowed = (expect,) if isinstance(expect, int) else expect
    assert status in allowed, (method, path, allowed, status, data)
    return data


def verify(command, root):
    data = root / "中文 测试库"
    files = root / "导入 数据"
    data.mkdir()
    files.mkdir()
    database = data / "zhiji.sqlite3"
    with closing(sqlite3.connect(database)) as con:
        con.execute("pragma user_version=0")
    source = files / "中文 空格.md"
    source.write_bytes(SOURCE)
    failure = files / "损坏 编码.txt"
    failure.write_bytes(b"\xff\xfe")
    export_path = root / "开放 导出.zip"
    sentry = b"previous content must survive denied export"
    export_path.write_bytes(sentry)

    with backend(command, data) as port:
        assert call(port, "GET", "/health") == {"status": "ready"}
        call(port, "GET", "/entries", expect=401, authorized=False)
        assert call(port, "GET", "/entries") == []
        backup_files = [p for p in data.rglob("*") if p.is_file() and p != database and "backup" in p.parent.name.lower()]
        assert backup_files, "Existing v0 DB has no migration backup"
        with closing(sqlite3.connect(database)) as con:
            assert con.execute("pragma user_version").fetchone() == (DATA_VERSION,)
            assert con.execute("pragma journal_mode").fetchone() == ("wal",)
        print("PASS v0 migration, backup, schema version, WAL and authenticated entry API", flush=True)
        draft = {
            "kind": "journal", "title": "切片一日记", "body": BODY, "event_date": "2026-12-11",
            "category": "生活", "tags": ["旅途", "阅读", "阅读"], "private": True,
        }
        entry = call(port, "POST", "/entries", draft, expect=201)
        entry_path = f"/entries/{entry['id']}"
        assert entry["version"] == 1 and entry["body"] == BODY
        assert entry["event_date"] == "2026-12-11" and entry["category"] == "生活"
        assert entry["private"] and entry["tags"] == ["旅途", "阅读"]
        assert call(port, "GET", entry_path) == entry
        update = {**draft, "event_date": MODIFY_DATE, "expected_version": 1}
        latest = call(port, "PUT", entry_path, update)
        assert latest["version"] == 2 and latest["event_date"] == MODIFY_DATE and latest["body"] == BODY
        assert call(port, "PUT", entry_path, update, expect=409)["detail"] == "VERSION_CONFLICT"
        assert call(port, "GET", entry_path) == latest
        assert call(port, "GET", "/entries?summary=true")[0]["id"] == entry["id"]
        assert "body" not in call(port, "GET", "/entries?summary=true")[0]

        def edit_at_same_version(title):
            return call(
                port, "PUT", entry_path,
                {**update, "title": title, "expected_version": latest["version"]},
                expect=(200, 409),
            )

        with ThreadPoolExecutor(max_workers=2) as workers:
            edits = list(workers.map(edit_at_same_version, ("并发版本甲", "并发版本乙")))
        assert sum(edit.get("detail") == "VERSION_CONFLICT" for edit in edits) == 1
        winner = next(edit for edit in edits if "version" in edit)
        assert winner["version"] == latest["version"] + 1
        assert call(port, "GET", entry_path) == winner
        print("PASS journal values, original Markdown, optimistic concurrency and lightweight list", flush=True)
        # SQLite trigger deliberately fails after object publication, during the entry transaction.
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                "CREATE TRIGGER force_import_failure BEFORE INSERT ON entries "
                "WHEN NEW.title IN ('事务失败样例', '中文 空格') "
                "BEGIN SELECT RAISE(ABORT, 'acceptance test'); END"
            )
            attempted = call(port, "POST", "/imports", {"paths": [str(source)]})
            assert attempted[0]["status"] == "failed", attempted
            assert len(call(port, "GET", "/entries")) == 1
            published = [
                path for path in data.rglob("*")
                if path.is_file() and path.stat().st_size == len(SOURCE) and path.read_bytes() == SOURCE
            ]
            assert published, "Test did not reach object publication before the SQL error"
        finally:
            connection.execute("DROP TRIGGER IF EXISTS force_import_failure")
            connection.close()
        results = call(port, "POST", "/imports", {"paths": [str(source), str(failure), str(source)]})
        assert [item["status"] for item in results] == ["imported", "failed", "duplicate"], results
        imported = results[0]
        imported_path = f"/entries/{imported['id']}"
        assert imported["id"] == results[2]["id"]
        published[0].unlink()
        repaired = call(port, "POST", "/imports", {"paths": [str(source)]})[0]
        assert repaired["status"] == "duplicate" and repaired["id"] == imported["id"]
        assert published[0].read_bytes() == SOURCE
        deleted = call(port, "POST", imported_path + "/trash", {"expected_version": imported["version"]})
        assert deleted["deleted_at"]
        assert call(port, "GET", "/entries?deleted=true")[0]["id"] == imported["id"]
        restore_needed = call(port, "POST", "/imports", {"paths": [str(source)]})
        assert restore_needed[0]["status"] == "restore_needed"
        restored = call(port, "POST", imported_path + "/restore", {"expected_version": deleted["version"]})
        assert restored["id"] == imported["id"] and restored["deleted_at"] is None
        print("PASS post-publication database failure, retry, batch errors, deduplication and restore", flush=True)
        denied = call(port, "POST", "/exports", {"path": str(export_path), "include_private": False}, expect=409)
        assert denied["detail"] == "PRIVATE_CONFIRMATION_REQUIRED"
        assert export_path.read_bytes() == sentry
        exported = call(port, "POST", "/exports", {"path": str(export_path), "include_private": True})
        assert (exported["entries"], exported["originals"]) == (2, 1)
        with ZipFile(export_path) as bundle:
            assert bundle.testzip() is None
            manifest = json.loads(bundle.read("manifest.json"))
            assert manifest["format_version"] == 1
            record = next(item for item in manifest["entries"] if item["id"] == entry["id"])
            assert record["event_date"] == MODIFY_DATE and record["private"]
            assert record["category"] == "生活" and record["tags"] == ["旅途", "阅读"]
            assert any(bundle.read(name) == BODY.encode() for name in bundle.namelist() if name.startswith("entries/"))
            original_name = next(name for name in bundle.namelist() if name.startswith("originals/"))
            assert sha256(bundle.read(original_name)).hexdigest() == SOURCE_DIGEST
            assert SOURCE_DIGEST in json.dumps(manifest)
        print("PASS private export confirmation, atomic destination, manifest and exact source hash", flush=True)
    with backend(command, data) as port:
        assert call(port, "GET", entry_path)["event_date"] == MODIFY_DATE
        assert len(call(port, "GET", "/entries")) == 2
    print("PASS persistent workspace reopened with database and originals intact", flush=True)


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-workspace-") as scratch:
        verify(command, Path(scratch))
