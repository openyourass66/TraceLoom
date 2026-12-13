"""Exercise session-scoped open access through a live source or packaged sidecar."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from queue import Queue
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TOKEN = secrets.token_hex(32)
PUBLIC_BODY = "# 周岚\r\n\r\n授权范围内的公开正文\r\n"
OTHER_BODY = "# 周岚\r\n\r\n另一条授权正文\r\n"
HIDDEN_BODY = "# 周岚\r\n\r\n未授权的正文\r\n"
PRIVATE_BODY = "# 私密\r\n\r\n不得外泄的正文\r\n"
CLIENT_NAME = "开放读取测试"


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


def call(port, method, path, body=None, *, token=None, expect=200, headers=None):
    request_headers = {"Connection": "close"}
    if token is not None:
        request_headers["Authorization"] = f"Bearer {token}"
    if headers:
        request_headers.update(headers)
    payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(f"http://127.0.0.1:{port}{path}", payload, request_headers, method=method)
    try:
        with urlopen(request, timeout=12) as response:
            status = response.status
            raw = response.read()
    except HTTPError as error:
        with error:
            status = error.code
            raw = error.read()
    allowed = (expect,) if isinstance(expect, int) else expect
    data = json.loads(raw) if raw else None
    assert status in allowed, (method, path, allowed, status, data)
    return data


def grant(port, entries, expect=200):
    return call(
        port, "POST", "/access/grant",
        {"entries": entries, "client": CLIENT_NAME}, token=TOKEN, expect=expect,
    )


def create(port, title, body, *, private=False):
    return call(
        port, "POST", "/entries",
        {"kind": "note", "title": title, "body": body, "private": private},
        token=TOKEN, expect=201,
    )


def open_query(port, token, query="", expect=200, headers=None):
    return call(
        port, "POST", "/open/v1/query", {"query": query},
        token=token, expect=expect, headers=headers,
    )


def mcp(port, token, payload, expect=200):
    return call(port, "POST", "/open/mcp", payload, token=token, expect=expect)


def verify(label, command):
    with TemporaryDirectory(prefix="zhiji-open-access-") as scratch:
        data = Path(scratch) / "开放 授权库"
        data.mkdir()
        with backend(command, data) as port:
            assert call(port, "GET", "/access/status", token=TOKEN) == {
                "enabled": False, "client": "", "count": 0, "seconds": 0, "calls": 0,
            }
            assert open_query(port, None, expect=401)["detail"] == "unauthorized"
            assert call(
                port, "POST", "/open/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"}, expect=401,
            )["detail"] == "unauthorized"
            print("PASS open access starts disabled and rejects unauthenticated REST/MCP", flush=True)

            first = create(port, "公开 甲", PUBLIC_BODY)
            second = create(port, "公开 乙", OTHER_BODY)
            hidden = create(port, "未授权 丙", HIDDEN_BODY)
            private = create(port, "私密 丁", PRIVATE_BODY, private=True)
            assert first["private"] is False and private["private"] is True

            denied = grant(port, {private["id"]: private["version"]}, expect=409)
            assert denied["detail"] == "ACCESS_SOURCE_CHANGED"
            denied = grant(
                port,
                {first["id"]: first["version"], private["id"]: private["version"]},
                expect=409,
            )
            assert denied["detail"] == "ACCESS_SOURCE_CHANGED"
            assert call(port, "GET", "/access/status", token=TOKEN)["enabled"] is False
            print("PASS private entries are never eligible for a grant", flush=True)

            granted = grant(port, {first["id"]: first["version"], second["id"]: second["version"]})
            client_token = granted["token"]
            assert granted["base"] == f"http://127.0.0.1:{port}/open"
            status = call(port, "GET", "/access/status", token=TOKEN)
            assert status["enabled"] is True and status["client"] == CLIENT_NAME
            assert status["count"] == 2 and 0 < status["seconds"] <= 3600
            assert status["calls"] == 0

            result = open_query(port, client_token)
            ids = {entry["id"] for entry in result["entries"]}
            assert result["total"] == 2 and ids == {first["id"], second["id"]}
            assert hidden["id"] not in ids and private["id"] not in ids
            readable = next(entry for entry in result["entries"] if entry["id"] == first["id"])
            assert readable["body"] == PUBLIC_BODY and readable["length"] == len(PUBLIC_BODY)
            assert readable["history"] == [] and result["relations"] == []
            assert open_query(port, client_token, "未授权")["total"] == 0
            assert open_query(port, client_token, "周岚")["total"] == 2
            print("PASS grant is pinned to the specified entry versions and REST returns only those entries", flush=True)

            for method, path, body in (
                ("GET", "/access/status", None),
                ("POST", "/access/grant", {"entries": {first["id"]: first["version"]}, "client": "越权"}),
                ("POST", "/access/revoke", None),
                ("GET", "/entries", None),
                ("GET", f"/entries/{first['id']}", None),
                ("GET", "/health", None),
            ):
                refused = call(port, method, path, body, token=client_token, expect=401)
                assert refused["detail"] == "unauthorized"
            refused = open_query(
                port, client_token, headers={"Origin": "http://example.invalid"}, expect=401,
            )
            assert refused["detail"] == "unauthorized"
            print("PASS the client token cannot use management APIs or browser-origin requests", flush=True)

            initialized = mcp(
                port, client_token,
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert initialized["id"] == 1
            assert initialized["result"]["protocolVersion"] == "2025-06-18"
            assert initialized["result"]["serverInfo"]["name"] == "zhiji"
            assert initialized["result"]["capabilities"]["tools"] == {}
            listing = mcp(port, client_token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = listing["result"]["tools"]
            assert [tool["name"] for tool in tools] == ["zhiji_query"]
            assert tools[0]["annotations"] == {"readOnlyHint": True}
            called = mcp(
                port, client_token,
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "zhiji_query", "arguments": {"query": "", "limit": 10}}},
            )
            assert called["id"] == 3 and len(called["result"]["content"]) == 1
            content = json.loads(called["result"]["content"][0]["text"])
            assert content["total"] == 2
            assert {entry["id"] for entry in content["entries"]} == {first["id"], second["id"]}
            notification = mcp(
                port, client_token,
                {"jsonrpc": "2.0", "method": "notifications/initialized"}, expect=202,
            )
            assert notification is None
            unsupported = mcp(
                port, client_token, {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            )
            assert unsupported["error"]["code"] == -32601
            print("PASS MCP initialize, tools/list, tools/call, notification 202 and method errors", flush=True)

            edited = call(
                port, "PUT", f"/entries/{first['id']}",
                {"kind": "note", "title": "公开 甲（修订）", "body": PUBLIC_BODY + "修订\r\n",
                 "expected_version": first["version"]},
                token=TOKEN,
            )
            assert edited["version"] == first["version"] + 1
            result = open_query(port, client_token)
            assert result["total"] == 1 and result["entries"][0]["id"] == second["id"]
            stale = grant(
                port, {first["id"]: first["version"], second["id"]: second["version"]}, expect=409,
            )
            assert stale["detail"] == "ACCESS_SOURCE_CHANGED"
            regranted = grant(
                port, {first["id"]: edited["version"], second["id"]: second["version"]},
            )
            assert regranted["token"] != client_token
            assert open_query(port, client_token, expect=401)["detail"] == "unauthorized"
            result = open_query(port, regranted["token"])
            assert result["total"] == 2
            assert {entry["id"] for entry in result["entries"]} == {first["id"], second["id"]}
            print("PASS editing invalidates the granted version and regrant rotates the client token", flush=True)

            assert call(port, "POST", "/access/revoke", token=TOKEN) == {"enabled": False}
            assert call(port, "GET", "/access/status", token=TOKEN)["enabled"] is False
            assert open_query(port, regranted["token"], expect=401)["detail"] == "unauthorized"
            assert call(
                port, "POST", "/open/mcp",
                {"jsonrpc": "2.0", "id": 5, "method": "ping"},
                token=regranted["token"], expect=401,
            )["detail"] == "unauthorized"
            print("PASS revoke disables REST and MCP immediately", flush=True)

            restart_grant = grant(
                port, {first["id"]: edited["version"], second["id"]: second["version"]},
            )
            restart_token = restart_grant["token"]
            assert open_query(port, restart_token)["total"] == 2
        with backend(command, data) as port:
            assert call(port, "GET", "/access/status", token=TOKEN) == {
                "enabled": False, "client": "", "count": 0, "seconds": 0, "calls": 0,
            }
            assert open_query(port, restart_token, expect=401)["detail"] == "unauthorized"
            assert call(
                port, "POST", "/open/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                token=restart_token, expect=401,
            )["detail"] == "unauthorized"
            fresh = grant(
                port, {first["id"]: edited["version"], second["id"]: second["version"]},
            )
            assert fresh["token"] != restart_token
            assert open_query(port, fresh["token"])["total"] == 2
        print(f"PASS {label} restart invalidates prior grants while the workspace remains usable", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packaged", type=Path, help="Path to the onedir executable")
    args = parser.parse_args()
    source = Path(__file__).with_name("main.py")
    verify("source", [sys.executable, str(source)])
    if args.packaged is not None:
        verify("onedir", [str(args.packaged.resolve(strict=True))])
