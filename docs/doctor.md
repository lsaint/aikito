# Workspace Diagnostics (`doctor`)

`aikito doctor` is a read-only offline diagnostics and static validation tool for your Aikito workspace. It inspects runtime links, configuration syntax, drift, memory integrity, permissions, and cross-resource references without invoking an LLM or modifying files.

```bash
aikito doctor
aikito doctor --json
aikito doctor --stale-days 45
aikito doctor --fix
```

Exit code is `0` when there are no `FAIL` findings (`WARN` findings do not fail the exit code) and `1` when one or more `FAIL` findings are reported.

## What `doctor` Checks

Checks are organized into 12 sections covering four areas:

### 1. Static Validation (Level 1)

Deterministic checks across workspace definitions and Markdown instructions, designed to catch authoring and cross-scope issues offline:

| Section | What it checks |
| --- | --- |
| `Validation` | **Agent capability compatibility**: MCP servers or subagents targeting unsupported agents or missing prerequisites; installed agents missing `instruction_path`, `skills_path`, or `project_instruction_path` for active resources.<br>**Scope integrity**: duplicate skill entries, case-colliding skill names within or across global (`skills.toml`) and project (`agent.toml`) scopes, and missing skill sources on offline projects.<br>**Instruction deduplication**: identical or overlapping paragraphs between `projects/<name>/AGENTS.md` and `global/AGENTS.md`, or identical instructions across multiple projects.<br>**Resource references**: broken or unenabled `@skills/...`, `@subagents/...`, `@mcps/...`, `@memory/...`, and `[[wikilink]]` references in `global/AGENTS.md` and `projects/<name>/AGENTS.md` (fenced code blocks are skipped; inline backticks are validated). |

See [Resource references](instructions.md#resource-references) for the reference syntax supported in instructions.

### 2. Synchronization, Runtime State, and Drift

| Section | What it checks |
| --- | --- |
| `Symlinks` | Managed global instruction symlinks, global skills container/entry/consumer links, and project `.agents/memory` and `.agents/skills` symlinks. |
| `Projects` | Per-project runtime health and automatic apply state (`blocked`, `failed`, `unapproved`, `offline`), `.git/info/exclude` coverage for managed `.agents/` links, Git typechange (`T`) warnings on `AGENTS.md`, verbatim duplication against repository team `AGENTS.md`, and the global Overlay Guidance block. |
| `Drift` | Managed MCP config fingerprint drift (distinguishing unmanaged modifications from missing credential environment variables) and managed subagent file drift or conflicts. |
| `Orphans` | Orphan subagent files in agent directories, unregistered or empty skill directories under `skills/`, stale or unmanaged items in `~/.agents/skills/`, and residual managed MCP entries in agent configs. |
| `LocalState` | Host-local project skill copy records under `~/.local/state/aikito/project-skills/` (flagging abandoned temporary workspace/checkout records while preserving non-temporary paths, malformed records, and symlinks). |
| `Adoption` | Read-only preview of local agent resources available to import via `aikito adopt`, reusing the same structured findings and `--skip` hints. |

### 3. Durable Memory and Conflicts

| Section | What it checks |
| --- | --- |
| `Memory` | Note filename validity, unscanned subdirectories under `notes/`, dangling `[[wikilink]]` references (resolving bare links in the note's own scope then Global, plus explicit `[[scope/note]]`), and Git-history-based freshness against the configured stale threshold. |
| `ConflictMarkers` | Unresolved Git merge conflict markers across global/project memory notes, subagent definitions, and workspace TOML configs. |

### 4. Configuration, Security, and Environment

| Section | What it checks |
| --- | --- |
| `Configuration` | TOML syntax for `config.toml`, `layout.toml`, `skills.toml`, `agents/*.toml`, `mcps/*.toml`, and `projects/*/agent.toml`; agent native JSON/TOML config syntax; subagent platform option schema; installed agents missing from the registry; missing bundled registry fields; and outdated `claude-code.toml` defaults. |
| `Security` | Windows Developer Mode / symlink availability, permissions/ACLs on secret-bearing MCP credential configs, and `.gitignore` coverage of `.local/state/`. |
| `Environment` | `$AIKITO_DIR` resolution, Python interpreter consistency (`$PATH` vs. running executable outside virtual environments), and installed agent CLIs including minimum version checks (such as Claude Code `>= 2.1.277`). |

## Safe Auto-Fix Boundaries (`--fix`)

Running `aikito doctor` without `--fix` never writes files or cleans up state.

When you pass `--fix`, Aikito applies only safe, idempotent maintenance repairs and then re-runs the full diagnostic pass:

- **What `--fix` repairs**:
  - Adds missing bundled fields to `agents/*.toml` without overwriting custom values, and registers detected supported agents.
  - Updates legacy `agents/claude-code.toml` `project_instruction_path` from `.claude/CLAUDE.md` to `AGENTS.md`.
  - Adds missing `.git/info/exclude` entries for Aikito-managed `.agents/` links in active Git checkouts.
  - Restores a missing or corrupted Overlay Guidance block in `global/AGENTS.md` while preserving personal instructions.
  - Cleans abandoned temporary records in `~/.local/state/aikito/project-skills/` after rechecking bindings under the writer lock (deferred if transaction journals are present).
- **What `--fix` never does**:
  - Never runs `aikito adopt` or skips adoption findings.
  - Never overwrites conflicted or drifted runtime files (use `aikito diff` / `aikito sync` after review).
  - Never edits or deletes durable memory notes, instruction content, or non-temporary local state records.

## Scripting and CI Usage

Use `--json` for machine-readable output:

```bash
aikito doctor --json
```

The JSON payload contains `sections` (each with `name` and `findings`), `fail_count`, `warn_count`, and `fixes`. Each finding includes `status` (`OK`, `WARN`, `FAIL`), `message`, `fix_hint`, `code`, `resource`, `source`, `reason`, and structured `actions`.

Because `Validation`, `Memory`, `ConflictMarkers`, and `Configuration` checks work offline against the canonical Git workspace, `aikito doctor` can also be run in CI or pre-push checks to catch broken references, duplicate skills, and syntax errors before syncing to other machines.

## Related Guides

- [Check and Repair Synchronization](troubleshooting.md) for step-by-step recovery from conflicts, drift, and missing links.
- [CLI Reference](cli-reference.md) for full command flags and write boundaries.
- [Safety Model](safety.md) for ownership, backup, and conflict protection rules.
