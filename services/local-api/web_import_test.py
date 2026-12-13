"""Verify public web import protections, extraction, privacy and storage."""

from __future__ import annotations

from contextlib import contextmanager
from email.message import Message
from hashlib import sha256
import socket
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

import web_import
from entries import open_workspace
from main import create_app
from vault_files import decrypt_original

TOKEN = "web-import-test-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
PUBLIC = "93.184.216.34"

ARTICLE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Example Article</title></head>
<body><nav>menu</nav><article>
<h1>Example Article</h1>
<p>This is a synthetic web article.</p>
<p>Unique marker zebraunicorn-2026.</p>
</article><footer>end</footer></body></html>""".encode("utf-8")

OTHER_ARTICLE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Second Article</title></head>
<body><article><h1>Second Article</h1>
<p>triggerfailuremarker for the database transaction test.</p>
</article></body></html>""".encode("utf-8")

TRASH_ARTICLE = """<!doctype html>
<html><head><meta charset="utf-8"></head>
<body><article><h1>Trash Article</h1>
<p>trashwebmarker should return to the trash when imported again.</p>
</article></body></html>""".encode("utf-8")

VAULT_ALPHA = """<!doctype html>
<html><head><meta charset="utf-8"></head>
<body><article><h1>Vault Alpha</h1>
<p>vaultpagealpha must never be written as plaintext.</p>
</article></body></html>""".encode("utf-8")

VAULT_BETA = """<!doctype html>
<html><head><meta charset="utf-8"></head>
<body><article><h1>Vault Beta</h1>
<p>vaultpagebeta is encrypted inside the original envelope.</p>
</article></body></html>""".encode("utf-8")


@contextmanager
def patched(target, name, value):
    previous = getattr(target, name)
    setattr(target, name, value)
    try:
        yield
    finally:
        setattr(target, name, previous)


@contextmanager
def client_for(data_dir: Path):
    workspace = open_workspace(data_dir)
    app = create_app(TOKEN.encode(), workspace)
    with TestClient(app) as client:
        yield client


def message(**headers: str) -> Message:
    result = Message()
    for name, value in headers.items():
        result[name.replace("_", "-")] = value
    return result


class FakeResponse:
    def __init__(self, status: int, headers: Message, body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body
        self.chunked = False

    def read1(self, amount: int) -> bytes:
        data, self.body = self.body[:amount], self.body[amount:]
        return data

    def close(self) -> None:
        pass


class FakeConnection:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.requests: list[tuple[str, str]] = []
        self.closed = False

    def request(self, method: str, resource: str, headers=None) -> None:
        self.requests.append((method, resource))

    def getresponse(self) -> FakeResponse:
        return self.response

    def close(self) -> None:
        self.closed = True


def html_response(body: bytes, **headers: str) -> FakeResponse:
    values = {"Content_Type": "text/html; charset=utf-8", **headers}
    return FakeResponse(200, message(**values), body)


def redirect_response(location: str, status: int = 302) -> FakeResponse:
    return FakeResponse(status, message(Location=location), b"")


def fake_fetch(target):
    return web_import.normalize_url("https://example.com/final"), ARTICLE


def resolved(ip: str, host: str = "example.com", port: int = 443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))]


def check_urls() -> None:
    target = web_import.normalize_url(
        "HTTPS://Example.COM:443/a/b?x=1#fragment"
    )
    assert target.url == "https://example.com/a/b?x=1", target.url
    assert target.host == "example.com" and target.port == 443
    assert web_import.normalize_url("http://example.com").url == "http://example.com/"
    for bad in (
        "ftp://example.com/file",
        "http://user:password@example.com/",
        "http://example.com:8080/",
        "http://example.com\\path",
        "http://example.com/\nnext",
        "http://example.com/\x00",
        "",
    ):
        try:
            web_import.normalize_url(bad)
        except web_import.WebImportError as error:
            assert error.label == "invalid_url", (bad, error.label)
        else:
            raise AssertionError(f"accepted invalid URL: {bad!r}")


