<#
.SYNOPSIS
  Deploy the NUC runtime by `git pull --ff-only` over ssh (replaces copying files to V:\).

.DESCRIPTION
  Run from the PC dev repo AFTER `git push`. Steps:
    1. Local guard   : this repo's HEAD must be pushed to origin/<Branch>.
    2. Remote guard  : NUC C:\LiveChord must be on <Branch> with no modified tracked files
                       (untracked files such as data\ are fine).
    3. Pull          : `git pull --ff-only` on the NUC (never rebases, never overwrites).
    4. Classify      : backend .py / requirements changed -> restart needed; frontend only -> none.
    5. Restart       : `schtasks /run /tn LiveChordRestart` (NOT restart.bat over ssh, it lands in
                       session 0 and kills the old uvicorn without starting a new one),
                       then poll the site until it answers 200.

  Messages are ASCII on purpose: Windows PowerShell 5.1 reads BOM-less UTF-8 as ANSI.

.EXAMPLE
  .\deploy_nuc.ps1 -DryRun     # show what would change, touch nothing
  .\deploy_nuc.ps1             # pull, ask before restarting if needed
  .\deploy_nuc.ps1 -Yes        # pull and restart without asking (restart interrupts playback)
  .\deploy_nuc.ps1 -NoRestart  # pull only
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$NoRestart,
    [string]$Branch   = 'pc-5080/ai-quality',
    [string]$NucHost  = 'nuc',
    [string]$NucRepo  = 'C:\LiveChord',
    [string]$Url      = 'http://192.168.50.6:8800/',
    [string]$RestartTask = 'LiveChordRestart'
)
# Native tools (git/ssh) write progress to stderr; with 'Stop' PS 5.1 would treat that as an error.
# Success is decided by $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'

function Fail($msg) { Write-Host "ABORT: $msg" -ForegroundColor Red; exit 1 }
function Info($msg) { Write-Host $msg -ForegroundColor Cyan }
function Nuc([string]$gitArgs) {
    # git -C works the same whether the ssh default shell is cmd or PowerShell.
    $out = & ssh $NucHost "git -C $NucRepo $gitArgs" 2>&1
    if ($LASTEXITCODE -ne 0) { Fail "ssh/git failed on NUC: git $gitArgs`n$out" }
    return ($out | Out-String).Trim()
}

# ---- 1. local guard -------------------------------------------------------
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $here
try {
    & git fetch origin $Branch 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "git fetch origin $Branch failed on the PC" }
    $localHead  = (& git rev-parse HEAD).Trim()
    $remoteHead = (& git rev-parse "origin/$Branch").Trim()
    $localBranch = (& git rev-parse --abbrev-ref HEAD).Trim()
    $ahead = (& git rev-list --count "origin/$Branch..HEAD").Trim()
} finally { Pop-Location }

if ($localBranch -ne $Branch) { Write-Host "WARN: PC is on '$localBranch', deploying origin/$Branch anyway." -ForegroundColor Yellow }
if ([int]$ahead -gt 0 -and $localBranch -eq $Branch) { Fail "PC has $ahead unpushed commit(s). Run: git push" }
Info "origin/$Branch = $($remoteHead.Substring(0,8))"

# ---- 2. remote guard ------------------------------------------------------
Info "Checking NUC ($NucHost : $NucRepo) ..."
$nucBranch = Nuc 'rev-parse --abbrev-ref HEAD'
if ($nucBranch -ne $Branch) {
    Fail "NUC is on '$nucBranch', expected '$Branch'. Switch it first (see CLAUDE.md, NUC git rules)."
}
$dirty = Nuc 'status --porcelain --untracked-files=no'
if ($dirty) { Fail "NUC has modified tracked files. Commit them there (or move them to the dev worktree) first:`n$dirty" }
$oldHead = Nuc 'rev-parse HEAD'

Nuc "fetch origin $Branch" | Out-Null
$newHead = Nuc "rev-parse origin/$Branch"
if ($oldHead -eq $newHead) { Info "NUC already at $($newHead.Substring(0,8)). Nothing to deploy."; exit 0 }

