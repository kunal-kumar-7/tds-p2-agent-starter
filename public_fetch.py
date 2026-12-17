"""Bounded, read-only HTTP downloads for course data."""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit


_REDIRECTS = {301, 302, 303, 307, 308}
_TEXT_LIMIT = 200_000
_REQUEST_SECONDS = 45
_BLOCKED_TRANSITION_RANGES = tuple(map(ipaddress.ip_network, (
    "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16",
)))


def _public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if any(ip in network for network in _BLOCKED_TRANSITION_RANGES):
            return False
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def fetch_public(url: str, destination: Path, max_bytes: int) -> str:
    """Validate every hop and connect only to already-validated addresses."""
    expires = time.monotonic() + _REQUEST_SECONDS
    for _ in range(6):
        if len(url) > 8192 or re.search(r"[\x00-\x20\x7f\\]", url):
            raise ValueError("Invalid URL.")
        loc = urlsplit(url)
        if (loc.scheme not in {"http", "https"} or not loc.hostname
                or loc.username is not None or loc.password is not None
                or "%" in loc.hostname):
            raise ValueError("Only public HTTP(S) URLs without credentials are supported.")
        port = 443 if loc.scheme == "https" else 80
        if loc.port is not None and loc.port != port:
            raise ValueError("Use the standard HTTP(S) port.")
        host = loc.hostname.encode("idna").decode("ascii")
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses or any(not _public_address(info[4][0]) for info in addresses):
            raise ValueError("URL resolves to a non-public address.")

        def connect_pinned(_address, _timeout, _source_address):
            error = None
            for family, kind, proto, _, sockaddr in addresses:
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    with socket.socket(family, kind, proto) as sock:
                        sock.settimeout(min(8, remaining))
                        sock.connect(sockaddr)
                        return sock.dup()
                except OSError as exc:
                    error = exc
            raise OSError("Could not connect to a public address.") from error

        conn_cls = http.client.HTTPSConnection if loc.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=8)
        # Preserve the hostname in the HTTP request and TLS verification while pinning DNS.
        conn._create_connection = connect_pinned
        try:
            target = loc.path or "/"
            if loc.query:
                target += "?" + loc.query
            conn.request("GET", target, headers={
                "User-Agent": "TDS P2 course-data agent",
                "Accept-Encoding": "identity",
            })
            with conn.getresponse() as response:
                if response.status in _REDIRECTS and response.getheader("Location"):
                    url = urljoin(url, response.getheader("Location"))
                    continue
                ctype = response.getheader("Content-Type", "")
                head = f"HTTP {response.status} {ctype}\n"
                if response.length is not None and response.length > max_bytes:
                    raise ValueError("Response exceeds the download limit.")
                text = not response.getheader("Content-Encoding") and (
                    not ctype or any(t in ctype.lower()
                                     for t in ("text", "json", "xml", "javascript", "csv"))
                )
                name = Path(loc.path).name
                extension = Path(name).suffix
                if not re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", extension):
                    extension = ".bin"
                path = None
                retain = False
                try:
                    with tempfile.NamedTemporaryFile(dir=destination, prefix="fetched_",
                                                     suffix=extension, delete=False) as output:
                        path = Path(output.name)
                        size = 0
                        while True:
                            if time.monotonic() > expires:
                                raise TimeoutError("Download timed out.")
                            chunk = response.read1(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                raise ValueError("Response exceeds the download limit.")
                            output.write(chunk)
                    if text and size <= _TEXT_LIMIT:
                        return head + path.read_text(encoding="utf-8", errors="replace")
                    retain = True
                    return head + f"Saved {size} bytes to {path}"
                finally:
                    if path is not None and not retain:
                        path.unlink(missing_ok=True)
        finally:
            conn.close()
    raise ValueError("Too many HTTP redirects.")
