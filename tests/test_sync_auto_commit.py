"""Tests for automatic Git commits of remote-applied reconciliation changes."""

from __future__ import annotations

import subprocess
from pathlib import Path

from workspace_store_setup import mutation, publish_batch

from aikito.git_ops import SyncedResourceChange, auto_commit_synced_paths
from aikito.workspace.reconcile import run_reconciliation
from aikito.workspace.remote import FilesystemRemote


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
    assert msg.startswith("sync(memory): 2 changes (+1 ~1)\n\n")
    assert "- A memory/notes/downloaded.md (+1/-0)" in msg
    assert "- M memory/notes/existing.md (+1/-1)" in msg
    assert "Aikito-Sync-Revision: 7" in msg
    assert "Aikito-Sync-Previous-Revision" not in msg
    assert "inbox/note.md" not in msg
    assert "staged-other.md" not in msg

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
    msg = _git(local, "log", "-1", "--format=%B").stdout
    assert msg.startswith("sync(memory): add remote-note\n\n")
    assert (
        "- A global-memory:notes/remote-note.md (memory/notes/remote-note.md, +1/-0)"
        in msg
    )
    assert "Aikito-Sync-Revision: 1" in msg
    assert "Aikito-Sync-Previous-Revision" not in msg

    # Subsequent remote update records previous revision trailer.
    snap = remote.read()
    publish_batch(
        remote,
        snap,
        (
            mutation(
                "remote-note",
                b"# Remote\nv2\n",
                before=snap.resources["global-memory:notes/remote-note.md"],
            ),
        ),
    )
    plan2 = run_reconciliation(local, remote, home, dry_run=False)
    assert plan2.auto_commit_result is not None
    assert plan2.auto_commit_result.status == "committed"
    msg2 = _git(local, "log", "-1", "--format=%B").stdout
    assert msg2.startswith("sync(memory): update remote-note\n\n")
    assert (
        "- M global-memory:notes/remote-note.md (memory/notes/remote-note.md, +1/-0)"
        in msg2
    )
    assert f"Aikito-Sync-Revision: {snap.revision + 1}" in msg2
    assert f"Aikito-Sync-Previous-Revision: {snap.revision}" in msg2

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