def check_dns_protection() -> None:
    def resolve(ip: str):
        with patched(
            web_import.socket,
            "getaddrinfo",
            lambda host, port, *args: resolved(ip, host, port),
        ):
            return web_import._resolve_public(
                web_import.normalize_url("https://example.com/")
            )

    assert resolve(PUBLIC)
    for ip in (
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "224.0.0.1",
        "::1",
        "2001::1",
        "2002::1",
        "::ffff:10.0.0.1",
        "2001:db8::1",
    ):
        try:
            resolve(ip)
        except web_import.WebImportError as error:
            assert error.label == "blocked_url", (ip, error.label)
        else:
            raise AssertionError(f"accepted non-public address: {ip}")

    def mixed(host, port, *args):
        return resolved(PUBLIC, host, port) + resolved("10.0.0.1", host, port)

    with patched(web_import.socket, "getaddrinfo", mixed):
        try:
            web_import._resolve_public(
                web_import.normalize_url("https://example.com/")
            )
        except web_import.WebImportError as error:
            assert error.label == "blocked_url"
        else:
            raise AssertionError("accepted a mixed public/private DNS answer")

    def no_connect(*args):
        raise AssertionError("a blocked address reached the socket layer")

    with (
        patched(web_import.socket, "getaddrinfo", lambda host, port, *args: resolved("127.0.0.1", host, port)),
        patched(web_import, "_connect_checked", no_connect),
    ):
        try:
            web_import.fetch_web_document("http://localhost/")
        except web_import.WebImportError as error:
            assert error.label == "blocked_url"
        else:
            raise AssertionError("private fetch unexpectedly succeeded")


def fetch_with(responses: dict[str, FakeResponse], start: str, ip: str = PUBLIC):
    connections: list[FakeConnection] = []

    def connection_for(target, addresses):
        response = responses[target.url]
        connection = FakeConnection(response)
        connections.append(connection)
        return connection

    with (
        patched(
            web_import.socket,
            "getaddrinfo",
            lambda host, port, *args: resolved(ip, host, port),
        ),
        patched(web_import, "_connection_for", connection_for),
    ):
        result = web_import._fetch(web_import.normalize_url(start))
    return result, connections


def check_redirects_and_limits() -> None:
    start = "https://example.com/a"
    responses = {
        "https://example.com/a": redirect_response("/b", 301),
        "https://example.com/b": html_response(ARTICLE),
    }
    (target, body), connections = fetch_with(responses, start)
    assert target.url == "https://example.com/b" and body == ARTICLE
    assert all(connection.closed for connection in connections)
    assert connections[0].requests == [("GET", "/a")]

    responses = {f"https://example.com/r{index}": redirect_response(f"/r{index + 1}") for index in range(5)}
    responses["https://example.com/r4"] = html_response(ARTICLE)
    (target, body), _ = fetch_with(responses, "https://example.com/r0")
    assert target.url == "https://example.com/r4" and body == ARTICLE

    responses = {f"https://example.com/r{index}": redirect_response(f"/r{index + 1}") for index in range(6)}
    try:
        fetch_with(responses, "https://example.com/r0")
    except web_import.WebImportError as error:
        assert error.label == "redirect_failed"
    else:
        raise AssertionError("followed more than four redirects")

    responses = {
        "https://example.com/a": redirect_response("http://example.com/down"),
    }
    try:
        fetch_with(responses, start)
    except web_import.WebImportError as error:
        assert error.label == "redirect_failed"
    else:
        raise AssertionError("accepted an HTTPS downgrade")

    def dns(host, port, *args):
        return resolved("127.0.0.1" if host == "127.0.0.1" else PUBLIC, host, port)

    with (
        patched(web_import.socket, "getaddrinfo", dns),
        patched(
            web_import,
            "_connection_for",
            lambda target, addresses: FakeConnection(
                redirect_response("http://127.0.0.1/private")
            ),
        ),
    ):
        try:
            web_import._fetch(
                web_import.normalize_url("http://example.com/a")
            )
        except web_import.WebImportError as error:
            assert error.label == "blocked_url"
        else:
            raise AssertionError("followed a redirect to a private address")

    for response, label in (
        (html_response(ARTICLE, Content_Length=str(web_import.HTML_LIMIT + 1)), "file_too_large"),
        (html_response(ARTICLE, Content_Length=str(len(ARTICLE) + 1)), "network_failed"),
        (html_response(b"x" * (web_import.HTML_LIMIT + 1)), "file_too_large"),
        (html_response(ARTICLE, Content_Encoding="gzip"), "unsupported_content"),
        (html_response(ARTICLE, Content_Type="application/json"), "unsupported_content"),
        (FakeResponse(404, message(Content_Type="text/html"), b"missing"), "network_failed"),
        (FakeResponse(204, message(), b""), "no_readable_content"),
        (html_response(b""), "no_readable_content"),
    ):
        try:
            fetch_with({start: response}, start)
        except web_import.WebImportError as error:
            assert error.label == label, (label, error.label)
        else:
            raise AssertionError(f"accepted response that should be {label}")


