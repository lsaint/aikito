"""One opaque POST per fresh connection, with bounded response reads.

Only proven connection failures report non-delivery. Once connected, failures
remain ordinary exceptions so the caller can preserve an uncertain commit.
Timeouts bound idle socket operations, not the total exchange duration.
"""

from __future__ import annotations

import errno
import http.client
import json
import math
import re
import socket
import ssl
from collections.abc import Callable
from typing import Any
from urllib.parse import SplitResult, urlsplit

from . import remote_limits
from .remote_transport import TransportNotDelivered, TransportRejected

_LOCAL_SOCKET_ERRORS = {
    errno.EMFILE,
    errno.ENFILE,
    errno.ENOBUFS,
    errno.ENOMEM,
    errno.EAFNOSUPPORT,
    errno.EPROTONOSUPPORT,
}


def validate_endpoint(url: str) -> SplitResult:
    """Validate endpoint syntax without including untrusted URL text in errors."""
    try:
        if not isinstance(url, str) or any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise ValueError("Invalid HTTP endpoint")
        endpoint = urlsplit(url)
        if (
            endpoint.scheme not in {"http", "https"}
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.fragment
        ):
            raise ValueError("Invalid HTTP endpoint")
        port = endpoint.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("Invalid HTTP endpoint port")
        path = endpoint.path or "/"
        if endpoint.query:
            path += "?" + endpoint.query
        path.encode("ascii")
    except (ValueError, UnicodeError):
        raise ValueError("Invalid HTTP endpoint") from None
    return endpoint


STORE_REMOTE_PATH_RE = re.compile(r"/v1/stores/([a-z0-9][a-z0-9_-]{0,62})/remote")


def parse_https_store_remote(url: str) -> tuple[SplitResult, str]:
    """Validate an HTTPS bound Store remote URL and return (endpoint, store_id)."""
    endpoint = validate_endpoint(url)
    match = STORE_REMOTE_PATH_RE.fullmatch(endpoint.path)
    if endpoint.scheme != "https" or endpoint.query or "?" in url or match is None:
        raise ValueError("Invalid bound HTTPS store endpoint")
    return endpoint, match[1]


def open_https_connection(
    endpoint: SplitResult,
    *,
    timeout: float,
    connection_cls: type[http.client.HTTPSConnection] | None = None,
) -> http.client.HTTPSConnection:
    """Open an HTTPSConnection with TLS defaults and debug logging disabled."""
    if not endpoint.hostname:
        raise ValueError("HTTPS endpoint is missing a hostname")
    factory = http.client.HTTPSConnection if connection_cls is None else connection_cls
    connection = factory(
        endpoint.hostname,
        endpoint.port or 443,
        timeout=timeout,
        context=ssl.create_default_context(),
    )
    connection.set_debuglevel(0)
    return connection


def read_bounded_response(
    response: http.client.HTTPResponse,
    *,
    max_bytes: int,
    allow_chunked: bool = True,
    expected_content_type: str | None = None,
    require_identity_encoding: bool = False,
    strip_header_tokens: bool = True,
    single_read: bool = False,
) -> bytes:
    """Read and frame-validate an HTTP response body up to *max_bytes*."""
    if expected_content_type is not None:
        content_types = response.headers.get_all("Content-Type", [])
        if len(content_types) != 1 or content_types[0] != expected_content_type:
            raise ValueError("Unsupported HTTP response content type")
    if require_identity_encoding:
        encodings = response.headers.get_all("Content-Encoding", [])
        if encodings and encodings != ["identity"]:
            raise ValueError("Unsupported HTTP response content encoding")

    lengths = response.headers.get_all("Content-Length", [])
    transfers = response.headers.get_all("Transfer-Encoding", [])
    if len(lengths) > 1 or (lengths and transfers):
        raise ValueError("Ambiguous HTTP response framing")
    if transfers:
        token = (
            transfers[0].strip().lower()
            if strip_header_tokens
            else transfers[0].lower()
        )
        if not allow_chunked or len(transfers) != 1 or token != "chunked":
            raise ValueError("Unsupported HTTP response transfer encoding")

    declared = None
    if lengths:
        value = lengths[0].strip() if strip_header_tokens else lengths[0]
        if not value.isascii() or not value.isdecimal():
            raise ValueError("Invalid HTTP response length")
        declared = int(value)
        if declared > max_bytes:
            raise ValueError("HTTP response exceeds the remote response size limit")

    if single_read:
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("HTTP response exceeds the remote response size limit")
        if declared is not None and len(raw) != declared:
            raise ValueError("Truncated HTTP response")
        return raw

    chunks = []
    size = 0
    while True:
        chunk = response.read(min(64 * 1024, max_bytes - size + 1))
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise ValueError("HTTP response exceeds the remote response size limit")
        chunks.append(chunk)
    if declared is not None and size != declared:
        raise ValueError("Truncated HTTP response")
    return b"".join(chunks)


