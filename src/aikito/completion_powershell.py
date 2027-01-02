"""
PowerShell argument completion script generator for Aikito CLI.

Generates a native PowerShell Register-ArgumentCompleter script based on
argparse reflection schema.
"""

import argparse
import json

from .completion_schema import (
    COMPLETION_CANDIDATE_CATEGORIES,
    flatten_cli_schema,
)
from .completion_schema import get_cli_schema as _get_schema


def generate_powershell(parser: argparse.ArgumentParser | None = None) -> str:
    """Generate a native PowerShell completion script for aikito."""
    schema = _get_schema(parser)
    subcommands_by_path, flags_by_path = flatten_cli_schema(schema)

    top_flags = "@(" + ", ".join(json.dumps(f) for f in sorted(schema["flags"])) + ")"
    top_commands = (
        "@(" + ", ".join(json.dumps(c) for c in sorted(schema["commands"].keys())) + ")"
    )
    candidate_categories = (
        "@(" + ", ".join(f"'{c}'" for c in COMPLETION_CANDIDATE_CATEGORIES) + ")"
    )

    path_subs_dict = {
        " ".join(path): subs for path, subs in sorted(subcommands_by_path.items())
    }
    path_flags_dict = {
        " ".join(path): flags for path, flags in sorted(flags_by_path.items())
    }

    path_subs_json = json.dumps(path_subs_dict, indent=4)
    path_flags_json = json.dumps(path_flags_dict, indent=4)

    return f"""# Aikito shell completion for PowerShell.
#
# Installation:
#   Add the following lines to your PowerShell profile ($PROFILE):
#     $aikitoCompletion = aikito completion powershell 2>$null | Out-String
#     if ($aikitoCompletion) {{ Invoke-Expression $aikitoCompletion }}
#
#   To view or edit your profile, run:
#     notepad $PROFILE

$script:AikitoCompleterBlock = {{
    param($wordToComplete, $commandAst, $cursorPosition)

    $topFlags = {top_flags}
    $topCommands = {top_commands}
    $pathSubs = ConvertFrom-Json @'
{path_subs_json}
'@
    $pathFlags = ConvertFrom-Json @'
{path_flags_json}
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

    function Get-MapValue($map, [string]$key) {{
        $prop = $map.PSObject.Properties[$key]
        if ($null -ne $prop) {{ return $prop.Value }}
        return $null
    }}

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

    $previous = if ($argIndex -gt 0 -and $argIndex -le $count) {{ $tokens[$argIndex - 1] }} else {{ '' }}
    if ($previous -eq '--project') {{
        Invoke-Candidates 'projects'
        return $results
    }}

    $pathPrefixes = [System.Collections.ArrayList]::new()
    $acc = ''
    for ($i = 1; $i -lt $argIndex -and $i -lt $count; $i++) {{
        $tok = $tokens[$i]
        if ($tok -like '-*') {{ break }}
        $acc = if ($acc) {{ "$acc $tok" }} else {{ $tok }}
        [void]$pathPrefixes.Add($acc)
    }}

    if ($wordToComplete -like '-*') {{
        for ($i = $pathPrefixes.Count - 1; $i -ge 0; $i--) {{
            $flags = Get-MapValue $pathFlags $pathPrefixes[$i]
            if ($flags) {{
                foreach ($f in $flags) {{ Add-Candidate $f $f }}
                return $results
            }}
        }}
        return $results
    }}

    if ($pathPrefixes.Count -eq ($argIndex - 1) -and $acc) {{
        $subs = Get-MapValue $pathSubs $acc
        if ($subs) {{
            foreach ($s in $subs) {{ Add-Candidate $s "Subcommand: $s" }}
            return $results
        }}
    }}

    if ($argIndex -eq 2) {{
        if ($cmd -eq 'adopt') {{
            Invoke-Candidates 'paths' $wordToComplete
        }}
        return $results
    }}

    if ($argIndex -ge 3) {{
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
                {candidate_categories} | ForEach-Object {{ Add-Candidate $_ $_ }}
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
