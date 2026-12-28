<#
  One-shot upgrade, Instagram setup check, metadata refresh, backfill upload, and optional
  AES-256 GPG backup for native Windows videogen installs.

  Run in an elevated PowerShell ON THE WINDOWS VM:
    powershell -ExecutionPolicy Bypass -File .\deploy\windows\upgrade.ps1 `
      [-InstallDir C:\videogen] [-CredsRepo C:\repos\videogen_creds] [-SkipRefresh] [-SkipRetry]
#>
param(
  [string]$InstallDir = "C:\videogen",
  [string]$CredsRepo = "",
  [switch]$DryRunRefresh,
  [switch]$SkipRefresh,
  [switch]$SkipRetry,
  [switch]$SkipBackup
)
$ErrorActionPreference = "Stop"

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Set-EnvValue([string]$File, [string]$Key, [string]$Value) {
  $lines = if (Test-Path $File) { @(Get-Content $File -Encoding UTF8) } else { @() }
  $pattern = "^$([regex]::Escape($Key))="
  $found = $false
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match $pattern) {
      $lines[$i] = "$Key=$Value"
      $found = $true
      break
    }
  }
  if (-not $found) { $lines += "$Key=$Value" }
  Set-Content -Path $File -Value $lines -Encoding UTF8
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$runPs1 = Join-Path $InstallDir "run.ps1"
$envFile = Join-Path $InstallDir ".env"

Step "1. Pull latest videogen code"
Push-Location $repoRoot
try {
  git pull --ff-only
  if ($LASTEXITCODE -ne 0) { throw "git pull failed ($LASTEXITCODE)" }
} finally {
  Pop-Location
}

Step "2. Update install in $InstallDir (preserves .env, topics.yaml, cartoons.yaml, data/)"
& (Join-Path $PSScriptRoot "install.ps1") -InstallDir $InstallDir -SourceDir $repoRoot

Step "3. Ensure Instagram credentials exist in $envFile (prompted securely if missing)"
$hasIgId = (Test-Path $envFile) -and (Select-String -Path $envFile -Pattern "^IG_USER_ID=\S+" -Quiet)
$hasIgTok = (Test-Path $envFile) -and (Select-String -Path $envFile -Pattern "^IG_ACCESS_TOKEN=\S+" -Quiet)
if (-not $hasIgId) {
  $igId = Read-Host "Enter IG_USER_ID (leave blank to skip Instagram)"
  if ($igId.Trim()) { Set-EnvValue $envFile "IG_USER_ID" $igId.Trim() }
}
if (-not $hasIgTok) {
  $sec = Read-Host "Enter fresh IG_ACCESS_TOKEN (hidden; leave blank to skip)" -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try {
    $tok = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
    if ($tok -and $tok.Trim()) { Set-EnvValue $envFile "IG_ACCESS_TOKEN" $tok.Trim() }
  } finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
  }
}

Step "4. Verify credentials and restart scheduled task"
& $runPs1 check
if (Get-ScheduledTask -TaskName "videogen" -ErrorAction SilentlyContinue) {
  Stop-ScheduledTask -TaskName "videogen" -ErrorAction SilentlyContinue
  Start-ScheduledTask -TaskName "videogen"
}

if (-not $SkipRefresh) {
  Step "5. Upgrade titles, descriptions, hashtags & tags on old videos"
  $refreshArgs = @("refresh-metadata")
  if ($DryRunRefresh) { $refreshArgs += "--dry-run" }
  & $runPs1 @refreshArgs
}

if (-not $SkipRetry) {
  Step "6. Backfill unuploaded / skipped / failed old videos (YouTube + Instagram Shorts)"
  & $runPs1 retry-uploads
}

if (-not $SkipBackup -and $CredsRepo) {
  Step "7. Update AES-256 GPG encrypted backup in $CredsRepo"
  if (-not (Get-Command gpg -ErrorAction SilentlyContinue)) {
    throw "gpg is required on PATH to update $CredsRepo"
  }
  $tmp = Join-Path $env:TEMP ("vg_backup_" + [guid]::NewGuid().ToString("N"))
  $tarFile = Join-Path $env:TEMP ("videogen_backup_" + [guid]::NewGuid().ToString("N") + ".tar.gz")
  $outGpg = Join-Path $CredsRepo "videogen_creds_encrypted.tar.gz.gpg"
  try {
    New-Item -ItemType Directory -Force $tmp | Out-Null
    foreach ($f in @(".env", "topics.yaml", "cartoons.yaml", "data\state.json", "data\state_cartoon.json")) {
      $src = Join-Path $InstallDir $f
      if (Test-Path $src) { Copy-Item $src (Join-Path $tmp (Split-Path $f -Leaf)) -Force }
    }
    tar -czf $tarFile -C $tmp .
    if ($LASTEXITCODE -ne 0) { throw "tar failed ($LASTEXITCODE)" }
    gpg --yes --symmetric --cipher-algo AES256 -o $outGpg $tarFile
    if ($LASTEXITCODE -ne 0) { throw "gpg failed ($LASTEXITCODE)" }
    Push-Location $CredsRepo
    try {
      git add videogen_creds_encrypted.tar.gz.gpg
      git commit -m "Update encrypted backup with Instagram token and refreshed state"
      git push origin main
      if ($LASTEXITCODE -ne 0) { throw "git push videogen_creds failed ($LASTEXITCODE)" }
    } finally {
      Pop-Location
    }
  } finally {
    Remove-Item $tmp, $tarFile -Recurse -Force -ErrorAction SilentlyContinue
  }
} elseif (-not $SkipBackup) {
  Write-Host "`nSkipping GPG backup (pass -CredsRepo <path-to-videogen_creds> to update it)." -ForegroundColor Yellow
}

Write-Host "`nDone." -ForegroundColor Green
