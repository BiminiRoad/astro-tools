<#
.SYNOPSIS
    Builds or updates nina_index.yaml inside NINA_SESSIONS for fast remote sync.

.DESCRIPTION
    Scans dated session folders (YYYY-MM-DD) and their LIGHT / FLAT subfolders
    on the local Starfront machine and writes a human-readable YAML index
    (nina_index.yaml) at the root of NINA_SESSIONS.

    sync_starfront.py on the Mac reads this single file over SMB instead of
    walking thousands of remote files across Tailscale.

    Works on Windows PowerShell 5.1 and PowerShell 7+ with zero dependencies.
    Safe to run manually, via Windows Task Scheduler, or as a NINA Advanced
    Sequencer "External Script" instruction at the end of a sequence.

.EXAMPLE
    .\build_nina_index.ps1 -SessionsDir "D:\NINA_Backup\NINA_SESSIONS"

.EXAMPLE
    # Run from inside NINA_Backup or NINA_SESSIONS (auto-detects folder)
    .\build_nina_index.ps1
#>

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$SessionsDir = "",

    [Parameter()]
    [string]$OutputFile = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Auto-detect NINA_SESSIONS if not passed explicitly
if ([string]::IsNullOrWhiteSpace($SessionsDir)) {
    $cwd = (Get-Location).Path
    if (Test-Path -LiteralPath (Join-Path $cwd "NINA_SESSIONS") -PathType Container) {
        $SessionsDir = Join-Path $cwd "NINA_SESSIONS"
    }
    elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot "NINA_SESSIONS") -PathType Container) {
        $SessionsDir = Join-Path $PSScriptRoot "NINA_SESSIONS"
    }
    else {
        $SessionsDir = $cwd
    }
}

$SessionsDir = (Resolve-Path -LiteralPath $SessionsDir).Path

if ([string]::IsNullOrWhiteSpace($OutputFile)) {
    $OutputFile = Join-Path $SessionsDir "nina_index.yaml"
}

$fitsExtensions = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
[void]$fitsExtensions.Add(".fits")
[void]$fitsExtensions.Add(".fit")
[void]$fitsExtensions.Add(".fts")

$sessionDateRegex = [regex]'^\d{4}-\d{2}-\d{2}$'
$unixEpoch = [datetime]::SpecifyKind([datetime]'1970-01-01T00:00:00', [System.DateTimeKind]::Utc)

