"""Connect a device through browser approval without copying credentials.

The device generates the credential and sends only its hash until polling. The
browser sees a short comparison code, never the credential. Redirects and changes
of service origin are rejected before anything is persisted.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import socket
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from .http_transport import STORE_REMOTE_PATH_RE, https_request
from .recipient_keys import RecipientKeyError, fetch_recipient
from .remote_access import RemoteBindingError
from .remote_credentials import save_credential


def _service_origin(service: str) -> str:
    try:
        parsed = urlsplit(service)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
            and not any(c.isspace() for c in service)
            and parsed.port != 0
            and "?" not in service
            and "#" not in service
        )
    except ValueError:
        valid = False
    if not valid:
        raise RemoteBindingError("A service HTTPS origin is required.")
    return f"https://{parsed.netloc}"


def _request(origin: str, path: str, body: dict) -> tuple[int, dict]:
    try:
        status, value = https_request(
            origin,
            "POST",
            path,
            timeout=10,
            body=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Connection": "close",
            },
            expected_statuses=(200, 201, 202),
            max_bytes=8192,
        )
        if type(value) is not dict:
            raise ValueError()
        return status, value
    except Exception:
        raise RemoteBindingError(
            "Device connection failed. Check the service and run bind again."
        ) from None


def _device_name() -> str:
    """Return a display name the service accepts: printable, at most 64 characters."""
    try:
        raw = socket.gethostname()
    except OSError:
        raw = ""
    cleaned = "".join(ch for ch in raw if ch.isprintable()).strip()[:64]
    return cleaned or "Device"


def pair_device(service: str, *, home: Path, workspace: Path) -> tuple[str, str]:
    origin = _service_origin(service)
    secret = secrets.token_hex(32)
    challenge = hashlib.sha256(secret.encode()).hexdigest()
    status, started = _request(
        origin, "/v1/sync/pair", {"challenge": challenge, "name": _device_name()}
    )
    request = started.get("request")
    if (
        status != 201
        or type(request) is not str
        or re.fullmatch(r"[0-9a-f]{64}", request) is None
        or started.get("verification_uri")
        != origin + "/sync/connect?request=" + request
        or started.get("code") != request[:8]
        or type(started.get("expires_in")) is not int
        or not 1 <= started["expires_in"] <= 300
    ):
        raise RemoteBindingError("Invalid device connection response.")
    print(f"Open {started['verification_uri']}")
    print(f"Check code: {request[:4]}-{request[4:8]}. Approve only your own device.")
    try:
        webbrowser.open(started["verification_uri"])
    except webbrowser.Error:
        pass
    deadline = time.monotonic() + started["expires_in"]
    while time.monotonic() < deadline:
        time.sleep(2)
        status, result = _request(
            origin,
            "/v1/sync/poll",
            {
                "request": request,
                "secret": secret,
            },
        )
        if status == 202 and result == {"status": "pending"}:
            continue
        endpoint = result.get("endpoint")
        if (
            status != 200
            or type(endpoint) is not str
            or re.fullmatch(
                re.escape(origin) + STORE_REMOTE_PATH_RE.pattern,
                endpoint,
            )
            is None
            or type(result.get("account_id")) is not str
            or not result["account_id"]
        ):
            raise RemoteBindingError("Invalid device connection response.")
        # Browser approval establishes trust in this origin, not resource access.
        # Verify its public identity before publishing any device credentials.
        try:
            fetch_recipient(workspace, home, origin=origin)
        except RecipientKeyError as exc:
            raise RemoteBindingError(
                f"Service identity verification failed: {exc}"
            ) from None
        key = "AIKITO_REMOTE_DEVICE_" + challenge[:24].upper()
        save_credential(key, secret, home=home)
        return endpoint, key
    raise RemoteBindingError("Device connection expired. Run bind again.")
