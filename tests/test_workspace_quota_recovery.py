"""Quota rejection is a definite failure: no stuck pending record, and deleting content unblocks sync."""

from __future__ import annotations

import pytest

from aikito.remote_cli import _explain_remote_error
from aikito.workspace.pending_commit import PendingCommitStore
from aikito.workspace.reconcile import WorkspaceReconcileError, run_reconciliation
from aikito.workspace.remote import FilesystemRemote
from aikito.workspace.remote_store import QuotaExceeded
from workspace_reconcile_smoke import _workspace

LIMIT = 1024


class QuotaLimitedRemote(FilesystemRemote):
    """Rejects any publication that would store a resource above LIMIT bytes."""

    def commit(self, request):
        if any(m.after is not None and m.after.size > LIMIT for m in request.mutations):
            raise QuotaExceeded("Storage quota exceeded")
        return super().commit(request)


def _expect_quota_rejection(local, remote, home):
    with pytest.raises(WorkspaceReconcileError) as rejection:
        run_reconciliation(local, remote, home, dry_run=False)
    assert isinstance(rejection.value.__cause__, QuotaExceeded)
    # The user-facing explanation must name the quota, not a generic failure.
    assert "plan limit" in _explain_remote_error(rejection.value)


def test_quota_rejection_then_deleting_content_syncs(tmp_path):
    local = _workspace(tmp_path / "local")
    center = FilesystemRemote.create(tmp_path / "center")
    home = tmp_path / "home"
    run_reconciliation(local, center, home, dry_run=False)
    remote = QuotaLimitedRemote(center.root)
    big = local / "memory/notes/big.md"
    big.write_bytes(b"x" * (LIMIT * 2))

    _expect_quota_rejection(local, remote, home)
    assert PendingCommitStore(local, home).load() is None

    # Still over quota: the next attempt is a fresh rejection, not a replay loop.
    _expect_quota_rejection(local, remote, home)
    assert PendingCommitStore(local, home).load() is None

    big.unlink()
    run_reconciliation(local, remote, home, dry_run=False)
    assert not (center.root / "memory/notes/big.md").exists()
    assert PendingCommitStore(local, home).load() is None
