"""Git operations, tracking detection, and info/exclude manipulation."""

from __future__ import annotations

import os
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


def is_git_repository(repo_path: Path) -> bool:
    """Return True if repo_path is inside a git working tree."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=5,
        )
        return result.returncode == 0 and result.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def get_git_repo_root(repo_dir: Path) -> Path | None:
    """Return the git repository top-level directory for repo_dir, or None if not git."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return Path(res.stdout.strip()).resolve()
        return None
    except (OSError, subprocess.SubprocessError):
        return None


DEFAULT_TRACKED_PATHSPECS = (
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/CLAUDE.md",
    ".agents/skills",
)


class GitRepoTracker:
    """Caches tracked files and directories for a git repository or checkout."""

    def __init__(
        self,
        repo_dir: Path,
        initial_pathspecs: Sequence[str] = DEFAULT_TRACKED_PATHSPECS,
    ):
        self.repo_dir = repo_dir.resolve()
        self.tracked_files: set[str] = set()
        self.tracked_dirs: set[str] = set()
        self.queried_pathspecs: set[str] = set()
        self.index_path: Path | None = self._get_index_path()
        self.index_mtime_ns: int | None = None
        self._load(initial_pathspecs)

    def _get_index_path(self) -> Path | None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        try:
            res = subprocess.run(
                ["git", "-C", str(self.repo_dir), "rev-parse", "--git-path", "index"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
                timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                p = Path(res.stdout.strip())
                if not p.is_absolute():
                    p = (self.repo_dir / p).resolve()
                return p
            return None
        except (OSError, subprocess.SubprocessError):
            return None

    def _load(self, pathspecs: Sequence[str]) -> None:
        clean_specs = [s.strip() for s in pathspecs if s.strip()]
        if not clean_specs:
            return

        if self.index_path and self.index_path.is_file():
            try:
                self.index_mtime_ns = self.index_path.stat().st_mtime_ns
            except OSError:
                self.index_mtime_ns = None
        else:
            self.index_mtime_ns = None

        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        try:
            res = subprocess.run(
                ["git", "-C", str(self.repo_dir), "ls-files", "--", *clean_specs],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
                timeout=5,
            )
            if res.returncode == 0:
                self.queried_pathspecs.update(clean_specs)
                for line in res.stdout.splitlines():
                    f = line.strip()
                    if f:
                        self.tracked_files.add(f)
                        parts = f.split("/")
                        for i in range(1, len(parts)):
                            self.tracked_dirs.add("/".join(parts[:i]))
        except (OSError, subprocess.SubprocessError):
            pass

    def _check_freshness(self) -> None:
        if self.index_path is None or not self.index_path.is_file():
            new_index = self._get_index_path()
            if new_index and new_index.is_file():
                self.index_path = new_index
                specs = list(self.queried_pathspecs) or list(DEFAULT_TRACKED_PATHSPECS)
                self.tracked_files.clear()
                self.tracked_dirs.clear()
                self.queried_pathspecs.clear()
                self._load(specs)
                return

        needs_reload = False
        if self.index_path and self.index_path.is_file():
            try:
                curr_mtime = self.index_path.stat().st_mtime_ns
                if curr_mtime != self.index_mtime_ns:
                    needs_reload = True
            except OSError:
                needs_reload = True
        elif self.index_mtime_ns is not None:
            needs_reload = True

        if needs_reload:
            specs = list(self.queried_pathspecs) or list(DEFAULT_TRACKED_PATHSPECS)
            self.tracked_files.clear()
            self.tracked_dirs.clear()
            self.queried_pathspecs.clear()
            self._load(specs)

    def is_tracked(self, path: Path) -> bool:
        self._check_freshness()
        if not path.is_absolute():
            path = self.repo_dir / path

        try:
            target_path = path.parent.resolve() / path.name
            rel = target_path.relative_to(self.repo_dir).as_posix()
        except (ValueError, OSError):
            try:
                rel = path.relative_to(self.repo_dir).as_posix()
            except ValueError:
                return False

        if rel == "." or not rel:
            return bool(self.tracked_files)

        covered = any(
            rel == spec
            or rel.startswith(spec.rstrip("/") + "/")
            or spec.startswith(rel.rstrip("/") + "/")
            for spec in self.queried_pathspecs
        )
        if not covered:
            self._load([rel])

        if path.is_dir() and not path.is_symlink():
            return rel in self.tracked_dirs
        return rel in self.tracked_files


_GIT_TRACKER_CACHE: dict[Path, GitRepoTracker] = {}


def get_git_repo_tracker(repo_dir: Path, *, fresh: bool = False) -> GitRepoTracker:
    root = repo_dir.resolve()
    if fresh or root not in _GIT_TRACKER_CACHE:
        _GIT_TRACKER_CACHE[root] = GitRepoTracker(root)
    return _GIT_TRACKER_CACHE[root]


def clear_git_tracker_cache() -> None:
    _GIT_TRACKER_CACHE.clear()


def is_git_tracked(
    path: Path,
    repo_root: Path | None = None,
    *,
    tracker: GitRepoTracker | None = None,
) -> bool:
    """Return True if path is tracked by git in the enclosing or provided repository."""
    if tracker is not None:
        return tracker.is_tracked(path)

    if repo_root is None:
        repo_root = get_git_repo_root(path if path.is_dir() else path.parent)
        if repo_root is None:
            return False
    else:
        repo_root = repo_root.resolve()

    tr = get_git_repo_tracker(repo_root)
    return tr.is_tracked(path)


def is_git_typechange(path: Path, repo_root: Path | None = None) -> bool:
    """Return True if path has typechange status ('T') in git working tree."""
    if repo_root is None:
        repo_root = get_git_repo_root(path if path.is_dir() else path.parent)
        if repo_root is None:
            return False
    else:
        repo_root = repo_root.resolve()

    if not path.is_absolute():
        path = repo_root / path

    try:
        target_path = path.parent.resolve() / path.name
        rel = target_path.relative_to(repo_root).as_posix()
    except (ValueError, OSError):
        try:
            rel = path.relative_to(repo_root).as_posix()
        except ValueError:
            return False

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain", "--", rel],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=5,
        )
        if result.returncode != 0 or not result.stdout:
            return False
        for line in result.stdout.splitlines():
            if len(line) >= 2 and "T" in line[:2]:
                return True
        return False
    except (OSError, subprocess.SubprocessError):
        return False


def get_git_exclude_pattern(repo_dir: Path, entry: str) -> str:
    """Return the normalized git info/exclude pattern with leading slash relative to repo root."""
    clean = entry.strip().rstrip("/")
    if not clean:
        return ""
    clean_rel = clean.lstrip("/")
    toplevel = get_git_repo_root(repo_dir)
    if toplevel is None:
        return f"/{clean_rel}"
    try:
        rel_dir = repo_dir.resolve().relative_to(toplevel).as_posix()
    except ValueError:
        rel_dir = ""
    if not rel_dir or rel_dir == ".":
        return f"/{clean_rel}"
    return f"/{rel_dir}/{clean_rel}"


def get_git_exclude_path(repo_dir: Path) -> Path | None:
    """Return the absolute path to info/exclude for repo_dir, or None if not git."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--git-path", "info/exclude"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=5,
        )
        if res.returncode != 0:
            return None
        out = res.stdout.strip()
        if not out:
            return None
        p = Path(out)
        if not p.is_absolute():
            p = (repo_dir / p).resolve()
        return p
    except (OSError, subprocess.SubprocessError):
        return None


def add_git_exclude_entries(repo_dir: Path, entries: Sequence[str]) -> bool:
    """Add entries to info/exclude idempotently.

    Entries should be relative to repo_dir. They are normalized with leading
    slash relative to the git repository top-level directory.
    """
    if not is_git_repository(repo_dir):
        return True

    exclude_path = get_git_exclude_path(repo_dir)
    if exclude_path is None:
        return False

    patterns = [get_git_exclude_pattern(repo_dir, e) for e in entries]
    clean_patterns = [p for p in patterns if p]
    if not clean_patterns:
        return True

    lines: list[str] = []
    if exclude_path.is_file():
        try:
            lines = exclude_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            return False

    existing = set(
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    )
    to_add = [
        p for p in clean_patterns if p not in existing and p.lstrip("/") not in existing
    ]
    if not to_add:
        return True

    lines.extend(to_add)
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        exclude_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def remove_git_exclude_entries(repo_dir: Path, entries: Sequence[str]) -> bool:
    """Remove matching entries from info/exclude."""
    if not is_git_repository(repo_dir):
        return True

    exclude_path = get_git_exclude_path(repo_dir)
    if exclude_path is None:
        return False
    if not exclude_path.is_file():
        return True

    to_remove = set()
    for e in entries:
        pat = get_git_exclude_pattern(repo_dir, e)
        if pat:
            to_remove.add(pat)
            to_remove.add(pat.lstrip("/"))
            to_remove.add(e.strip().rstrip("/"))

    if not to_remove:
        return True

    try:
        lines = exclude_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False

    new_lines = [line for line in lines if line.strip() not in to_remove]
    if len(new_lines) == len(lines):
        return True

    try:
        content = "\n".join(new_lines) + ("\n" if new_lines else "")
        exclude_path.write_text(content, encoding="utf-8")
        return True
    except OSError:
        return False


def check_git_exclude_entries(
    repo_dir: Path, entries: Sequence[str]
) -> dict[str, bool]:
    """Return a mapping of entry -> bool indicating if entry is in info/exclude."""
    exclude_path = get_git_exclude_path(repo_dir)
    res = {e: False for e in entries}
    if exclude_path is None or not exclude_path.is_file():
        return res
    try:
        lines = exclude_path.read_text(encoding="utf-8", errors="replace").splitlines()
        existing = set(
            line.strip()
            for line in lines
            if line.strip() and not line.strip().startswith("#")
        )
        for e in entries:
            pat = get_git_exclude_pattern(repo_dir, e)
            res[e] = bool(pat and (pat in existing or pat.lstrip("/") in existing))
        return res
    except OSError:
        return res


_IN_PROGRESS_GIT_FILES = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)
_IN_PROGRESS_GIT_DIRS = ("rebase-merge", "rebase-apply")


_MAX_SYNC_COMMIT_BODY_ENTRIES = 20
_ACTION_TO_GIT_STATUS = {"CREATE": "A", "UPDATE": "M", "DELETE": "D"}
_ACTION_VERB = {"A": "add", "M": "update", "D": "delete"}
_ACTION_SYMBOL = {"A": "+", "M": "~", "D": "-"}


@dataclass(frozen=True)
class SyncedResourceChange:
    """Semantic metadata for a remote-applied local resource change."""

    id: str
    action: str  # "CREATE", "UPDATE", "DELETE"
    path: str | None = None
    backup_local: bool = False


@dataclass(frozen=True)
class _SyncCommitEntry:
    id: str | None
    action: str  # "A", "M", "D"
    display_path: str
    file_count: int
    added: int | None
    deleted: int | None
    show_stats: bool
    is_binary: bool
    backup_local: bool


@dataclass(frozen=True)
class AutoCommitResult:
    """Outcome of automatically committing synced workspace paths."""

    status: str  # "committed", "noop", "skipped", "failed"
    commit_sha: str | None = None
    reason: str | None = None


def _git_clean_env(*, literal_pathspecs: bool = False) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if literal_pathspecs:
        env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def _run_git(
    repo_dir: Path,
    args: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    literal_pathspecs: bool = True,
    timeout: int = 10,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        input=input_bytes,
        capture_output=True,
        env=_git_clean_env(literal_pathspecs=literal_pathspecs),
        check=False,
        timeout=timeout,
    )


def _resolve_git_dir(git_root: Path) -> Path | None:
    try:
        res = _run_git(git_root, ("rev-parse", "--git-dir"))
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    raw = res.stdout.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else (git_root / path).resolve()


def _filter_gitignored(git_root: Path, rel_paths: Sequence[str]) -> list[str]:
    if not rel_paths:
        return []
    try:
        res = _run_git(
            git_root,
            ("check-ignore", "-z", "--stdin"),
            input_bytes=b"\0".join(p.encode("utf-8") for p in rel_paths) + b"\0",
            literal_pathspecs=False,
        )
    except (OSError, subprocess.SubprocessError):
        return list(rel_paths)
    if res.returncode not in (0, 1):
        return list(rel_paths)
    ignored = {
        item.decode("utf-8", errors="replace")
        for item in res.stdout.split(b"\0")
        if item
    }
    return [p for p in rel_paths if p not in ignored]


def _matches_pathspec(candidate: str, targets: Sequence[str]) -> bool:
    for target in targets:
        prefix = target.rstrip("/") + "/"
        if candidate == target or candidate.startswith(prefix):
            return True
    return False


def _filter_existing_or_tracked(git_root: Path, rel_paths: Sequence[str]) -> list[str]:
    missing = [p for p in rel_paths if not os.path.lexists(git_root / p)]
    if not missing:
        return list(rel_paths)
    try:
        res = _run_git(git_root, ("ls-files", "-z"))
    except (OSError, subprocess.SubprocessError):
        return list(rel_paths)
    if res.returncode != 0:
        return list(rel_paths)
    tracked = [
        item.decode("utf-8", errors="replace")
        for item in res.stdout.split(b"\0")
        if item
    ]
    tracked_set = set(tracked)
    kept: list[str] = []
    for p in rel_paths:
        if os.path.lexists(git_root / p) or p in tracked_set:
            kept.append(p)
            continue
        prefix = p.rstrip("/") + "/"
        if any(t.startswith(prefix) for t in tracked):
            kept.append(p)
    return kept


def _parse_name_status_z(data: bytes) -> dict[str, str]:
    tokens = [t.decode("utf-8", errors="replace") for t in data.split(b"\0") if t]
    result: dict[str, str] = {}
    idx = 0
    while idx + 1 < len(tokens):
        status = tokens[idx][:1]
        path = tokens[idx + 1]
        result[path] = "A" if status == "A" else "D" if status == "D" else "M"
        idx += 2
    return result


def _parse_numstat_z(data: bytes) -> dict[str, tuple[int | None, int | None]]:
    result: dict[str, tuple[int | None, int | None]] = {}
    for raw in data.split(b"\0"):
        if not raw:
            continue
        parts = raw.split(b"\t", 2)
        if len(parts) != 3:
            continue
        add_raw, del_raw, path_raw = parts
        path = path_raw.decode("utf-8", errors="replace")
        if add_raw == b"-" or del_raw == b"-":
            result[path] = (None, None)
            continue
        try:
            result[path] = (int(add_raw), int(del_raw))
        except ValueError:
            result[path] = (None, None)
    return result


def _collect_staged_stats(
    git_root: Path,
    active_paths: Sequence[str],
    *,
    has_head: bool,
) -> dict[str, tuple[str, int | None, int | None]] | None:
    if has_head:
        status_res = _run_git(
            git_root,
            (
                "diff",
                "--cached",
                "--name-status",
                "-z",
                "--no-renames",
                "--no-ext-diff",
            ),
        )
        if status_res.returncode != 0:
            return None
        statuses = _parse_name_status_z(status_res.stdout)
    else:
        ls_res = _run_git(git_root, ("ls-files", "--cached", "-z"))
        if ls_res.returncode != 0:
            return None
        statuses = {
            item.decode("utf-8", errors="replace"): "A"
            for item in ls_res.stdout.split(b"\0")
            if item
        }

    matched_paths = [p for p in statuses if _matches_pathspec(p, active_paths)]
    if not matched_paths:
        return {}

    numstat: dict[str, tuple[int | None, int | None]] = {}
    numstat_res = _run_git(
        git_root,
        ("diff", "--cached", "--numstat", "-z", "--no-renames", "--no-ext-diff"),
    )
    if numstat_res.returncode == 0:
        numstat = _parse_numstat_z(numstat_res.stdout)

    return {
        path: (statuses[path], *numstat.get(path, (None, None)))
        for path in sorted(matched_paths)
    }


def _strip_md_suffix(value: str) -> str:
    return value[:-3] if value.endswith(".md") else value


def _classify_entry(entry: _SyncCommitEntry) -> tuple[str, str, str]:
    """Return (scope, bucket, single_item_phrase) for a commit entry."""
    verb = _ACTION_VERB.get(entry.action, "update")
    if entry.id is not None:
        kind, _, name = entry.id.partition(":")
        if kind == "global-memory":
            label = _strip_md_suffix(name.removeprefix("notes/"))
            return "memory", "memory", f"{verb} {label}"
        if kind == "project-memory":
            project, _, member = name.partition("/")
            label = _strip_md_suffix(member.removeprefix("notes/"))
            return f"project/{project}", "memory", f"{verb} memory {label}"
        if kind == "project-skill":
            project, _, member = name.partition("/")
            return f"project/{project}", "project", f"{verb} skill {member}"
        if kind == "project-field":
            project, _, member = name.partition("/")
            return f"project/{project}", "project", f"{verb} field {member}"
        if kind == "project-path":
            project, _, member = name.partition("/")
            return f"project/{project}", "project", f"{verb} path {member}"
        if kind == "project-instructions":
            return f"project/{name}", "instructions", f"{verb} AGENTS.md"
        if kind == "project":
            return f"project/{name}", "project", f"{verb} project"
        if kind == "global-instructions":
            return "instructions", "instructions", f"{verb} AGENTS.md"
        if kind == "skill-selection":
            return "skill", "skill", f"{verb} selection {name}"
        if kind in {"skill", "agent", "mcp", "subagent", "config", "inbox"}:
            return kind, kind, f"{verb} {name}"

    parts = Path(entry.display_path).parts
    filename = parts[-1] if parts else entry.display_path
    if parts and parts[0] == "memory":
        label = _strip_md_suffix(filename) if "notes" in parts else filename
        return "memory", "memory", f"{verb} {label}"
    if len(parts) >= 2 and parts[0] == "projects":
        project = parts[1]
        if len(parts) >= 3 and parts[2] == "memory":
            label = _strip_md_suffix(filename) if "notes" in parts else filename
            return f"project/{project}", "memory", f"{verb} memory {label}"
        return f"project/{project}", "project", f"{verb} {filename}"
    if parts and parts[0] == "skills":
        skill_name = parts[1] if len(parts) >= 2 else filename
        return "skill", "skill", f"{verb} {skill_name}"
    if parts and parts[0] == "agents":
        return "agent", "agent", f"{verb} {filename}"
    if parts and parts[0] == "mcps":
        return "mcp", "mcp", f"{verb} {filename}"
    if parts and parts[0] == "subagents":
        return "subagent", "subagent", f"{verb} {filename}"
    if entry.display_path == "global/AGENTS.md":
        return "instructions", "instructions", f"{verb} AGENTS.md"
    if entry.display_path == "config.toml":
        return "config", "config", f"{verb} config.toml"
    if entry.display_path == "skills.toml":
        return "skill", "skill", f"{verb} skills.toml"
    return "", "other", f"{verb} {filename}"


def _build_sync_entries(
    git_root: Path,
    workspace_resolved: Path,
    staged_stats: dict[str, tuple[str, int | None, int | None]],
    changes: Sequence[SyncedResourceChange],
) -> list[_SyncCommitEntry]:
    if not changes:
        entries: list[_SyncCommitEntry] = []
        for path, (status, added, deleted) in staged_stats.items():
            is_binary = added is None and deleted is None
            entries.append(
                _SyncCommitEntry(
                    id=None,
                    action=status,
                    display_path=path,
                    file_count=1,
                    added=added,
                    deleted=deleted,
                    show_stats=True,
                    is_binary=is_binary,
                    backup_local=False,
                )
            )
        return entries

    # Deduplicate by resource ID while preserving order and keeping the latest action.
    deduped: dict[str, SyncedResourceChange] = {}
    for change in changes:
        if not change.id or not change.path:
            continue
        prev = deduped.get(change.id)
        if prev is not None:
            deduped[change.id] = SyncedResourceChange(
                id=change.id,
                action=change.action,
                path=change.path,
                backup_local=prev.backup_local or change.backup_local,
            )
        else:
            deduped[change.id] = change

    resolved_changes: list[tuple[SyncedResourceChange, str, list[str]]] = []
    file_owners: Counter[str] = Counter()
    for change in deduped.values():
        assert change.path is not None
        try:
            rel = (workspace_resolved / change.path).relative_to(git_root).as_posix()
        except ValueError:
            continue
        matched = [p for p in staged_stats if _matches_pathspec(p, (rel,))]
        if not matched:
            continue
        resolved_changes.append((change, rel, matched))
        for p in matched:
            file_owners[p] += 1

    covered_files: set[str] = set()
    entries = []
    for change, rel, matched in resolved_changes:
        covered_files.update(matched)
        action = _ACTION_TO_GIT_STATUS.get(change.action, staged_stats[matched[0]][0])
        shared = any(file_owners[p] > 1 for p in matched)
        total_add = 0
        total_del = 0
        has_text_stats = False
        for p in matched:
            _, added, deleted = staged_stats[p]
            if added is not None or deleted is not None:
                has_text_stats = True
                total_add += added or 0
                total_del += deleted or 0
        is_binary = not has_text_stats
        display_path = matched[0] if len(matched) == 1 else rel
        entries.append(
            _SyncCommitEntry(
                id=change.id,
                action=action,
                display_path=display_path,
                file_count=len(matched),
                added=total_add if has_text_stats else None,
                deleted=total_del if has_text_stats else None,
                show_stats=not shared,
                is_binary=is_binary,
                backup_local=change.backup_local,
            )
        )

    for path in sorted(staged_stats):
        if path in covered_files:
            continue
        status, added, deleted = staged_stats[path]
        is_binary = added is None and deleted is None
        entries.append(
            _SyncCommitEntry(
                id=None,
                action=status,
                display_path=path,
                file_count=1,
                added=added,
                deleted=deleted,
                show_stats=True,
                is_binary=is_binary,
                backup_local=False,
            )
        )

    return entries


def _format_entry_line(entry: _SyncCommitEntry) -> str:
    details: list[str] = []
    if entry.file_count > 1:
        details.append(f"{entry.file_count} files")
    if entry.show_stats:
        if entry.is_binary:
            details.append("binary")
        elif entry.added is not None or entry.deleted is not None:
            details.append(f"+{entry.added or 0}/-{entry.deleted or 0}")

    if entry.id is not None:
        meta = ", ".join([entry.display_path, *details])
        line = f"- {entry.action} {entry.id} ({meta})"
    elif details:
        line = f"- {entry.action} {entry.display_path} ({', '.join(details)})"
    else:
        line = f"- {entry.action} {entry.display_path}"

    if entry.backup_local:
        line += " [backed up]"
    return line


def _build_sync_commit_message(
    entries: Sequence[_SyncCommitEntry],
    *,
    revision: int,
    previous_revision: int | None = None,
) -> str:
    if len(entries) == 1:
        scope, _, phrase = _classify_entry(entries[0])
        subject = f"sync({scope}): {phrase}" if scope else f"sync: {phrase}"
    else:
        action_counts = Counter(e.action for e in entries)
        action_summary = " ".join(
            f"{_ACTION_SYMBOL[a]}{action_counts[a]}"
            for a in ("A", "M", "D")
            if action_counts[a]
        )
        bucket_counts = Counter(_classify_entry(e)[1] for e in entries)
        if len(bucket_counts) == 1:
            only_bucket = next(iter(bucket_counts))
            if only_bucket != "other":
                subject = (
                    f"sync({only_bucket}): {len(entries)} changes ({action_summary})"
                )
            else:
                subject = f"sync: {len(entries)} changes ({action_summary})"
        elif (
            len(entries) <= _MAX_SYNC_COMMIT_BODY_ENTRIES
            and len(bucket_counts) <= 4
            and "other" not in bucket_counts
        ):
            breakdown = ", ".join(
                f"{bucket}: {count}" for bucket, count in bucket_counts.most_common()
            )
            subject = f"sync: {len(entries)} changes ({breakdown})"
        else:
            subject = f"sync: {len(entries)} changes ({action_summary})"

    body_lines = [
        _format_entry_line(entry) for entry in entries[:_MAX_SYNC_COMMIT_BODY_ENTRIES]
    ]
    remaining = len(entries) - _MAX_SYNC_COMMIT_BODY_ENTRIES
    if remaining > 0:
        noun = "change" if remaining == 1 else "changes"
        body_lines.append(f"- ... and {remaining} more {noun}")

    trailers = [f"Aikito-Sync-Revision: {revision}"]
    if previous_revision is not None and previous_revision != revision:
        trailers.append(f"Aikito-Sync-Previous-Revision: {previous_revision}")

    return f"{subject}\n\n" + "\n".join(body_lines) + "\n\n" + "\n".join(trailers)


def auto_commit_synced_paths(
    workspace: Path,
    paths: Sequence[str],
    *,
    revision: int,
    previous_revision: int | None = None,
    changes: Sequence[SyncedResourceChange] = (),
) -> AutoCommitResult:
    """Commit only the given remote-applied workspace paths, never pushing."""
    unique_paths = list(dict.fromkeys(p for p in paths if p))
    if not unique_paths:
        return AutoCommitResult("noop")

    git_root = get_git_repo_root(workspace)
    if git_root is None:
        return AutoCommitResult("skipped", reason="not a git repository")

    workspace_resolved = workspace.resolve()
    rel_paths: list[str] = []
    for raw in unique_paths:
        try:
            rel = (workspace_resolved / raw).relative_to(git_root).as_posix()
        except ValueError:
            continue
        rel_paths.append(rel)
    if not rel_paths:
        return AutoCommitResult("skipped", reason="no paths inside git repository")

    git_dir = _resolve_git_dir(git_root)
    if git_dir is None:
        return AutoCommitResult("skipped", reason="cannot resolve git directory")
    if (git_dir / "index.lock").exists():
        return AutoCommitResult("skipped", reason="git index.lock exists")
    if any((git_dir / name).is_file() for name in _IN_PROGRESS_GIT_FILES) or any(
        (git_dir / name).is_dir() for name in _IN_PROGRESS_GIT_DIRS
    ):
        return AutoCommitResult("skipped", reason="git operation in progress")

    active_paths = _filter_gitignored(git_root, rel_paths)
    if not active_paths:
        return AutoCommitResult("noop", reason="all paths are gitignored")

    active_paths = _filter_existing_or_tracked(git_root, active_paths)
    if not active_paths:
        return AutoCommitResult("noop")

    pathspec_bytes = b"\0".join(p.encode("utf-8") for p in active_paths) + b"\0"

    try:
        add_res = _run_git(
            git_root,
            ("add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"),
            input_bytes=pathspec_bytes,
        )
        if add_res.returncode != 0:
            err = add_res.stderr.decode("utf-8", errors="replace").strip()
            return AutoCommitResult("failed", reason=err or "git add failed")

        has_head = _run_git(git_root, ("rev-parse", "--verify", "HEAD")).returncode == 0
        staged_stats = _collect_staged_stats(git_root, active_paths, has_head=has_head)
        if staged_stats is None:
            return AutoCommitResult("failed", reason="git diff failed")
        if not staged_stats:
            return AutoCommitResult("noop")

        entries = _build_sync_entries(
            git_root, workspace_resolved, staged_stats, changes
        )
        message = _build_sync_commit_message(
            entries,
            revision=revision,
            previous_revision=previous_revision,
        )
        commit_res = _run_git(
            git_root,
            (
                "commit",
                "--only",
                "-m",
                message,
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
            ),
            input_bytes=pathspec_bytes,
        )
        if commit_res.returncode != 0:
            err = (
                commit_res.stderr.decode("utf-8", errors="replace").strip()
                or commit_res.stdout.decode("utf-8", errors="replace").strip()
            )
            return AutoCommitResult("failed", reason=err or "git commit failed")

        sha_res = _run_git(git_root, ("rev-parse", "--short", "HEAD"))
        sha = (
            sha_res.stdout.decode("utf-8", errors="replace").strip()
            if sha_res.returncode == 0
            else None
        )
        return AutoCommitResult("committed", commit_sha=sha or None)
    except (OSError, subprocess.SubprocessError) as exc:
        return AutoCommitResult("failed", reason=str(exc))
