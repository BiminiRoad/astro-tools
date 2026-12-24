<#
.SYNOPSIS
    Backs up N.I.N.A. configuration/sequences to S: (copy), moves captured
    NINA_SESSIONS off C: onto S: (freeing the 500 GB NVMe), and rebuilds
    nina_index.yaml for fast remote sync from macOS.
#>

$SourceRoot      = "C:\Users\AstroAdmin\Documents\N.I.N.A"
$DestRoot        = "S:\NINA_Backup"
$SourceSessions  = Join-Path $SourceRoot "NINA_SESSIONS"
$DestSessions    = Join-Path $DestRoot "NINA_SESSIONS"
$IndexScript     = "S:\Scripts\build_nina_index.ps1"
$LogFile         = "S:\Scripts\sync_log.txt"
$TsApiBase       = "http://localhost:8188/ts/v0"
$TsProfileId     = "895050f9-dab7-48d2-867a-0cdfd4727e93"

# Verify T7 drive is connected
if (-not (Test-Path "S:\")) {
    Write-Warning "Target drive S: not mounted! Subframes remain safely on internal NVMe."
    exit 0
}

Write-Output "T7 detected. Starting synchronization at $(Get-Date)..."

# 1. COPY non-session NINA files (sequences, templates, profiles, horizon files, etc.)
#    Exclude NINA_SESSIONS so config/sequence files remain intact on C:
robocopy $SourceRoot $DestRoot /E /XO /FFT /R:2 /W:3 /NP /XD "NINA_SESSIONS" /XF "*.tmp" "*.crdownload" /LOG+:$LogFile
$rcConfig = $LASTEXITCODE
if ($rcConfig -ge 8) {
    Write-Error "Robocopy (NINA config backup) failed with exit code $rcConfig. Check $LogFile."
    exit $rcConfig
}

# 2. MOVE only NINA_SESSIONS from C: to S: (frees 500 GB NVMe buffer; never touches config files)
if (Test-Path -LiteralPath $SourceSessions) {
    robocopy $SourceSessions $DestSessions /E /MOVE /FFT /R:2 /W:3 /NP /XF "*.tmp" "*.crdownload" /LOG+:$LogFile
    $rcSessions = $LASTEXITCODE

    if ($rcSessions -ge 8) {
        Write-Error "Robocopy (NINA_SESSIONS move) failed with exit code $rcSessions. Check $LogFile."
        exit $rcSessions
    }

    # Robocopy /MOVE skips files that are already identical ("Same") on S:, leaving
    # older pre-switch duplicates behind on C:. Remove any remaining file on C: ONLY
    # if the exact relative path exists on S: with the same byte size.
    if (Test-Path -LiteralPath $SourceSessions) {
        $srcRootFull = (Resolve-Path -LiteralPath $SourceSessions).Path.TrimEnd('\')
        $removedDupes = 0
        foreach ($srcFile in @(Get-ChildItem -LiteralPath $SourceSessions -File -Recurse)) {
            $relPath  = $srcFile.FullName.Substring($srcRootFull.Length + 1)
            $destFile = Join-Path $DestSessions $relPath
            if (Test-Path -LiteralPath $destFile -PathType Leaf) {
                $destItem = Get-Item -LiteralPath $destFile
                if ($srcFile.Length -gt 0 -and $srcFile.Length -eq $destItem.Length) {
                    Remove-Item -LiteralPath $srcFile.FullName -Force
                    $removedDupes++
                }
            }
        }
        if ($removedDupes -gt 0) {
            Write-Output "Removed $removedDupes already-backed-up duplicate file(s) from $SourceSessions."
        }

        # Prune any empty subdirectories left inside C:\...\NINA_SESSIONS
        $subDirs = @(Get-ChildItem -LiteralPath $SourceSessions -Directory -Recurse | Sort-Object { $_.FullName.Length } -Descending)
        foreach ($d in $subDirs) {
            if (@(Get-ChildItem -LiteralPath $d.FullName -Force).Count -eq 0) {
                Remove-Item -LiteralPath $d.FullName -Force
            }
        }
    }

    # Recreate NINA_SESSIONS root folder if /MOVE removed it when empty
    if (-not (Test-Path -LiteralPath $SourceSessions)) {
        New-Item -ItemType Directory -Path $SourceSessions | Out-Null
    }
}
else {
    Write-Output "No local NINA_SESSIONS folder found at $SourceSessions; skipping session move."
}

# 3. Back up Target Scheduler SQLite database to S: (read-only grading lookup on Mac)
$TsDbCandidates = @(
    (Join-Path $env:LOCALAPPDATA "NINA\SchedulerPlugin\schedulerdb.sqlite"),
    "C:\Users\AstroAdmin\AppData\Local\NINA\SchedulerPlugin\schedulerdb.sqlite"
)
$TsDbSource = $TsDbCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if ($TsDbSource) {
    $TsDbDest = Join-Path $DestRoot "schedulerdb.sqlite"
    try {
        Copy-Item -LiteralPath $TsDbSource -Destination "$TsDbDest.tmp" -Force
        Move-Item -LiteralPath "$TsDbDest.tmp" -Destination $TsDbDest -Force

        # Keep WAL/SHM sidecar files in sync (or remove stale ones if absent on C:)
        foreach ($suffix in @("-wal", "-shm")) {
            $srcSidecar  = "$TsDbSource$suffix"
            $destSidecar = "$TsDbDest$suffix"
            if (Test-Path -LiteralPath $srcSidecar -PathType Leaf) {
                Copy-Item -LiteralPath $srcSidecar -Destination "$destSidecar.tmp" -Force
                Move-Item -LiteralPath "$destSidecar.tmp" -Destination $destSidecar -Force
            }
            elseif (Test-Path -LiteralPath $destSidecar -PathType Leaf) {
                Remove-Item -LiteralPath $destSidecar -Force
            }
        }
        Write-Output "Backed up Target Scheduler database to $TsDbDest."
    }
    catch {
        Write-Warning "Could not back up Target Scheduler database ($TsDbSource): $_"
    }
}
else {
    Write-Output "Target Scheduler database not found; skipping DB backup."
}

# 4. Snapshot tonight's Target Scheduler preview JSON to S: (if NINA API is running)
$TsPreviewUrl  = "$TsApiBase/profiles/$TsProfileId/preview"
$TsPreviewDest = Join-Path $DestRoot "ts_preview.json"
try {
    $resp = Invoke-WebRequest -Uri $TsPreviewUrl -Headers @{ Accept = "application/json" } -TimeoutSec 15 -UseBasicParsing
    if ($resp.StatusCode -eq 200 -and -not [string]::IsNullOrWhiteSpace($resp.Content)) {
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText("$TsPreviewDest.tmp", $resp.Content, $utf8NoBom)
        Move-Item -LiteralPath "$TsPreviewDest.tmp" -Destination $TsPreviewDest -Force
        Write-Output "Saved Target Scheduler preview snapshot to $TsPreviewDest."
    }
}
catch {
    Write-Warning "Could not fetch Target Scheduler preview ($TsPreviewUrl): $_"
}

# 5. Rebuild nina_index.yaml on S: for fast Mac sync
if (Test-Path -LiteralPath $IndexScript) {
    & $IndexScript -SessionsDir $DestSessions
}
else {
    Write-Warning "Index script not found: $IndexScript"
}

Write-Output "Sync and index update finished successfully at $(Get-Date)."
exit 0