$changed = (Nuc "diff --name-only $oldHead $newHead") -split "`r?`n" | Where-Object { $_ }
$needRestart = [bool]($changed | Where-Object {
    ($_ -match '^backend/.+\.py$' -and $_ -notmatch '^backend/tests/') -or $_ -match '^backend/requirements.*\.txt$'
})
# Untracked files on the NUC that sit where an incoming file will land make `git pull` abort.
# Detect that up front (also in -DryRun) instead of failing halfway.
$collide = @()
$paths = @($changed | Where-Object { $_ -notmatch '\s' })
if ($paths.Count -gt 0 -and $paths.Count -le 150) {
    $coll = Nuc ('ls-files --others --exclude-standard -- ' + ($paths -join ' '))
    if ($coll) { $collide = @($coll -split "`r?`n" | Where-Object { $_ }) }
}
if ($collide.Count -gt 0) {
    Write-Host 'ABORT: untracked files on the NUC are in the way of this pull:' -ForegroundColor Red
    foreach ($c in $collide) {
        $win = $c -replace '/', '\'
        Write-Host "  $c"
        Write-Host ('    keep a copy : ssh {0} "ren {1}\{2} {3}.nuc-bak"' -f $NucHost, $NucRepo, $win, (Split-Path $win -Leaf))
    }
    Write-Host 'If the file is NOT already in git with the same content, commit it on the NUC dev worktree first. Then re-run.' -ForegroundColor Yellow
    exit 1
}

$jsCssChanged  = [bool]($changed | Where-Object { $_ -match '^frontend/(js|css)/' })
$htmlChanged   = [bool]($changed | Where-Object { $_ -match '^frontend/[^/]+\.html$' })

Write-Host ("NUC {0} -> {1}: {2} file(s) change" -f $oldHead.Substring(0,8), $newHead.Substring(0,8), $changed.Count)
$changed | Select-Object -First 40 | ForEach-Object { Write-Host "  $_" }
if ($changed.Count -gt 40) { Write-Host "  ... and $($changed.Count - 40) more" }
if ($jsCssChanged -and -not $htmlChanged) {
    Write-Host "WARN: js/css changed but no html changed - did you forget the ?v=N cache-bust bump?" -ForegroundColor Yellow
}
Write-Host ("Backend restart needed: {0}" -f $needRestart)

if ($DryRun) { Info 'DryRun: nothing pulled.'; exit 0 }

# ---- 3. pull --------------------------------------------------------------
Nuc "pull --ff-only origin $Branch" | Out-Null
$now = Nuc 'rev-parse HEAD'
if ($now -ne $newHead) { Fail "NUC HEAD is $($now.Substring(0,8)) after pull, expected $($newHead.Substring(0,8))" }
Info "NUC pulled to $($now.Substring(0,8))."

# ---- 4/5. restart ---------------------------------------------------------
if (-not $needRestart) { Info 'Frontend/docs only: no restart needed. Hard-reload the browser.'; exit 0 }
if ($NoRestart)        { Write-Host 'NoRestart given: backend .py changed, restart the NUC yourself.' -ForegroundColor Yellow; exit 0 }
if (-not $Yes) {
    $a = Read-Host 'Backend changed. Restart NUC now? This briefly interrupts anyone playing (y/N)'
    if ($a -notmatch '^[yY]') { Write-Host 'Skipped restart. Backend still runs the old code.' -ForegroundColor Yellow; exit 0 }
}
Info "Restarting via schtasks $RestartTask ..."
& ssh $NucHost "schtasks /run /tn $RestartTask" 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { Fail 'schtasks failed. Is hitea logged in on the NUC desktop? (interactive task)' }

$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try { if ((Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { $ok = $true; break } } catch { }
}
if ($ok) { Info "NUC is back (HTTP 200) at $Url" } else { Fail "No HTTP 200 from $Url within 60 s. Check the NUC." }