function Format-YamlString {
    param($Value)
    if ($null -eq $Value) {
        return "null"
    }
    $str = [string]$Value
    $escaped = $str.Replace('\', '\\').Replace('"', '\"').Replace("`r", '\r').Replace("`n", '\n').Replace("`t", '\t')
    return '"' + $escaped + '"'
}

function Find-SubDir {
    param(
        [System.IO.DirectoryInfo]$Parent,
        [string[]]$Candidates
    )
    foreach ($dir in $Parent.EnumerateDirectories()) {
        foreach ($cand in $Candidates) {
            if ($dir.Name.Equals($cand, [System.StringComparison]::OrdinalIgnoreCase)) {
                return $dir
            }
        }
    }
    return $null
}

function Get-FitsEntries {
    param(
        [System.IO.DirectoryInfo]$BaseDir
    )
    $list = New-Object 'System.Collections.Generic.List[object]'
    if ($null -eq $BaseDir) {
        return $list
    }

    $baseFull = $BaseDir.FullName.TrimEnd('\', '/')
    $prefixLen = $baseFull.Length + 1

    # Iterative stack walk so we can skip hidden dot-directories and rejected folders cleanly
    $excludedDirs = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    [void]$excludedDirs.Add("rejected")
    [void]$excludedDirs.Add("reject")
    [void]$excludedDirs.Add("rejects")

    $stack = New-Object 'System.Collections.Generic.Stack[System.IO.DirectoryInfo]'
    $stack.Push($BaseDir)

    while ($stack.Count -gt 0) {
        $current = $stack.Pop()

        try {
            foreach ($sub in $current.EnumerateDirectories()) {
                if (-not $sub.Name.StartsWith('.') -and -not $excludedDirs.Contains($sub.Name)) {
                    $stack.Push($sub)
                }
            }
        }
        catch {
            Write-Warning "Could not enumerate subdirectories in $($current.FullName): $_"
        }

        try {
            foreach ($file in $current.EnumerateFiles()) {
                if ($file.Name.StartsWith('.')) {
                    continue
                }
                if (-not $fitsExtensions.Contains($file.Extension)) {
                    continue
                }
                $relPath = $file.FullName.Substring($prefixLen).Replace('\', '/')
                $mtime = [int64][Math]::Floor(($file.LastWriteTimeUtc - $unixEpoch).TotalSeconds)
                $entry = [PSCustomObject]@{
                    rel   = $relPath
                    size  = [int64]$file.Length
                    mtime = $mtime
                }
                $list.Add($entry)
            }
        }
        catch {
            Write-Warning "Could not enumerate files in $($current.FullName): $_"
        }
    }

    if ($list.Count -gt 1) {
        return @($list | Sort-Object -Property rel)
    }
    return $list
}

$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
Write-Host "Scanning NINA_SESSIONS: $SessionsDir"

$rootInfo = New-Object System.IO.DirectoryInfo($SessionsDir)
$sessionDirs = @($rootInfo.EnumerateDirectories() | Where-Object { $sessionDateRegex.IsMatch($_.Name) } | Sort-Object -Property Name)

$sb = New-Object System.Text.StringBuilder
$generatedAt = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")

[void]$sb.AppendLine("version: 1")
[void]$sb.AppendLine("generated_at: $(Format-YamlString $generatedAt)")
[void]$sb.AppendLine("hostname: $(Format-YamlString ([System.Environment]::MachineName))")
[void]$sb.AppendLine("root: $(Format-YamlString $SessionsDir)")

$totalLights = 0
$totalFlats = 0
$totalDarks = 0

if ($sessionDirs.Count -eq 0) {
    [void]$sb.AppendLine("sessions: {}")
}
else {
    [void]$sb.AppendLine("sessions:")
    foreach ($sessDir in $sessionDirs) {
        $lightDir = Find-SubDir -Parent $sessDir -Candidates @("LIGHT", "LIGHTS")
        $flatDir  = Find-SubDir -Parent $sessDir -Candidates @("FLAT", "FLATS")
        $darkDir  = Find-SubDir -Parent $sessDir -Candidates @("DARK", "DARKS")

        $lights = @(Get-FitsEntries -BaseDir $lightDir)
        $flats  = @(Get-FitsEntries -BaseDir $flatDir)
        $darks  = @(Get-FitsEntries -BaseDir $darkDir)

        $totalLights += $lights.Count
        $totalFlats  += $flats.Count
        $totalDarks  += $darks.Count

        $lightDirYaml = if ($null -ne $lightDir) { Format-YamlString $lightDir.Name } else { "null" }
        $flatDirYaml  = if ($null -ne $flatDir)  { Format-YamlString $flatDir.Name }  else { "null" }
        $darkDirYaml  = if ($null -ne $darkDir)  { Format-YamlString $darkDir.Name }  else { "null" }

        [void]$sb.AppendLine("  $(Format-YamlString $sessDir.Name):")
        [void]$sb.AppendLine("    light_dir: $lightDirYaml")
        [void]$sb.AppendLine("    flat_dir: $flatDirYaml")
        [void]$sb.AppendLine("    dark_dir: $darkDirYaml")

        if ($lights.Count -eq 0) {
            [void]$sb.AppendLine("    lights: []")
        }
        else {
            [void]$sb.AppendLine("    lights:")
            foreach ($item in $lights) {
                [void]$sb.AppendLine("      - {rel: $(Format-YamlString $item.rel), size: $($item.size), mtime: $($item.mtime)}")
            }
        }

        if ($flats.Count -eq 0) {
            [void]$sb.AppendLine("    flats: []")
        }
        else {
            [void]$sb.AppendLine("    flats:")
            foreach ($item in $flats) {
                [void]$sb.AppendLine("      - {rel: $(Format-YamlString $item.rel), size: $($item.size), mtime: $($item.mtime)}")
            }
        }

        if ($darks.Count -eq 0) {
            [void]$sb.AppendLine("    darks: []")
        }
        else {
            [void]$sb.AppendLine("    darks:")
            foreach ($item in $darks) {
                [void]$sb.AppendLine("      - {rel: $(Format-YamlString $item.rel), size: $($item.size), mtime: $($item.mtime)}")
            }
        }
    }
}

# Write UTF-8 without BOM atomically via .tmp file
$tmpFile = "$OutputFile.tmp"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($tmpFile, $sb.ToString(), $utf8NoBom)
Move-Item -LiteralPath $tmpFile -Destination $OutputFile -Force

$stopwatch.Stop()
$outSizeKB = [Math]::Round((Get-Item -LiteralPath $OutputFile).Length / 1KB, 1)

Write-Host ("Indexed {0} session(s): {1} light(s), {2} flat(s), {3} dark(s) in {4:N2}s" -f `
    $sessionDirs.Count, $totalLights, $totalFlats, $totalDarks, $stopwatch.Elapsed.TotalSeconds)
Write-Host "Wrote: $OutputFile ($outSizeKB KB)"
