"""Tests for automatic Git commits of remote-applied reconciliation changes."""

from __future__ import annotations

import subprocess
from pathlib import Path

from aikito.git_ops import auto_commit_synced_paths
from aikito.workspace.reconcile import run_reconciliation
from aikito.workspace.remote import FilesystemRemote
from workspace_store_setup import mutation, publish_batch


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Aikito Test")
    _git(repo, "config", "user.email", "test@aikito.local")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_auto_commit_preserves_unrelated_staged_and_unstaged_changes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "ws"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / ".git/info/exclude", "/inbox\n")
    _write(repo / "memory/notes/existing.md", "v1\n")
    _write(repo / "memory/notes/staged-other.md", "before\n")
    _git(repo, "add", "memory/notes/existing.md", "memory/notes/staged-other.md")
    _git(repo, "commit", "-q", "-m", "init")

    # User has unrelated staged and unstaged edits.
    _write(repo / "memory/notes/staged-other.md", "staged-by-user\n")
    _git(repo, "add", "memory/notes/staged-other.md")
    _write(repo / "memory/notes/unstaged-other.md", "wip\n")

    # Remote sync wrote a new note, modified an existing one, and wrote an ignored inbox file.
    _write(repo / "memory/notes/downloaded.md", "from remote\n")
    _write(repo / "memory/notes/existing.md", "v2\n")
    _write(repo / "inbox/note.md", "ignored\n")

    res = auto_commit_synced_paths(
        repo,
        [
            "memory/notes/downloaded.md",
            "memory/notes/existing.md",
            "inbox/note.md",
        ],
        revision=7,
    )
    assert res.status == "committed"
    assert res.commit_sha

    msg = _git(repo, "log", "-1", "--format=%B").stdout
    assert "sync: apply 2 remote changes" in msg
    assert "Aikito-Sync-Revision: 7" in msg

    committed_files = set(
        _git(repo, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
    )
    assert committed_files == {
        "memory/notes/downloaded.md",
        "memory/notes/existing.md",
    }

    # Unrelated staged & unstaged files remain untouched.
    status_lines = _git(repo, "status", "--porcelain").stdout.splitlines()
    assert "M  memory/notes/staged-other.md" in status_lines
    assert "?? memory/notes/unstaged-other.md" in status_lines


def test_auto_commit_skips_when_git_busy_or_missing(tmp_path: Path) -> None:
    non_git = tmp_path / "plain"
    non_git.mkdir()
    _write(non_git / "memory/notes/a.md", "x\n")
    assert (
        auto_commit_synced_paths(non_git, ["memory/notes/a.md"], revision=1).status
        == "skipped"
    )

    repo = tmp_path / "busy"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / "memory/notes/a.md", "x\n")
    _git(repo, "add", "memory/notes/a.md")
    _git(repo, "commit", "-q", "-m", "init")
    _write(repo / "memory/notes/a.md", "y\n")

    lock = repo / ".git/index.lock"
    lock.write_text("", encoding="utf-8")
    assert (
        auto_commit_synced_paths(repo, ["memory/notes/a.md"], revision=2).status
        == "skipped"
    )
    lock.unlink()

    rebase_dir = repo / ".git/rebase-merge"
    rebase_dir.mkdir()
    assert (
        auto_commit_synced_paths(repo, ["memory/notes/a.md"], revision=2).status
        == "skipped"
    )


def test_run_reconciliation_auto_commits_only_downloads(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    center = tmp_path / "center"
    remote = FilesystemRemote.create(center)
    publish_batch(remote, remote.read(), (mutation("remote-note", b"# Remote\n"),))

    local = tmp_path / "local"
    for directory in (
        "agents",
        "subagents",
        "mcps",
        "memory/notes",
        "projects",
        "skills",
        "global",
    ):
        (local / directory).mkdir(parents=True, exist_ok=True)
    (local / "layout.toml").write_text("version = 2\n", encoding="utf-8")
    (local / "skills.toml").write_text("skills = []\n", encoding="utf-8")
    _init_git_repo(local)
    _write(local / ".git/info/exclude", "/.local/\n")
    _write(local / "memory/notes/base-note.md", "# Base\n")
    _git(
        local,
        "add",
        "layout.toml",
        "skills.toml",
        "memory/notes/base-note.md",
    )
    _git(local, "commit", "-q", "-m", "init")

    # Local edit to be uploaded + unrelated staged file.
    _write(local / "memory/notes/local-upload.md", "# Local Upload\n")
    _write(local / "memory/notes/user-staged.md", "# Staged\n")
    _git(local, "add", "memory/notes/user-staged.md")

    plan = run_reconciliation(local, remote, home, dry_run=False)
    assert (local / "memory/notes/remote-note.md").read_text(
        encoding="utf-8"
    ) == "# Remote\n"
    assert plan.auto_commit_result is not None
    assert plan.auto_commit_result.status == "committed"

    committed_files = set(
        _git(local, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
    )
    assert committed_files == {"memory/notes/remote-note.md"}
    # Local upload was not auto-committed, and user's staged file stayed staged.
    status_lines = _git(local, "status", "--porcelain").stdout.splitlines()
    assert "A  memory/notes/user-staged.md" in status_lines
    assert "?? memory/notes/local-upload.md" in status_lines


def test_auto_commit_ignores_untracked_deleted_path_and_uses_literal_pathspecs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "ws"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / "memory/notes/init.md", "init\n")
    _git(repo, "add", "memory/notes/init.md")
    _git(repo, "commit", "-q", "-m", "init")

    # User has an unrelated file matching glob-like x[1].md.
    _write(repo / "memory/notes/x1.md", "user local\n")

    # Sync downloaded x[1].md and kept.md, and deleted gone.md which was never committed.
    _write(repo / "memory/notes/x[1].md", "remote literal\n")
    _write(repo / "memory/notes/kept.md", "remote kept\n")

    res = auto_commit_synced_paths(
        repo,
        [
            "memory/notes/gone.md",
            "memory/notes/x[1].md",
            "memory/notes/kept.md",
        ],
        revision=9,
    )
    assert res.status == "committed"

    committed_files = set(
        _git(repo, "show", "--name-only", "--format=", "HEAD").stdout.splitlines()
    )
    assert committed_files == {
        "memory/notes/x[1].md",
        "memory/notes/kept.md",
    }
    status_lines = _git(repo, "status", "--porcelain").stdout.splitlines()
    assert "?? memory/notes/x1.md" in status_lines
