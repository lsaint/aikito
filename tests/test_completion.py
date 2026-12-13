import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aikito import cli as AIKITO_CLI
from aikito.cli_parser import COMPLETION_CANDIDATE_CATEGORIES
from aikito.completion import (
    extract_cli_schema,
    generate_bash,
    generate_fish,
    generate_powershell,
    generate_zsh,
    get_candidates,
    list_memories,
    list_memory_completions,
    list_paths,
    list_projects,
    list_skills,
)
from aikito.memory import (
    find_memory_files,
    resolve_memory_target,
)

ROOT = Path(__file__).resolve().parents[1]


class AikitoCompletionReflectionTest(unittest.TestCase):
    def test_unmigrated_workspace_completion_is_silent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "legacy"
            root.mkdir()
            (root / "agents.toml").write_text("[agents]\n", encoding="utf-8")
            env = os.environ.copy()
            env.update(
                AIKITO_DIR=str(root),
                HOME=str(Path(directory) / "home"),
                PYTHONPATH=str(ROOT / "src"),
            )
            result = subprocess.run(
                [sys.executable, "-m", "aikito", "completion", "candidates", "skills"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")

    def test_extract_cli_schema_includes_aliases_and_flags(self) -> None:
        parser = AIKITO_CLI.build_parser()
        schema = extract_cli_schema(parser)

        # Top-level commands & flags
        self.assertIn("show", schema["commands"])
        self.assertIn("sync", schema["commands"])
        self.assertIn("edit", schema["commands"])
        self.assertIn("rename", schema["commands"])
        self.assertIn("rm", schema["commands"])
        self.assertIn("remove", schema["commands"])
        self.assertIn("maintain", schema["commands"])
        self.assertIn("git", schema["commands"])
        self.assertIn("remote", schema["commands"])
        self.assertIn("--version", schema["flags"])

        # Subcommand aliases
        show_subs = schema["commands"]["show"]["subcommands"]
        self.assertIn("skill", show_subs)
        self.assertIn("skills", show_subs)  # Alias of skill
        self.assertIn("subagents", show_subs)
        self.assertIn("subagent", show_subs)  # Alias of subagents

        rename_subs = schema["commands"]["rename"]["subcommands"]
        self.assertIn("memory", rename_subs)

        rm_subs = schema["commands"]["rm"]["subcommands"]
        self.assertIn("memory", rm_subs)
        self.assertIn("inbox", rm_subs)
        self.assertIn("skill", rm_subs)
        self.assertIn("skills", rm_subs)
        self.assertIn("--project", rm_subs["skill"]["flags"])
        self.assertIn("--force", rm_subs["skill"]["flags"])
        self.assertIn("--sync", rm_subs["skill"]["flags"])

        remove_subs = schema["commands"]["remove"]["subcommands"]
        self.assertIn("memory", remove_subs)
        self.assertIn("inbox", remove_subs)
        self.assertIn("skill", remove_subs)
        self.assertIn("skills", remove_subs)

        sync_subs = schema["commands"]["sync"]["subcommands"]
        self.assertIn("subagents", sync_subs)
        self.assertIn("subagent", sync_subs)  # Alias of subagents

        edit_subs = schema["commands"]["edit"]["subcommands"]
        self.assertIn("skill", edit_subs)
        self.assertIn("skills", edit_subs)  # Alias of skill
        self.assertIn("subagent", edit_subs)
        self.assertIn("subagents", edit_subs)  # Alias of subagent
        self.assertIn("inbox", edit_subs)

        # Flags per command & subcommand
        adopt_flags = schema["commands"]["adopt"]["flags"]
        self.assertNotIn("--apply", adopt_flags)
        self.assertIn("--dry-run", adopt_flags)

        doctor_flags = schema["commands"]["doctor"]["flags"]
        self.assertIn("--json", doctor_flags)
        self.assertIn("--fix", doctor_flags)
        self.assertNotIn("--prune", doctor_flags)
        self.assertIn("--stale-days", doctor_flags)

        sync_mcp_flags = schema["commands"]["sync"]["subcommands"]["mcp"]["flags"]
        self.assertIn("--dry-run", sync_mcp_flags)
        self.assertIn("--force", sync_mcp_flags)

        sync_project_flags = schema["commands"]["sync"]["subcommands"]["project"][
            "flags"
        ]
        self.assertIn("--dry-run", sync_project_flags)
        self.assertIn("--force", sync_project_flags)

        sync_global_flags = schema["commands"]["sync"]["subcommands"]["global"]["flags"]
        self.assertIn("--dry-run", sync_global_flags)

        sync_sub_flags = schema["commands"]["sync"]["subcommands"]["subagents"]["flags"]
        self.assertIn("--dry-run", sync_sub_flags)
        self.assertIn("--force", sync_sub_flags)
        self.assertIn("--prune", sync_sub_flags)

        show_sub_flags = schema["commands"]["show"]["subcommands"]["subagents"]["flags"]
        self.assertIn("--agent", show_sub_flags)

        show_memory_flags = schema["commands"]["show"]["subcommands"]["memory"]["flags"]
        self.assertIn("--project", show_memory_flags)

        maintain_flags = schema["commands"]["maintain"]["subcommands"]["memory"][
            "flags"
        ]
        self.assertIn("--agent", maintain_flags)

        remote_subs = schema["commands"]["remote"]["subcommands"]
        self.assertIn("bind", remote_subs)
        self.assertIn("sync", remote_subs)
        self.assertIn("watch", remote_subs)
        self.assertIn("--token-env", remote_subs["bind"]["flags"])
        self.assertIn("--dry-run", remote_subs["sync"]["flags"])
        self.assertIn("--apply", remote_subs["sync"]["flags"])
        self.assertIn("--poll-interval", remote_subs["watch"]["flags"])
        self.assertIn("--debounce-ms", remote_subs["watch"]["flags"])
        self.assertIn("--once", remote_subs["watch"]["flags"])

    def test_generators_produce_script_with_aliases_and_flags(self) -> None:
        parser = AIKITO_CLI.build_parser()

        zsh = generate_zsh(parser)
        self.assertTrue(zsh.startswith("#compdef aikito"))
        self.assertIn('if [[ "$funcstack[1]" == *"_aikito"* ]]; then', zsh)
        self.assertIn("skills", zsh)
        self.assertIn("subagent", zsh)
        self.assertIn("show\\ mcp", zsh)
        self.assertIn("show\\ project", zsh)
        self.assertIn("edit\\ inbox", zsh)
        self.assertIn("rm\\ inbox", zsh)
        self.assertIn("rm\\ skill", zsh)
        self.assertIn("add\\ skill", zsh)
        self.assertIn("add\\ subagent", zsh)
        self.assertIn("add\\ mcp", zsh)
        self.assertIn("--dry-run", zsh)
        self.assertIn("--apply", zsh)
        self.assertIn("--prune", zsh)
        self.assertIn("_files -/", zsh)
        self.assertIn("completion candidates paths", zsh)
        self.assertIn("_multi_parts / cands", zsh)

        bash = generate_bash(parser)
        self.assertIn("skills", bash)
        self.assertIn("subagent", bash)
        self.assertIn("show\\ mcp", bash)
        self.assertIn("show\\ project", bash)
        self.assertIn("edit\\ inbox", bash)
        self.assertIn("rm\\ inbox", bash)
        self.assertIn("rm\\ skill", bash)
        self.assertIn("add\\ skill", bash)
        self.assertIn("add\\ subagent", bash)
        self.assertIn("add\\ mcp", bash)
        self.assertIn("--dry-run", bash)
        self.assertIn("--apply", bash)
        self.assertIn("--prune", bash)
        self.assertIn("compgen -d", bash)
        self.assertIn("completion candidates paths", bash)

        fish = generate_fish(parser)
        self.assertIn("skills", fish)
        self.assertIn("subagent", fish)
        self.assertIn("mcp mcps", fish)
        self.assertIn("project projects", fish)
        self.assertIn(
            "show edit rm remove; and __fish_seen_subcommand_from inbox", fish
        )
        self.assertIn(
            "show edit rm remove add; and __fish_seen_subcommand_from skill skills",
            fish,
        )
        self.assertIn(
            "show edit rm remove add; and __fish_seen_subcommand_from subagent subagents",
            fish,
        )
        self.assertIn(
            "show edit rm remove add; and __fish_seen_subcommand_from mcp mcps",
            fish,
        )
        self.assertIn("-l dry-run", fish)
        self.assertIn("-l apply", fish)
        self.assertIn("-l prune", fish)
        self.assertIn("-F", fish)
        self.assertIn("completion candidates paths", fish)

    def test_extract_cli_schema_is_recursive_and_filters_suppressed_entries(
        self,
    ) -> None:
        parser = AIKITO_CLI.build_parser()
        schema = extract_cli_schema(parser)

        remote_subs = schema["commands"]["remote"]["subcommands"]

        # Suppressed --endpoint must not leak into remote bind completion
        self.assertNotIn("--endpoint", remote_subs["bind"]["flags"])
        # Remote commands do not expose dead --color / --no-color flags
        for sub_name in (
            "bind",
            "unbind",
            "sync",
            "watch",
            "start",
            "restart",
            "stop",
            "status",
        ):
            self.assertNotIn("--color", remote_subs[sub_name]["flags"])
            self.assertNotIn("--no-color", remote_subs[sub_name]["flags"])

        # Depth-3 remote key subcommands & flags are extracted recursively
        key_subs = remote_subs["key"]["subcommands"]
        self.assertEqual(
            set(key_subs.keys()),
            {
                "export",
                "fetch",
                "initialize",
                "inspect",
                "path",
                "recover",
                "storage",
                "submit",
            },
        )
        # Non-suppressed --endpoint on remote key recover IS preserved
        self.assertIn("--endpoint", key_subs["recover"]["flags"])
        self.assertIn("--header", key_subs["recover"]["flags"])
        self.assertIn("--file-storage", key_subs["recover"]["flags"])
        self.assertIn("--accept-key-change", key_subs["fetch"]["flags"])
        self.assertIn("--backend", key_subs["storage"]["flags"])

        # Depth-3 remote credential subcommands & flags are extracted recursively
        cred_subs = remote_subs["credential"]["subcommands"]
        self.assertEqual(set(cred_subs.keys()), {"list", "path", "set"})
        self.assertIn("--stdin", cred_subs["set"]["flags"])
        self.assertIn("--keychain", cred_subs["set"]["flags"])
        for cred_name in ("list", "path", "set"):
            self.assertNotIn("--color", cred_subs[cred_name]["flags"])
            self.assertNotIn("--no-color", cred_subs[cred_name]["flags"])

        # rm and remove share identical subcommand trees via alias
        self.assertEqual(
            schema["commands"]["rm"],
            schema["commands"]["remove"],
        )

        # Synthetic depth-4 + suppressed flag & suppressed subcommand (with alias)
        custom = argparse.ArgumentParser(prog="demo")
        custom.add_argument("--visible", action="store_true", help="Visible")
        custom.add_argument("--secret-top", action="store_true", help=argparse.SUPPRESS)
        sp1 = custom.add_subparsers(dest="l1")
        p_hidden = sp1.add_parser("hidden", aliases=["hid"], help=argparse.SUPPRESS)
        p_hidden.add_argument("--never", action="store_true", help="Hidden child")
        p_a = sp1.add_parser("a", help="Level 1")
        sp2 = p_a.add_subparsers(dest="l2")
        p_b = sp2.add_parser("b", help="Level 2")
        sp3 = p_b.add_subparsers(dest="l3")
        p_c = sp3.add_parser("c", help="Level 3")
        sp4 = p_c.add_subparsers(dest="l4")
        p_d = sp4.add_parser("d", help="Level 4")
        p_d.add_argument("--deep-flag", action="store_true", help="Deep flag")
        p_d.add_argument("--deep-secret", action="store_true", help=argparse.SUPPRESS)

        custom_schema = extract_cli_schema(custom)
        self.assertIn("--visible", custom_schema["flags"])
        self.assertNotIn("--secret-top", custom_schema["flags"])
        self.assertNotIn("hidden", custom_schema["commands"])
        self.assertNotIn("hid", custom_schema["commands"])
        deep_flags = custom_schema["commands"]["a"]["subcommands"]["b"]["subcommands"][
            "c"
        ]["subcommands"]["d"]["flags"]
        self.assertIn("--deep-flag", deep_flags)
        self.assertNotIn("--deep-secret", deep_flags)

    def test_all_shells_emit_depth_three_and_consistent_candidate_categories(
        self,
    ) -> None:
        parser = AIKITO_CLI.build_parser()
        zsh = generate_zsh(parser)
        bash = generate_bash(parser)
        fish = generate_fish(parser)
        ps = generate_powershell(parser)

        # Depth-3 remote key / credential subcommands and flags appear in every shell
        for script in (zsh, bash, fish, ps):
            self.assertIn("initialize", script)
            self.assertIn("recover", script)
        for script in (zsh, bash, ps):
            self.assertIn("--file-storage", script)
            self.assertIn("--keychain", script)
            self.assertIn("--accept-key-change", script)
        self.assertIn("-l file-storage", fish)
        self.assertIn("-l keychain", fish)
        self.assertIn("-l accept-key-change", fish)
        self.assertIn(
            "__fish_seen_subcommand_from remote; and __fish_seen_subcommand_from key; "
            "and __fish_seen_subcommand_from recover' -l endpoint",
            fish,
        )
        self.assertNotIn(
            "__fish_seen_subcommand_from remote; and __fish_seen_subcommand_from bind' -l endpoint",
            fish,
        )
        self.assertNotIn(
            "__fish_seen_subcommand_from remote; and __fish_seen_subcommand_from bind' -l color",
            fish,
        )

        # Dead init path branch and ghost add skills/mcps aliases are gone
        self.assertNotIn("(adopt|init)", zsh)
        self.assertNotIn("adopt|init)", bash)
        self.assertNotIn("add\\ skills", zsh)
        self.assertNotIn("add\\ mcps", zsh)
        self.assertNotIn("add\\ skills", bash)
        self.assertNotIn("add\\ mcps", bash)

        # Single source of truth for completion candidates categories across parser & shells
        expected_categories = list(COMPLETION_CANDIDATE_CATEGORIES)
        expected_joined = " ".join(expected_categories)
        self.assertIn(f"compadd {expected_joined}", zsh)
        self.assertIn(f'compgen -W "{expected_joined}"', bash)
        self.assertIn(f"-a '{expected_joined}'", fish)
        ps_expected = "@(" + ", ".join(f"'{c}'" for c in expected_categories) + ")"
        self.assertIn(ps_expected, ps)

        # Parser choices match COMPLETION_CANDIDATE_CATEGORIES
        sub_action = next(
            a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        comp_parser = sub_action.choices["completion"]
        comp_sub = next(
            a for a in comp_parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        cand_parser = comp_sub.choices["candidates"]
        cat_action = next(a for a in cand_parser._actions if a.dest == "category")
        self.assertEqual(tuple(cat_action.choices), COMPLETION_CANDIDATE_CATEGORIES)

        # Every declared category is handled by get_candidates, and ValueError lists all of them
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            for category in COMPLETION_CANDIDATE_CATEGORIES:
                self.assertIsInstance(get_candidates(category, ws), list)
            with self.assertRaises(ValueError) as cm:
                get_candidates("not-a-category", ws)
            for category in COMPLETION_CANDIDATE_CATEGORIES:
                self.assertIn(category, str(cm.exception))

    def test_generated_zsh_and_bash_scripts_pass_syntax_and_depth3_completion(
        self,
    ) -> None:
        parser = AIKITO_CLI.build_parser()
        zsh_script = generate_zsh(parser)
        bash_script = generate_bash(parser)

        zsh_bin = shutil.which("zsh")
        if zsh_bin:
            proc = subprocess.run(
                [zsh_bin, "-n"],
                input=zsh_script,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        bash_bin = shutil.which("bash")
        if bash_bin:
            proc = subprocess.run(
                [bash_bin, "-n"],
                input=bash_script,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            # Behavioral test of generated Bash completion for depth-3, SUPPRESS, init, and candidates
            harness = (
                bash_script
                + """
_run_case() {
    local label="$1"
    shift
    COMP_WORDS=("$@")
    COMP_CWORD=$(( ${#COMP_WORDS[@]} - 1 ))
    COMPREPLY=()
    _aikito_completion
    printf '%s=%s\\n' "$label" "${COMPREPLY[*]}"
}
_run_case remote_key aikito remote key ""
_run_case remote_key_recover_flags aikito remote key recover "--"
_run_case remote_key_recover_after_opt aikito remote key recover --workspace /tmp/ws "--"
_run_case remote_cred aikito remote credential ""
_run_case remote_cred_set_flags aikito remote credential set "--"
_run_case remote_bind_flags aikito remote bind "--"
_run_case init_subs aikito init ""
_run_case cand_cats aikito completion candidates ""
"""
            )
            run_proc = subprocess.run(
                [bash_bin],
                input=harness,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr)
            results = dict(
                line.split("=", 1)
                for line in run_proc.stdout.splitlines()
                if "=" in line
            )
            self.assertEqual(
                set(results["remote_key"].split()),
                {
                    "export",
                    "fetch",
                    "initialize",
                    "inspect",
                    "path",
                    "recover",
                    "storage",
                    "submit",
                },
            )
            self.assertIn("--endpoint", results["remote_key_recover_flags"].split())
            self.assertIn("--file-storage", results["remote_key_recover_flags"].split())
            self.assertIn("--header", results["remote_key_recover_after_opt"].split())
            self.assertEqual(
                set(results["remote_cred"].split()),
                {"list", "path", "set"},
            )
            self.assertIn("--keychain", results["remote_cred_set_flags"].split())
            self.assertNotIn("--color", results["remote_cred_set_flags"].split())
            self.assertNotIn("--endpoint", results["remote_bind_flags"].split())
            self.assertNotIn("--color", results["remote_bind_flags"].split())
            self.assertIn("--rebind", results["remote_bind_flags"].split())
            self.assertEqual(
                set(results["init_subs"].split()), {"project", "workspace"}
            )
            self.assertEqual(
                set(results["cand_cats"].split()),
                set(COMPLETION_CANDIDATE_CATEGORIES),
            )


class AikitoCompletionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.tmp_dir.name)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_list_memories_uses_canonical_note_directories(self) -> None:
        global_mem = self.aikito_dir / "memory"
        (global_mem / "notes" / "sub").mkdir(parents=True, exist_ok=True)
        (global_mem / "index.md").write_text("# Global Index", encoding="utf-8")
        (global_mem / "notes" / "bare.md").write_text("# Bare Note", encoding="utf-8")
        (global_mem / "notes" / "sub" / "nested.md").write_text(
            "# Nested Note", encoding="utf-8"
        )

        proj_mem = self.aikito_dir / "projects" / "myproj" / "memory" / "notes"
        proj_mem.mkdir(parents=True, exist_ok=True)
        (proj_mem / "proj-note.md").write_text("# Proj Note", encoding="utf-8")

        candidates = list_memories(self.aikito_dir)

        expected = sorted(
            [
                "bare",
                "global/bare",
                "global/notes/bare",
                "proj-note",
                "myproj/proj-note",
                "myproj/notes/proj-note",
            ]
        )
        self.assertEqual(candidates, expected)

    def test_list_memory_completions_always_includes_scope_prefix(
        self,
    ) -> None:
        global_notes = self.aikito_dir / "memory" / "notes"
        global_notes.mkdir(parents=True)
        (global_notes / "unique.md").write_text("# Unique", encoding="utf-8")
        (global_notes / "shared.md").write_text("# Shared", encoding="utf-8")
        project_notes = self.aikito_dir / "projects" / "aikito" / "memory" / "notes"
        project_notes.mkdir(parents=True)
        (project_notes / "shared.md").write_text("# Shared", encoding="utf-8")

        self.assertEqual(
            list_memory_completions(self.aikito_dir),
            [
                "aikito/shared",
                "global/shared",
                "global/unique",
            ],
        )

    def test_list_memory_completions_ignores_nested_noncanonical_files(
        self,
    ) -> None:
        global_notes = self.aikito_dir / "memory" / "notes"
        (global_notes / "sub").mkdir(parents=True)
        (global_notes / "dup.md").write_text("# Dup", encoding="utf-8")
        (global_notes / "sub" / "dup.md").write_text("# Nested Dup", encoding="utf-8")

        self.assertEqual(
            list_memory_completions(self.aikito_dir),
            ["global/dup"],
        )

    def test_list_skills_includes_global_disk_and_project_registered_skills(
        self,
    ) -> None:
        (self.aikito_dir / "skills.toml").write_text(
            'skills = ["global-skill"]\n', encoding="utf-8"
        )

        (self.aikito_dir / "skills" / "disk-skill").mkdir(parents=True, exist_ok=True)

        proj_dir = self.aikito_dir / "projects" / "p1"
        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "agent.toml").write_text(
            'skills = ["proj-registered-skill"]\n', encoding="utf-8"
        )

        candidates = list_skills(self.aikito_dir)

        expected = ["disk-skill", "global-skill", "proj-registered-skill"]
        self.assertEqual(candidates, expected)

    def test_list_projects(self) -> None:
        projects_dir = self.aikito_dir / "projects"
        (projects_dir / "alpha").mkdir(parents=True, exist_ok=True)
        (projects_dir / "beta").mkdir(parents=True, exist_ok=True)
        (projects_dir / ".hidden").mkdir(parents=True, exist_ok=True)

        candidates = list_projects(self.aikito_dir)
        self.assertEqual(candidates, ["alpha", "beta"])

    def test_get_candidates_dispatch(self) -> None:
        (self.aikito_dir / "projects" / "p1").mkdir(parents=True, exist_ok=True)
        self.assertEqual(get_candidates("projects", self.aikito_dir), ["p1"])

        # Subagents
        subagents_dir = self.aikito_dir / "subagents"
        subagents_dir.mkdir(parents=True)
        (subagents_dir / "verifier.md").write_text("# Verifier", encoding="utf-8")
        (subagents_dir / "jira.md").write_text("# Jira", encoding="utf-8")
        (self.aikito_dir / "subagents.toml").write_text(
            '[subagents.verifier]\ndescription = "v"\nagents = ["codex"]\n'
            '[subagents.jira]\ndescription = "j"\nagents = ["codex"]\n',
            encoding="utf-8",
        )
        self.assertEqual(
            get_candidates("subagents", self.aikito_dir),
            ["jira", "verifier"],
        )

        # MCPs
        mcps_dir = self.aikito_dir / "mcps"
        mcps_dir.mkdir(parents=True)
        (mcps_dir / "atlassian-rovo.toml").write_text(
            'url = "http://a"\n', encoding="utf-8"
        )
        (mcps_dir / "github.toml").write_text('url = "http://g"\n', encoding="utf-8")
        self.assertEqual(
            get_candidates("mcps", self.aikito_dir),
            ["atlassian-rovo", "github"],
        )
        self.assertEqual(
            get_candidates("mcp", self.aikito_dir),
            ["atlassian-rovo", "github"],
        )

        with self.assertRaises(ValueError):
            get_candidates("unknown_cat", self.aikito_dir)

    def test_list_paths_matches_basename_across_registered_projects(self) -> None:
        workspace_match = self.aikito_dir / "skills" / "agent-global"
        workspace_match.mkdir(parents=True)
        project_root = self.aikito_dir / "external-project"
        project_match = project_root / "docs" / "agent-skill-authoring"
        project_match.mkdir(parents=True)
        project_config = self.aikito_dir / "projects" / "example" / "agent.toml"
        project_config.parent.mkdir(parents=True)
        project_config.write_text(
            f'name = "example"\npath = "{project_root.as_posix()}"\n', encoding="utf-8"
        )

        self.assertEqual(
            list_paths(self.aikito_dir, "agent"),
            sorted(
                [
                    str(workspace_match.resolve()),
                    str(project_match.resolve()),
                    str(project_config.resolve()),
                ]
            ),
        )
        self.assertEqual(get_candidates("paths", self.aikito_dir, "missing"), [])

    def test_list_inbox_completions(self) -> None:
        inbox_dir = self.aikito_dir / "inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        (inbox_dir / "alpha.md").write_text("# Alpha")
        (inbox_dir / "beta.md").write_text("# Beta")

        cands = get_candidates("inbox-completions", self.aikito_dir)
        self.assertEqual(cands, ["alpha", "beta"])

        cands_inbox = get_candidates("inbox", self.aikito_dir)
        self.assertEqual(cands_inbox, ["alpha", "beta"])


class AikitoMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.tmp_dir.name)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_find_and_resolve_memory_target(self) -> None:
        global_notes = self.aikito_dir / "memory" / "notes"
        global_notes.mkdir(parents=True, exist_ok=True)
        note1 = global_notes / "architecture.md"
        note1.write_text("# Architecture", encoding="utf-8")

        items = find_memory_files(self.aikito_dir)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].full_identifier, "global/notes/architecture")
        self.assertEqual(items[0].short_identifier, "global/architecture")

        resolved = resolve_memory_target(self.aikito_dir, "global/notes/architecture")
        self.assertEqual(resolved.resolve(), note1.resolve())

        resolved_short = resolve_memory_target(self.aikito_dir, "architecture")
        self.assertEqual(resolved_short.resolve(), note1.resolve())


if __name__ == "__main__":
    unittest.main()
