"""Low-level transport opener and pinned read-only client for remote stores.

Separated from remote_factory so encrypted discovery and encrypted sync can open
transports and read pinned snapshots without importing high-level binding logic.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path

from .http_transport import HTTPTransport
from .payload import ResourcePayload
from .remote_access import RemoteBindingMissing
from .remote_binding import (
    RemoteAuth,
    load_remote_binding,
    validate_binding_endpoint,
)
from .remote_credentials import resolve_credential
from .remote_store import RemoteSnapshot, RemoteStore, StoreIdentityMismatch
from .serialized_remote import SerializedRemoteStore


def open_remote(
    endpoint: str,
    auth: RemoteAuth,
    environ: Mapping[str, str] | None,
    *,
    home: Path | None = None,
) -> RemoteStore:
    """Open a serialized HTTP remote store using validated binding credentials."""
    validate_binding_endpoint(endpoint)
    token = resolve_credential(auth, environ, home=home)
    return SerializedRemoteStore(
        HTTPTransport(endpoint, authorization="Bearer " + token).exchange
    )


_open_remote = open_remote


class BoundRemoteReader:
    """Explicit inspection can read encrypted data but has no write capability."""

    def __init__(self, remote: RemoteStore, sync_id: str):
        self._remote, self._sync_id = remote, sync_id
        self._verified = False

    def read(self) -> RemoteSnapshot:
        self._verified = False
        snapshot = self._remote.read()
        if snapshot.sync_id != self._sync_id:
            raise StoreIdentityMismatch("Remote binding identity mismatch")
        self._verified = True
        return snapshot

    def fetch(
        self, expected: RemoteSnapshot, ids: Collection[str]
    ) -> Mapping[str, ResourcePayload]:
        if not self._verified:
            self.read()
        if expected.sync_id != self._sync_id:
            raise StoreIdentityMismatch("Remote binding identity mismatch")
        return self._remote.fetch(expected, ids)


def open_bound_reader(
    workspace: Path,
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> BoundRemoteReader:
    """Open a read-only pinned remote reader for an already bound workspace."""
    binding = load_remote_binding(workspace)
    if binding is None:
        raise RemoteBindingMissing("Remote binding is missing")
    return BoundRemoteReader(
        open_remote(binding.endpoint, binding.auth, environ, home=home),
        binding.sync_id,
    )
