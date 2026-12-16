"""Verify the Windows sidecar from source and, optionally, its packaged executable."""

import argparse
import json
from pathlib import Path
from queue import Queue
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(port, path, token=None):
    headers = {"Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}{path}", headers=headers), timeout=4) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, None


def open_backend(command, folder):
    token = secrets.token_hex(32)
    process = subprocess.Popen(
        [*command, "--data-dir", str(folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW
    )
    try:
        process.stdin.write(token + "\n")
        process.stdin.flush()
        lines = Queue()
        Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
        ready = json.loads(lines.get(timeout=20))
        assert set(ready) == {"event", "protocol", "port"}, ready
        assert ready["event"] == "ready" and ready["protocol"] == 1 and 0 < ready["port"] < 65536, ready
    except Exception:
        process.kill()
        out, err = process.communicate(timeout=5)
        raise RuntimeError(f"backend failed to start: {out!r} {err!r}")
    return process, ready["port"], token


def stop_backend(process, port, explicit=True):
    try:
        if explicit:
            process.stdin.write("stop\n")
            process.stdin.flush()
        process.stdin.close()
        assert process.wait(timeout=12) == 0, process.stderr.read()
        assert process.stdout.read() == ""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            assert client.connect_ex(("127.0.0.1", port)) != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def assert_rejected(command, folder, token, expected=None):
    process = subprocess.run(
        [*command, "--data-dir", str(folder)], input=token + "\n",
        capture_output=True, text=True, encoding="utf-8", timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW
    )
    assert process.returncode != 0 and process.stdout == "", (process.returncode, process.stdout, process.stderr)
    if expected is not None:
        assert expected in process.stderr, process.stderr
    if token:
        assert token not in process.stderr


def assert_persistent_workspace(folder):
    database = folder / "zhiji.sqlite3"
    assert database.is_file(), database
    connection = sqlite3.connect(database)
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        connection.close()
    assert version == 22, version
    assert {"entries", "entry_originals", "entry_search", "entry_search_fts"} <= tables, tables


def verify(label, command):
    with tempfile.TemporaryDirectory(prefix="知迹 进程验证 ") as dirname:
        root = Path(dirname)
        first = root / "本地 数据"
        second = root / "另一 目录"
        invalid = root / "版本过高"
        invalid.mkdir()
        db = invalid / "zhiji.sqlite3"
        connection = sqlite3.connect(db)
        connection.execute("pragma user_version=9999")
        connection.close()
        original = db.read_bytes()
        assert_rejected(command, first, "")
        assert_rejected(command, first, "g" * 64)
        assert_rejected(command, first, "a" * 65)
        assert_rejected(command, invalid, secrets.token_hex(32), expected="E_DB_VERSION_UNSUPPORTED")
        assert db.read_bytes() == original
        assert not first.exists()
        process, port, token = open_backend(command, first)
        try:
            netstat = subprocess.check_output(
                ["netstat", "-ano", "-p", "tcp"], text=True, errors="replace"
            )
            listeners = [
                fields
                for row in netstat.splitlines()
                if (fields := row.split())
                and fields[0] == "TCP"
                and fields[1].rsplit(":", 1)[-1] == str(port)
                and fields[2] == "0.0.0.0:0"
            ]
            assert len(listeners) == 1 and listeners[0][1] == f"127.0.0.1:{port}", listeners
            if label == "onedir":
                assert int(listeners[0][-1]) == process.pid, listeners
            assert request(port, "/health", token) == (200, {"status": "ready"})
            assert request(port, "/health") == (401, None)
            assert request(port, "/health", secrets.token_hex(32)) == (401, None)
            assert request(port, "/docs", token) == (404, None)
            assert request(port, "/openapi.json", token) == (404, None)
            assert_rejected(command, first, secrets.token_hex(32))
            other, other_port, other_token = open_backend(command, second)
            try:
                assert other_port != port
                assert request(other_port, "/health", other_token)[0] == 200
            finally:
                stop_backend(other, other_port)
        finally:
            stop_backend(process, port)
        assert_persistent_workspace(first)
        again, again_port, again_token = open_backend(command, first)
        try:
            assert request(again_port, "/health", again_token)[0] == 200
        finally:
            stop_backend(again, again_port, explicit=False)
        assert_persistent_workspace(first)
        assert (first / "backend.lock").is_file()
    print(label, "token, actual listener, second instance, version, explicit shutdown, EOF and restart PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packaged", type=Path, help="Path to the onedir executable")
    args = parser.parse_args()
    source = Path(__file__).with_name("main.py")
    verify("source", [sys.executable, str(source)])
    if args.packaged is not None:
        verify("onedir", [str(args.packaged.resolve(strict=True))])


if __name__ == "__main__":
    main()