def https_request(
    origin: str,
    method: str,
    path: str,
    *,
    timeout: float,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    expected_statuses: tuple[int, ...] = (200,),
    max_bytes: int,
    allow_chunked: bool = True,
    expected_content_type: str | None = None,
    require_identity_encoding: bool = False,
    strip_header_tokens: bool = True,
    decode_fn: Callable[[bytes], Any] = json.loads,
) -> tuple[int, Any]:
    """Execute one bounded HTTPS request and decode its response."""
    endpoint = validate_endpoint(origin)
    if endpoint.scheme != "https":
        raise ValueError("HTTPS endpoint required")
    connection = open_https_connection(endpoint, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        with connection.getresponse() as response:
            if response.status not in expected_statuses:
                raise ValueError(f"Unexpected HTTP status {response.status}")
            raw = read_bounded_response(
                response,
                max_bytes=max_bytes,
                allow_chunked=allow_chunked,
                expected_content_type=expected_content_type,
                require_identity_encoding=require_identity_encoding,
                strip_header_tokens=strip_header_tokens,
                single_read=True,
            )
            return response.status, decode_fn(raw)
    finally:
        connection.close()


class HTTPTransport:
    def __init__(
        self, url: str, *, timeout: float = 30.0, authorization: str | None = None
    ) -> None:
        endpoint = validate_endpoint(url)
        port = endpoint.port
        path = endpoint.path or "/"
        if endpoint.query:
            path += "?" + endpoint.query
        if authorization is not None and (
            type(authorization) is not str
            or not authorization
            or any(not 32 <= ord(char) <= 126 for char in authorization)
        ):
            raise ValueError("Invalid HTTP authorization header")
        self._authorization = authorization
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("HTTP timeout must be finite and positive")
        self._host = endpoint.hostname
        # An explicit default also prevents an unbracketed IPv6 host from being
        # interpreted as a host:port string by HTTPConnection.
        self._port = (
            port if port is not None else 443 if endpoint.scheme == "https" else 80
        )
        self._path = path
        self._secure = endpoint.scheme == "https"
        self._timeout = timeout

    def exchange(self, request: bytes) -> bytes:
        if type(request) is not bytes:
            raise TypeError("HTTP transport requires bytes")
        if len(request) > remote_limits.MAX_REMOTE_REQUEST_BYTES:
            raise ValueError("HTTP request exceeds the remote request size limit")
        if not self._host:
            raise ValueError("HTTP transport is missing a hostname")
        connection_type = (
            http.client.HTTPSConnection if self._secure else http.client.HTTPConnection
        )
        connection = connection_type(self._host, self._port, timeout=self._timeout)
        # Global http.client debug settings must not print authorization values.
        connection.set_debuglevel(0)
        try:
            try:
                # Call the base implementation so TCP establishment and TLS have
                # separate failure boundaries even for HTTPSConnection.
                http.client.HTTPConnection.connect(connection)
            except OSError as exc:
                # Ambiguous connection failures stay conservative.
                if isinstance(exc, (socket.gaierror, ConnectionRefusedError)) or (
                    exc.errno in _LOCAL_SOCKET_ERRORS
                ):
                    raise TransportNotDelivered(
                        "HTTP connection was not established"
                    ) from exc
                raise
            if self._secure:
                context = ssl.create_default_context()
                context.set_alpn_protocols(["http/1.1"])
                connection.sock = context.wrap_socket(
                    connection.sock, server_hostname=self._host
                )
            headers = {
                "Content-Type": "application/octet-stream",
                "Connection": "close",
            }
            if self._authorization is not None:
                headers["Authorization"] = self._authorization
            connection.request(
                "POST",
                self._path,
                body=request,
                headers=headers,
            )
            with connection.getresponse() as response:
                if response.status in (401, 403):
                    raise TransportRejected(response.status)
                if response.status != 200:
                    raise ValueError(
                        f"HTTP transport received status {response.status}"
                    )
                return self._read_response(response)
        finally:
            connection.close()

    @staticmethod
    def _read_response(response: http.client.HTTPResponse) -> bytes:
        return read_bounded_response(
            response,
            max_bytes=remote_limits.MAX_REMOTE_RESPONSE_BYTES,
            allow_chunked=True,
        )
