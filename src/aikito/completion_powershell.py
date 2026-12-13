"""
PowerShell argument completion script generator for Aikito CLI.

Generates a native PowerShell Register-ArgumentCompleter script based on
argparse reflection schema.
"""

import argparse
import json

from .completion_schema import get_cli_schema as _get_schema


def generate_powershell(parser: argparse.ArgumentParser | None = None) -> str:
    """Generate a native PowerShell completion script for aikito."""
    schema = _get_schema(parser)

    top_flags = "@(" + ", ".join(json.dumps(f) for f in sorted(schema["flags"])) + ")"
    top_commands = (
        "@(" + ", ".join(json.dumps(c) for c in sorted(schema["commands"].keys())) + ")"
    )

    # Build commands and subcommands lookup tables for PowerShell
    cmd_sub_dict: dict[str, list[str]] = {}
    cmd_flags_dict: dict[str, list[str]] = {}
    sub_flags_dict: dict[str, list[str]] = {}

    for cmd, data in sorted(schema["commands"].items()):
        subs = sorted(data["subcommands"].keys())
        cmd_sub_dict[cmd] = subs
        cmd_flags_dict[cmd] = sorted(data["flags"])
        for sub, sub_data in sorted(data["subcommands"].items()):
            sub_flags_dict[f"{cmd} {sub}"] = sorted(sub_data["flags"])

    cmd_subs_json = json.dumps(cmd_sub_dict, indent=4)
    cmd_flags_json = json.dumps(cmd_flags_dict, indent=4)
    sub_flags_json = json.dumps(sub_flags_dict, indent=4)

    return f"""# Aikito shell completion for PowerShell.
#
# Installation:
#   Add the following line to your PowerShell profile ($PROFILE):
#     Invoke-Expression (& aikito completion powershell | Out-String)
#
#   To view or edit your profile, run:
#     notepad $PROFILE

$script:AikitoCompleterBlock = {{
    param($wordToComplete, $commandAst, $cursorPosition)

    $topFlags = {top_flags}
    $topCommands = {top_commands}
    $cmdSubs = ConvertFrom-Json @'
{cmd_subs_json}
'@
    $cmdFlags = ConvertFrom-Json @'
{cmd_flags_json}
'@
    $subFlags = ConvertFrom-Json @'
{sub_flags_json}
'@

    $astElements = if ($commandAst.CommandElements) {{ $commandAst.CommandElements }} else {{ $commandAst.Elements }}
    $tokens = @($astElements | ForEach-Object {{ $_.Extent.Text }} | Where-Object {{ $_ -ne $null -and $_.Trim() -ne '' }})
    $count = $tokens.Count

    # If the current word being typed is an empty string or partial word at the end
    $isTypingNewWord = $cursorPosition -gt $commandAst.Extent.EndOffset -or $wordToComplete -eq ''
    $argIndex = if ($isTypingNewWord) {{ $count }} else {{ $count - 1 }}

    $cmd = if ($count -gt 1) {{ $tokens[1] }} else {{ '' }}
    $sub = if ($count -gt 2) {{ $tokens[2] }} else {{ '' }}
    $pair = if ($cmd -and $sub) {{ "$cmd $sub" }} else {{ '' }}

    $results = [System.Collections.ArrayList]::new()

    function Add-Candidate([string]$val, [string]$tooltip) {{
        if ([string]::IsNullOrEmpty($wordToComplete) -or $val.StartsWith($wordToComplete, [System.StringComparison]::OrdinalIgnoreCase)) {{
            $tip = if ($tooltip) {{ $tooltip }} else {{ $val }}
            [void]$results.Add([System.Management.Automation.CompletionResult]::new($val, $val, 'ParameterValue', $tip))
        }}
    }}

    function Invoke-Candidates([string]$category, [string]$query = '') {{
        try {{
            $caller = if ($tokens.Count -gt 0 -and (Test-Path $tokens[0])) {{ $tokens[0] }} else {{ 'aikito' }}
            $candArgs = @('completion', 'candidates', $category)
            if ($query) {{
                $candArgs += $query
            }}
            $raw = if ($caller -like "*.ps1") {{
                $ps = if (Get-Command pwsh -ErrorAction SilentlyContinue) {{ 'pwsh' }} else {{ 'powershell' }}
                & $ps -NoProfile -File $caller @candArgs 2>$null
            }} elseif ($caller -like "*.cmd" -or $caller -like "*.bat") {{
                & cmd /c $caller @candArgs 2>$null
            }} else {{
                & $caller @candArgs 2>$null
            }}
            if ($raw) {{
                $lines = $raw -split "`r?`n" | Where-Object {{ $_ -ne '' }}
                foreach ($line in $lines) {{
                    if ($line -match "^([^\t]+)\t(.*)$") {{
                        Add-Candidate $matches[1] $matches[2]
                    }} else {{
                        Add-Candidate $line $line
                    }}
                }}
            }}
        }} catch {{}}
    }}

    if ($argIndex -le 1) {{
        if ($wordToComplete -like '-*') {{
            foreach ($flag in $topFlags) {{ Add-Candidate $flag $flag }}
        }} else {{
            foreach ($c in $topCommands) {{ Add-Candidate $c "Command: $c" }}
        }}
        return $results
    }}

    if ($argIndex -eq 2) {{
        if ($wordToComplete -like '-*') {{
            if ($cmdFlags.$cmd) {{
                foreach ($f in $cmdFlags.$cmd) {{ Add-Candidate $f $f }}
            }}
        }} else {{
            if ($cmdSubs.$cmd) {{
                foreach ($s in $cmdSubs.$cmd) {{ Add-Candidate $s "Subcommand: $s" }}
            }}
            if ($cmd -in @('adopt', 'init')) {{
                Invoke-Candidates 'paths' $wordToComplete
            }}
        }}
        return $results
    }}

    if ($argIndex -ge 3) {{
        $previous = if ($argIndex -gt 0 -and $argIndex -le $count) {{ $tokens[$argIndex - 1] }} else {{ '' }}
        if ($previous -eq '--project') {{
            Invoke-Candidates 'projects'
            return $results
        }}
        if ($wordToComplete -like '-*') {{
            if ($subFlags.$pair) {{
                foreach ($f in $subFlags.$pair) {{ Add-Candidate $f $f }}
            }}
            if ($cmdFlags.$cmd) {{
                foreach ($f in $cmdFlags.$cmd) {{ Add-Candidate $f $f }}
            }}
            return $results
        }}

        switch -Regex ($pair) {{
            '^(show|edit|rename|rm|remove) memory$' {{
                Invoke-Candidates 'memory-completions'
                break
            }}
            '^(show|edit|rm|remove) inbox$' {{
                Invoke-Candidates 'inbox-completions'
                break
            }}
            '^(show|edit|rm|remove|add) skills?$' {{
                Invoke-Candidates 'skills'
                break
            }}
            '^(show|edit|rm|remove|add) subagents?$' {{
                Invoke-Candidates 'subagents'
                break
            }}
            '^(show|edit|rm|remove|add) mcps?$' {{
                Invoke-Candidates 'mcps'
                break
            }}
            '^(show|edit) instructions$' {{
                Add-Candidate 'global' 'Global instruction'
                Add-Candidate '.' 'Current directory project instruction'
                Invoke-Candidates 'projects'
                break
            }}
            '^maintain memory$' {{
                Add-Candidate 'global' 'Global memory'
                Add-Candidate '.' 'Current directory project memory'
                Invoke-Candidates 'projects'
                break
            }}
            '^show projects?$' {{
                Add-Candidate '.' 'Current directory project'
                Invoke-Candidates 'projects'
                break
            }}
            '^sync project$' {{
                if ($argIndex -eq 3) {{
                    Add-Candidate '.' 'Current directory project'
                    Invoke-Candidates 'projects'
                }} elseif ($argIndex -eq 4) {{
                    Invoke-Candidates 'paths' $wordToComplete
                }}
                break
            }}
            '^init project$' {{
                if ($argIndex -eq 4) {{
                    Invoke-Candidates 'paths' $wordToComplete
                }}
                break
            }}
            '^init workspace$' {{
                Invoke-Candidates 'paths' $wordToComplete
                break
            }}
            '^completion candidates$' {{
                @('projects', 'skills', 'memories', 'subagents', 'mcps', 'inbox', 'paths') | ForEach-Object {{ Add-Candidate $_ $_ }}
                break
            }}
        }}
        return $results
    }}

    return $results
}}

if (-not (Get-Alias aikito -ErrorAction SilentlyContinue)) {{
    $targetCmd = Get-Command aikito.ps1, aikito.exe, aikito.cmd -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $targetCmd) {{
        $targetCmd = Get-Command aikito -CommandType Application -ErrorAction SilentlyContinue
    }}
    if ($targetCmd) {{
        Set-Alias -Name aikito -Value $targetCmd.Source -Scope Global -ErrorAction SilentlyContinue
    }}
}}

$script:AikitoCommandNames = @('aikito', 'aikito.exe', 'aikito.cmd', 'aikito.ps1')
foreach ($cmdName in $script:AikitoCommandNames) {{
    Register-ArgumentCompleter -Native -CommandName $cmdName -ScriptBlock $script:AikitoCompleterBlock
}}
"""