def check_extraction() -> None:
    title, text = web_import._extract(ARTICLE, "https://example.com/a")
    assert title == "Example Article", title
    assert "zebraunicorn-2026" in text and "synthetic web article" in text
    for html in (
        b"<html><body><script>var x = 1;</script></body></html>",
        b"<html><head></head><body></body></html>",
        b"",
    ):
        try:
            web_import._extract(html, "https://example.com/a")
        except web_import.WebImportError as error:
            assert error.label == "no_readable_content"
        else:
            raise AssertionError("extracted text from empty content")


def post_web(client, url: str, expect: int = 200):
    response = client.post("/imports/web", json={"url": url}, headers=HEADERS)
    assert response.status_code == expect, response.text
    return response.json()


def check_api(data: Path) -> None:
    with client_for(data) as client:
        unauthorized = client.post("/imports/web", json={"url": "https://example.com/"})
        assert unauthorized.status_code == 401

        outcome = post_web(client, "http://user:password@example.com/")
        assert outcome["status"] == "failed" and outcome["detail"] == "invalid_url"

        with patched(
            web_import.socket,
            "getaddrinfo",
            lambda host, port, *args: resolved("127.0.0.1", host, port),
        ):
            blocked = post_web(client, "https://example.com/private")
        assert blocked["status"] == "failed" and blocked["detail"] == "blocked_url"
        assert client.get("/entries", headers=HEADERS).json() == []

        with patched(web_import, "_fetch", fake_fetch):
            imported = post_web(client, "https://example.com/article#ignored")
        assert imported["status"] == "imported" and imported["id"]
        assert imported["name"] == web_import.WEB_ORIGINAL_NAME
        entry = client.get(f"/entries/{imported['id']}", headers=HEADERS).json()
        assert entry["private"] is True and entry["privacy_level"] == "private"
        assert "来源网址：https://example.com/article\n" in entry["body"]
        assert "最终网址：https://example.com/final\n" in entry["body"]
        assert "zebraunicorn-2026" in entry["body"]
        assert "#ignored" not in entry["body"]

        originals = client.get(
            f"/entries/{imported['id']}/attachments", headers=HEADERS
        ).json()
        assert len(originals) == 1
        original = originals[0]
        digest = sha256(ARTICLE).hexdigest()
        assert original["name"] == web_import.WEB_ORIGINAL_NAME
        assert original["media_type"] == "text/html"
        assert original["sha256"] == digest and original["byte_size"] == len(ARTICLE)
        stored = data / "originals" / digest[:2] / digest
        assert stored.read_bytes() == ARTICLE

        found = client.post(
            "/search", json={"q": "zebraunicorn-2026"}, headers=HEADERS
        ).json()
        assert found["results"][0]["id"] == imported["id"]

        with patched(web_import, "_fetch", fake_fetch):
            duplicate = post_web(client, "https://example.com/article")
        assert duplicate["status"] == "duplicate"
        assert duplicate["id"] == imported["id"]
        assert len(list((data / "originals").glob("*/*"))) == 1

        database = data / "zhiji.sqlite3"
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                "CREATE TRIGGER web_import_failure BEFORE INSERT ON entries "
                "WHEN NEW.body LIKE '%triggerfailuremarker%' "
                "BEGIN SELECT RAISE(ABORT, 'test'); END"
            )
            connection.commit()
            with patched(
                web_import,
                "_fetch",
                lambda target: (
                    web_import.normalize_url("https://example.com/transaction"),
                    OTHER_ARTICLE,
                ),
            ):
                failed = post_web(client, "https://example.com/transaction")
            assert failed["status"] == "failed"
            assert failed["detail"] == "transaction_failed"
            assert all(
                "triggerfailuremarker" not in item["body"]
                for item in client.get(
                    "/entries?summary=false", headers=HEADERS
                ).json()
            )
            assert list((data / "staging").iterdir()) == []
        finally:
            connection.execute("DROP TRIGGER IF EXISTS web_import_failure")
            connection.commit()
            connection.close()

        with patched(
            web_import,
            "_fetch",
            lambda target: (
                web_import.normalize_url("https://example.com/trash"),
                TRASH_ARTICLE,
            ),
        ):
            trash_import = post_web(client, "https://example.com/trash")
        trashed = client.post(
            f"/entries/{trash_import['id']}/trash",
            json={"expected_version": trash_import["version"]},
            headers=HEADERS,
        ).json()
        assert trashed["deleted_at"]
        with patched(
            web_import,
            "_fetch",
            lambda target: (
                web_import.normalize_url("https://example.com/trash"),
                TRASH_ARTICLE,
            ),
        ):
            again = post_web(client, "https://example.com/trash")
        assert again["status"] == "restore_needed" and again["id"] == trash_import["id"]

        assert client.get("/entries", headers=HEADERS).json()
        assert client.get("/entries?deleted=true", headers=HEADERS).json()