def test_auto_commit_formats_single_and_shared_semantic_resources(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "ws"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / "memory/notes/agent-proxy-safety-rules.md", "line1\nline2\n")
    _write(repo / "projects/aikito/agent.toml", 'name = "aikito"\nskills = []\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    # Single global memory update with backup_local marker.
    _write(
        repo / "memory/notes/agent-proxy-safety-rules.md",
        "line1\nline2-updated\nline3\n",
    )
    res1 = auto_commit_synced_paths(
        repo,
        ["memory/notes/agent-proxy-safety-rules.md"],
        revision=42,
        previous_revision=41,
        changes=(
            SyncedResourceChange(
                id="global-memory:notes/agent-proxy-safety-rules.md",
                action="UPDATE",
                path="memory/notes/agent-proxy-safety-rules.md",
                backup_local=True,
            ),
        ),
    )
    assert res1.status == "committed"
    msg1 = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg1.startswith("sync(memory): update agent-proxy-safety-rules\n\n")
    assert (
        "- M global-memory:notes/agent-proxy-safety-rules.md "
        "(memory/notes/agent-proxy-safety-rules.md, +2/-1) [backed up]"
    ) in msg1
    assert "Aikito-Sync-Revision: 42" in msg1
    assert "Aikito-Sync-Previous-Revision: 41" in msg1

    # Single logical resource inside a shared TOML file.
    _write(
        repo / "projects/aikito/agent.toml",
        'name = "aikito"\nskills = ["durable-memory"]\n',
    )
    res2 = auto_commit_synced_paths(
        repo,
        ["projects/aikito/agent.toml"],
        revision=43,
        previous_revision=42,
        changes=(
            SyncedResourceChange(
                id="project-skill:aikito/durable-memory",
                action="CREATE",
                path="projects/aikito/agent.toml",
            ),
        ),
    )
    assert res2.status == "committed"
    msg2 = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg2.startswith("sync(project/aikito): add skill durable-memory\n\n")
    assert (
        "- A project-skill:aikito/durable-memory (projects/aikito/agent.toml, +1/-1)"
    ) in msg2

    # Two logical resources sharing the same TOML file omit misleading per-entry line stats.
    _write(
        repo / "projects/aikito/agent.toml",
        'name = "aikito"\ndescription = "desc"\nskills = ["durable-memory", "git"]\n',
    )
    res3 = auto_commit_synced_paths(
        repo,
        ["projects/aikito/agent.toml"],
        revision=44,
        previous_revision=43,
        changes=(
            SyncedResourceChange(
                id="project-skill:aikito/git",
                action="CREATE",
                path="projects/aikito/agent.toml",
            ),
            SyncedResourceChange(
                id="project-field:aikito/description",
                action="UPDATE",
                path="projects/aikito/agent.toml",
            ),
        ),
    )
    assert res3.status == "committed"
    msg3 = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg3.startswith("sync(project): 2 changes (+1 ~1)\n\n")
    assert "- A project-skill:aikito/git (projects/aikito/agent.toml)\n" in msg3
    assert "- M project-field:aikito/description (projects/aikito/agent.toml)\n" in msg3


def test_auto_commit_summarizes_cross_kind_and_multifile_and_truncates(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "ws"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / "memory/notes/old.md", "gone1\ngone2\n")
    _write(repo / "config.toml", 'mode = "a"\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    # Cross-kind batch including a multi-file skill update and a deletion.
    (repo / "memory/notes/old.md").unlink()
    _write(repo / "memory/notes/new.md", "hello\n")
    _write(repo / "skills/demo/SKILL.md", "# Demo\n")
    _write(repo / "skills/demo/helper.py", "print(1)\nprint(2)\n")
    _write(repo / "config.toml", 'mode = "b"\n')
    res = auto_commit_synced_paths(
        repo,
        [
            "memory/notes/old.md",
            "memory/notes/new.md",
            "skills/demo",
            "config.toml",
        ],
        revision=51,
        previous_revision=46,
        changes=(
            SyncedResourceChange(
                id="global-memory:notes/old.md",
                action="DELETE",
                path="memory/notes/old.md",
            ),
            SyncedResourceChange(
                id="global-memory:notes/new.md",
                action="CREATE",
                path="memory/notes/new.md",
            ),
            SyncedResourceChange(
                id="skill:demo",
                action="CREATE",
                path="skills/demo",
            ),
            SyncedResourceChange(
                id="config:mode",
                action="UPDATE",
                path="config.toml",
            ),
        ),
    )
    assert res.status == "committed"
    msg = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg.startswith("sync: 4 changes (memory: 2, skill: 1, config: 1)\n\n")
    assert "- D global-memory:notes/old.md (memory/notes/old.md, +0/-2)" in msg
    assert "- A global-memory:notes/new.md (memory/notes/new.md, +1/-0)" in msg
    assert "- A skill:demo (skills/demo, 2 files, +3/-0)" in msg
    assert "- M config:mode (config.toml, +1/-1)" in msg
    assert "Aikito-Sync-Revision: 51" in msg
    assert "Aikito-Sync-Previous-Revision: 46" in msg

    # Large batch (> 20 items) truncates body and uses compact action counts in subject.
    paths: list[str] = []
    changes: list[SyncedResourceChange] = []
    for i in range(22):
        rel = f"memory/notes/note-{i:02d}.md"
        _write(repo / rel, f"body {i}\n")
        paths.append(rel)
        changes.append(
            SyncedResourceChange(
                id=f"global-memory:notes/note-{i:02d}.md",
                action="CREATE",
                path=rel,
            )
        )
    res_big = auto_commit_synced_paths(
        repo,
        paths,
        revision=75,
        previous_revision=51,
        changes=changes,
    )
    assert res_big.status == "committed"
    msg_big = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg_big.startswith("sync(memory): 22 changes (+22)\n\n")
    assert "- ... and 2 more changes" in msg_big
    assert "note-19.md" in msg_big
    assert "note-20.md" not in msg_big


def test_auto_commit_works_on_unborn_branch_and_binary_file(tmp_path: Path) -> None:
    repo = tmp_path / "unborn"
    repo.mkdir()
    _init_git_repo(repo)
    _write(repo / "memory/notes/first.md", "hello\nworld\n")
    res = auto_commit_synced_paths(
        repo,
        ["memory/notes/first.md"],
        revision=1,
        changes=(
            SyncedResourceChange(
                id="global-memory:notes/first.md",
                action="CREATE",
                path="memory/notes/first.md",
            ),
        ),
    )
    assert res.status == "committed"
    msg = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg.startswith("sync(memory): add first\n\n")
    assert "- A global-memory:notes/first.md (memory/notes/first.md" in msg
    assert "Aikito-Sync-Revision: 1" in msg
    assert "Aikito-Sync-Previous-Revision" not in msg

    binary = repo / "skills/demo/icon.bin"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"\x00\x01\x02\xff")
    res_bin = auto_commit_synced_paths(
        repo,
        ["skills/demo/icon.bin"],
        revision=2,
        previous_revision=1,
    )
    assert res_bin.status == "committed"
    msg_bin = _git(repo, "log", "-1", "--format=%B").stdout
    assert msg_bin.startswith("sync(skill): add demo\n\n")
    assert "- A skills/demo/icon.bin (binary)" in msg_bin
