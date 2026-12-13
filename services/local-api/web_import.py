"""Fetch a public web page and extract its title and readable text.

Only explicit HTTP(S) GET requests to globally routable unicast addresses are
allowed.  A pre-resolved address list is pinned into each connection, redirects
are re-validated one hop at a time, and TLS keeps the original host name for
SNI and certificate verification.  No cookies, browser credentials or proxy
configuration are used, and the raw HTML is returned unchanged so it can be
stored as the entry original.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from ipaddress import IPv4Address, IPv6Address
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

HTML_LIMIT = 5 * 1024 * 1024
MAX_REDIRECTS = 4
MAX_URL_LENGTH = 8192
TIMEOUT_SECONDS = 10.0
FETCH_TIMEOUT_SECONDS = 45.0
READ_SIZE = 64 * 1024
WEB_ORIGINAL_NAME = "web-page.html"
USER_AGENT = "ZHIJI/1.0"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ALLOWED_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_DOMAIN = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*")
BLOCKED_LABELS = frozenset({
    "invalid_url",
    "blocked_url",
    "network_failed",
    "redirect_failed",
    "unsupported_content",
    "file_too_large",
    "no_readable_content",
})

# Besides ipaddress's own global/private classification, reject networks that
# are documented as special-purpose or are IPv6 transition tunnels.
_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
        "::/128",
        "::1/128",
        "::ffff:0:0/96",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "100::/64",
        "2001::/32",
        "2001:10::/28",
        "2001:20::/28",
        "2001:db8::/32",
        "2002::/16",
        "3fff::/20",
        "5f00::/16",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)

__all__ = [
    "BLOCKED_LABELS",
    "HTML_LIMIT",
    "MAX_REDIRECTS",
    "MAX_URL_LENGTH",
    "WEB_ORIGINAL_NAME",
    "WebDocument",
    "WebImportError",
    "fetch_web_document",
    "normalize_url",
]


class WebImportError(Exception):
    """A web import failure carrying only a stable, non-sensitive label."""

    def __init__(self, label: str) -> None:
        if label not in BLOCKED_LABELS:
            label = "network_failed"
        super().__init__(label)
        self.label = label


@dataclass(frozen=True)
class _Target:
    url: str
    scheme: str
    host: str
    port: int
    resource: str


@dataclass(frozen=True)
class WebDocument:
    source_url: str
    final_url: str
    html: bytes
    title: str
    text: str


def _invalid() -> WebImportError:
    return WebImportError("invalid_url")


def normalize_url(raw: str) -> _Target:
    """Validate and canonicalise a user supplied URL without its fragment."""

    if not isinstance(raw, str) or len(raw) > MAX_URL_LENGTH or not raw:
        raise _invalid()
    if any(ord(char) < 0x20 or ord(char) == 0x7F or char.isspace() for char in raw):
        raise _invalid()
    if "\\" in raw:
        raise _invalid()
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise _invalid() from None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise _invalid()
    if not parts.netloc or parts.hostname is None:
        raise _invalid()
    try:
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise _invalid() from None
    if not hostname or parts.username is not None or parts.password is not None:
        raise _invalid()
    default_port = 443 if scheme == "https" else 80
    if port is not None and port != default_port:
        raise _invalid()

    host = hostname.lower()
    while host.endswith("."):
        host = host[:-1]
    if not host:
        raise _invalid()
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise _invalid() from None
    if (
        not ascii_host
        or len(ascii_host) > 253
        or "%" in ascii_host
    ):
        raise _invalid()
    if ":" in ascii_host:
        try:
            IPv6Address(ascii_host)
        except ValueError:
            raise _invalid() from None
    elif parts.netloc.startswith("[") or not _DOMAIN.fullmatch(ascii_host):
        raise _invalid()

    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&?/:@!$'()*+,;%-._~[]")
    netloc = f"[{ascii_host}]" if ":" in ascii_host else ascii_host
    url = urlunsplit((scheme, netloc, path, query, ""))
    if len(url) > MAX_URL_LENGTH:
        raise _invalid()
    resource = path + (f"?{query}" if query else "")
    return _Target(url=url, scheme=scheme, host=ascii_host, port=default_port, resource=resource)


def _is_public_unicast(address: IPv4Address | IPv6Address) -> bool:
    if (
        not address.is_global
        or address.is_multicast
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    ):
        return False
    return all(address not in network for network in _BLOCKED_NETWORKS)


def _resolve_public(target: _Target) -> list[tuple[int, tuple]]:
    """Resolve once and reject the whole host if any answer is not public."""

    try:
        answers = socket.getaddrinfo(
            target.host,
            target.port,
            0,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
        )
    except (OSError, UnicodeError):
        raise WebImportError("network_failed") from None
    if not answers:
        raise WebImportError("network_failed")
    checked: list[tuple[int, tuple]] = []
    seen: set[tuple[int, tuple]] = set()
    for family, _socktype, _protocol, _canonical, sockaddr in answers:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            raise WebImportError("blocked_url")
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            raise WebImportError("blocked_url") from None
        if not _is_public_unicast(address):
            raise WebImportError("blocked_url")
        entry = (family, sockaddr)
        if entry not in seen:
            seen.add(entry)
            checked.append(entry)
    if not checked:
        raise WebImportError("network_failed")
    return checked


def _connect_checked(addresses: list[tuple[int, tuple]], timeout: float) -> socket.socket:
    """Connect only to the already checked address and address family."""

    deadline = monotonic() + timeout
    for family, sockaddr in addresses:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        connection: socket.socket | None = None
        try:
            connection = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            connection.settimeout(remaining)
            connection.connect(sockaddr)
            return connection
        except OSError:
            if connection is not None:
                connection.close()
    raise WebImportError("network_failed")


class _PinnedHTTPConnection(HTTPConnection):
    def __init__(
        self, host: str, port: int, addresses: list[tuple[int, tuple]], timeout: float
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._addresses = addresses

    def connect(self) -> None:
        self.sock = _connect_checked(self._addresses, self.timeout)


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(
        self, host: str, port: int, addresses: list[tuple[int, tuple]], timeout: float
    ) -> None:
        super().__init__(
            host,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        self._addresses = addresses

    def connect(self) -> None:
        raw = _connect_checked(self._addresses, self.timeout)
        try:
            # self.host is the unmodified request host, so SNI and hostname
            # certificate checks still use the URL rather than the IP literal.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except (OSError, ValueError):
            raw.close()
            raise WebImportError("network_failed") from None


def _connection_for(
    target: _Target, addresses: list[tuple[int, tuple]]
):
    connection_type = (
        _PinnedHTTPSConnection if target.scheme == "https" else _PinnedHTTPConnection
    )
    return connection_type(target.host, target.port, addresses, TIMEOUT_SECONDS)


def _response_content_length(headers) -> int | None:
    value = headers.get("Content-Length")
    if value is None:
        return None
    try:
        length = int(value.strip())
    except (TypeError, ValueError):
        raise WebImportError("network_failed") from None
    if length < 0:
        raise WebImportError("network_failed")
    return length


def _fetch(start: _Target) -> tuple[_Target, bytes]:
    target = start
    redirects = 0
    deadline = monotonic() + FETCH_TIMEOUT_SECONDS
    while True:
        addresses = _resolve_public(target)
        if monotonic() >= deadline:
            raise WebImportError("network_failed")
        connection = None
        response = None
        try:
            connection = _connection_for(target, addresses)
            connection.request(
                "GET",
                target.resource,
                headers={
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                    "User-Agent": USER_AGENT,
                },
            )
            response = connection.getresponse()
            status = response.status
            headers = response.headers
            if status in REDIRECT_STATUSES:
                location = headers.get("Location")
                if not location:
                    raise WebImportError("redirect_failed")
                if redirects >= MAX_REDIRECTS:
                    raise WebImportError("redirect_failed")
                try:
                    next_target = normalize_url(urljoin(target.url, location))
                except (ValueError, WebImportError):
                    raise WebImportError("redirect_failed") from None
                if target.scheme == "https" and next_target.scheme != "https":
                    raise WebImportError("redirect_failed")
                target = next_target
                redirects += 1
                continue
            if status < 200 or status >= 300:
                raise WebImportError("network_failed")
            if status in {204, 205}:
                raise WebImportError("no_readable_content")
            if headers.get_content_type() not in ALLOWED_CONTENT_TYPES:
                raise WebImportError("unsupported_content")
            encoding = (headers.get("Content-Encoding") or "").strip().lower()
            if encoding not in {"", "identity"}:
                raise WebImportError("unsupported_content")
            length = _response_content_length(headers)
            if length is not None and length > HTML_LIMIT:
                raise WebImportError("file_too_large")
            html = bytearray()
            while len(html) <= HTML_LIMIT:
                if monotonic() >= deadline:
                    raise WebImportError("network_failed")
                block = response.read1(min(READ_SIZE, HTML_LIMIT + 1 - len(html)))
                if not block:
                    break
                html.extend(block)
            if len(html) > HTML_LIMIT:
                raise WebImportError("file_too_large")
            if length is not None and not response.chunked and len(html) != length:
                raise WebImportError("network_failed")
            if not html:
                raise WebImportError("no_readable_content")
            return target, bytes(html)
        except WebImportError:
            raise
        except (OSError, HTTPException, ValueError, UnicodeError):
            raise WebImportError("network_failed") from None
        finally:
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()


def _extract(html: bytes, url: str) -> tuple[str, str]:
    """Use Trafilatura's parser only; it never performs network requests here."""

    from trafilatura import bare_extraction

    try:
        document = bare_extraction(
            html,
            url=url,
            with_metadata=True,
            include_comments=False,
            prune_xpath="//nav | //footer | //aside",
        )
    except Exception:
        raise WebImportError("no_readable_content") from None
    if document is None:
        raise WebImportError("no_readable_content")
    title = (getattr(document, "title", "") or "").strip()
    text = (getattr(document, "text", "") or "").strip()
    if not text:
        raise WebImportError("no_readable_content")
    return title, text


def fetch_web_document(raw_url: str) -> WebDocument:
    target = normalize_url(raw_url)
    final_target, html = _fetch(target)
    title, text = _extract(html, final_target.url)
    return WebDocument(
        source_url=target.url,
        final_url=final_target.url,
        html=html,
        title=title,
        text=text,
    )
