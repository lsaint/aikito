"""Public collection directory and device-authenticated approval transport."""

from __future__ import annotations

from .device_keys import DeviceKeyStore
from .encrypted_discovery import unlock_encrypted_snapshot
from .http_transport import https_request, parse_https_store_remote
from .recipient_keys import fetch_recipient
from .remote_binding import load_remote_binding
from .remote_client import BoundRemoteReader
from .remote_client import open_remote as _open_remote
from .remote_credentials import resolve_credential
from .remote_wire import _canonical
from .scoped_export import _collection


class AccessRequestError(ValueError):
    pass


def collections(workspace):
    result = ["global/instructions", "global/memory", "skills", "subagents", "inbox"]
    for config in sorted((workspace / "projects").glob("*/agent.toml")):
        if (
            config.is_file()
            and not config.is_symlink()
            and not config.parent.is_symlink()
        ):
            for kind in ("instructions", "memory"):
                identity = f"project/{config.parent.name}/{kind}"
                _collection(identity)
                result.append(identity)
    if len(result) > 512:
        raise AccessRequestError("Collection directory exceeds the supported limit")
    return result


def target(workspace):
    binding = load_remote_binding(workspace)
    if binding is None:
        raise AccessRequestError("Bind an encrypted Remote first")
    try:
        endpoint, store_id = parse_https_store_remote(binding.endpoint)
    except ValueError:
        raise AccessRequestError("A bound HTTPS Store is required") from None
    return binding, f"https://{endpoint.netloc}", store_id


def exchange(workspace, home, suffix, *, body=None, post=False):
    binding, origin, store = target(workspace)
    token = resolve_credential(binding.auth, None, home=home)
    raw = (b"" if post else None) if body is None else _canonical(body)
    if raw is not None and len(raw) > 65536:
        raise AccessRequestError("Approval request exceeds the supported limit")
    try:
        _, result = https_request(
            origin,
            "GET" if raw is None else "POST",
            f"/v1/stores/{store}/access/{suffix}",
            timeout=15,
            body=raw,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "Connection": "close",
                "Accept-Encoding": "identity",
            },
            expected_statuses=(200,),
            max_bytes=4 * 1024 * 1024,
            allow_chunked=True,
            expected_content_type="application/json",
            require_identity_encoding=True,
        )
        if type(result) is not dict:
            raise AccessRequestError("Invalid approval response")
        return result
    except AccessRequestError:
        raise
    except ValueError as exc:
        if "size limit" in str(exc):
            raise AccessRequestError(
                "Approval response exceeds the supported limit"
            ) from None
        raise AccessRequestError("Authorization service is unavailable") from None
    except Exception:  # noqa: BLE001 - Sanitize untrusted transport and provider errors.
        raise AccessRequestError("Authorization service is unavailable") from None


def publish_catalog(workspace, home):
    binding, origin, _ = target(workspace)
    fetch_recipient(workspace, home, origin=origin)
    reader = BoundRemoteReader(
        _open_remote(binding.endpoint, binding.auth, None, home=home), binding.sync_id
    )
    vault = unlock_encrypted_snapshot(
        reader, reader.read(), DeviceKeyStore(home=home, workspace=workspace)
    )
    return exchange(
        workspace,
        home,
        "catalog",
        body={
            "sync_id": binding.sync_id,
            "vault_id": vault.vault_id,
            "collections": collections(workspace),
        },
    )
