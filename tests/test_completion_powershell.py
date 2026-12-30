import unittest

from aikito import cli as AIKITO_CLI
from aikito.completion import generate_powershell
from aikito.completion_powershell import generate_powershell as gen_pwsh_direct


class AikitoCompletionPowerShellTest(unittest.TestCase):
    def test_generate_powershell_structure(self) -> None:
        parser = AIKITO_CLI.build_parser()
        script = generate_powershell(parser)

        # Completer registration
        self.assertIn(
            "Register-ArgumentCompleter -Native -CommandName $cmdName", script
        )
        self.assertIn("$script:AikitoCommandNames", script)
        self.assertIn("param($wordToComplete, $commandAst, $cursorPosition)", script)

        # Commands and flags
        self.assertIn('"show"', script)
        self.assertIn('"sync"', script)
        self.assertIn('"doctor"', script)
        self.assertIn('"completion"', script)
        self.assertIn('"--version"', script)

        # Subcommand mappings
        self.assertIn('"show memory"', script)
        self.assertIn('"show skill"', script)
        self.assertIn('"sync project"', script)
        self.assertIn('"init workspace"', script)

        # Dynamic completions
        self.assertIn("memory-completions", script)
        self.assertIn("inbox-completions", script)
        self.assertIn("skills", script)
        self.assertIn("projects", script)
        self.assertIn("subagents", script)
        self.assertIn("mcps", script)
        self.assertIn("'^(show|edit|rm|remove|add) skills?$'", script)
        self.assertIn("'^(show|edit|rm|remove|add) subagents?$'", script)
        self.assertIn("'^(show|edit|rm|remove|add) mcps?$'", script)

        # AST extraction fix and platform guards
        self.assertIn("$commandAst.CommandElements", script)
        self.assertIn("Set-Alias -Name aikito", script)
        self.assertIn("Get-Command pwsh", script)
        self.assertIn("aikito.exe", script)

    def test_direct_generator_matches_wrapper(self) -> None:
        parser = AIKITO_CLI.build_parser()
        self.assertEqual(generate_powershell(parser), gen_pwsh_direct(parser))

    def test_powershell_profile_install_instructions_included(self) -> None:
        script = generate_powershell()
        self.assertIn(
            "$aikitoCompletion = aikito completion powershell 2>$null | Out-String",
            script,
        )
        self.assertIn(
            "if ($aikitoCompletion) { Invoke-Expression $aikitoCompletion }", script
        )
        self.assertIn("$PROFILE", script)

    def test_powershell_forwards_word_to_complete_for_paths(self) -> None:
        script = generate_powershell()
        self.assertIn(
            "function Invoke-Candidates([string]$category, [string]$query = '')", script
        )
        self.assertIn("$candArgs += $query", script)
        self.assertEqual(script.count("Invoke-Candidates 'paths' $wordToComplete"), 4)
        self.assertNotIn("Invoke-Candidates 'paths'\n", script)

    def test_powershell_depth_three_and_no_suppressed_or_init_path_leak(self) -> None:
        script = generate_powershell()
        self.assertIn('"remote key"', script)
        self.assertIn('"remote key recover"', script)
        self.assertIn('"remote credential"', script)
        self.assertIn('"remote credential set"', script)
        self.assertIn('"--file-storage"', script)
        self.assertIn('"--keychain"', script)
        self.assertNotIn("$cmd -in @('adopt', 'init')", script)
        self.assertIn("$cmd -eq 'adopt'", script)
        # Ensure --endpoint does not appear in remote bind flags JSON block
        bind_idx = script.index('"remote bind": [')
        bind_end = script.index("]", bind_idx)
        bind_block = script[bind_idx:bind_end]
        self.assertNotIn('"--endpoint"', bind_block)
        self.assertNotIn('"--color"', bind_block)


if __name__ == "__main__":
    unittest.main()