def check_vault(root: Path) -> None:
    plain = root / "vault-source"
    with client_for(plain) as client:
        with patched(
            web_import,
            "_fetch",
            lambda target: (
                web_import.normalize_url("https://example.com/alpha"),
                VAULT_ALPHA,
            ),
        ):
            imported = post_web(client, "https://example.com/alpha")
        originals = client.get(
            f"/entries/{imported['id']}/attachments", headers=HEADERS
        ).json()
        digest = originals[0]["sha256"]
        encrypted = client.post(
            "/backups/encrypt-library", json={"parent": str(root)}, headers=HEADERS
        )
        assert encrypted.status_code == 200, encrypted.text
        vault_path = Path(encrypted.json()["path"])

    for path in vault_path.rglob("*"):
        if path.is_file():
            assert b"vaultpagealpha" not in path.read_bytes(), path
    assert (vault_path / "originals" / digest[:2] / digest).exists()

    with client_for(vault_path) as client:
        with patched(
            web_import,
            "_fetch",
            lambda target: (
                web_import.normalize_url("https://example.com/beta"),
                VAULT_BETA,
            ),
        ):
            beta = post_web(client, "https://example.com/beta")
        assert beta["status"] == "imported"
        entry = client.get(f"/entries/{beta['id']}", headers=HEADERS).json()
        assert entry["private"] is True and "vaultpagebeta" in entry["body"]
        beta_originals = client.get(
            f"/entries/{beta['id']}/attachments", headers=HEADERS
        ).json()
        assert len(beta_originals) == 1
        beta_digest = beta_originals[0]["sha256"]
        assert beta_originals[0]["sha256"] == sha256(VAULT_BETA).hexdigest()
        encrypted_path = vault_path / "originals" / beta_digest[:2] / beta_digest
        assert encrypted_path.read_bytes().startswith(b"ZHIJI-ORIGINAL\x01")
        assert b"vaultpagebeta" not in encrypted_path.read_bytes()

        with patched(
            web_import,
            "_fetch",
            lambda target: (
                web_import.normalize_url("https://example.com/beta"),
                VAULT_BETA,
            ),
        ):
            duplicate = post_web(client, "https://example.com/beta")
        assert duplicate["status"] == "duplicate" and duplicate["id"] == beta["id"]

    assert list((vault_path / "staging").iterdir()) == []
    for path in vault_path.rglob("*"):
        if path.is_file():
            assert b"vaultpagebeta" not in path.read_bytes(), path
    workspace = open_workspace(vault_path)
    assert workspace.vault is not None
    assert (
        decrypt_original(
            workspace.vault.key,
            encrypted_path,
            sha256(VAULT_BETA).hexdigest(),
            len(VAULT_BETA),
        )
        == VAULT_BETA
    )

    with client_for(vault_path) as client:
        entry = client.get(f"/entries/{beta['id']}", headers=HEADERS).json()
        assert entry["private"] is True and "vaultpagebeta" in entry["body"]


def verify(root: Path) -> None:
    check_urls()
    check_dns_protection()
    check_redirects_and_limits()
    check_extraction()
    normal = root / "normal-library"
    check_api(normal)
    check_vault(root)
    print("PASS web URL/DNS protection, redirects, extraction, private import, dedupe, trash and vault")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-web-import-") as directory:
        verify(Path(directory))
    sys.exit(0)
