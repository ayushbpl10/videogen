<#
  Redeploy videogen to a remote Windows VM over SSH using settings from an env file
  (default: .env.deploy, which is gitignored via .env.*).

  Uses SSH key auth (DEPLOY_SSH_KEY) or interactive SSH prompt. Never stores plaintext passwords.

  Usage:
    powershell -ExecutionPolicy Bypass -File .\deploy\windows\redeploy-ssh.ps1
    powershell -ExecutionPolicy Bypass -File .\deploy\windows\redeploy-ssh.ps1 -EnvFile .env.deploy -SyncEnvFile C:\path\to\vm.env -RunRefresh -RunRetry
    powershell -ExecutionPolicy Bypass -File .\deploy\windows\redeploy-ssh.ps1 -DryRun
#>
param(
  [string]$EnvFile = "",
  [string]$SyncEnvFile = "",
  [ValidateSet("main", "cartoon", "both")][string]$Pipeline = "both",
  [switch]$RunRefresh,
  [switch]$RunRetry,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $EnvFile) { $EnvFile = Join-Path $repoRoot ".env.deploy" }
if (-not (Test-Path $EnvFile)) {
  throw "Deploy env file not found: $EnvFile`nCopy deploy\windows\redeploy.env.example to .env.deploy and fill in DEPLOY_HOST."
}

function Read-DotEnv([string]$Path) {
  $map = @{}
  foreach ($raw in (Get-Content -Path $Path -Encoding UTF8)) {
    $line = $raw.Trim()
    if (-not $line -or $line.StartsWith("#") -or ($line -notmatch "=")) { continue }
    $k, $v = $line.Split("=", 2)
    $map[$k.Trim()] = $v.Trim().Trim('"').Trim("'")
  }
  return $map
}

function Escape-PS([string]$Value) {
  return $Value.Replace("'", "''")
}

$cfg = Read-DotEnv $EnvFile
$hostName = $cfg["DEPLOY_HOST"]
if (-not $hostName) { throw "DEPLOY_HOST is required in $EnvFile" }
$user = if ($cfg["DEPLOY_USER"]) { $cfg["DEPLOY_USER"] } else { "Administrator" }
$port = if ($cfg["DEPLOY_PORT"]) { $cfg["DEPLOY_PORT"] } else { "22" }
$sshKey = $cfg["DEPLOY_SSH_KEY"]
$remoteRepo = if ($cfg["DEPLOY_REPO"]) { $cfg["DEPLOY_REPO"] } else { "C:\videogen-src\repo" }
$installDir = if ($cfg["DEPLOY_INSTALL_DIR"]) { $cfg["DEPLOY_INSTALL_DIR"] } else { "C:\videogen" }
$branch = if ($cfg["DEPLOY_BRANCH"]) { $cfg["DEPLOY_BRANCH"] } else { "main" }

$sshArgs = @("-p", $port)
$scpArgs = @("-P", $port)
if ($sshKey) {
  $sshArgs += @("-i", $sshKey)
  $scpArgs += @("-i", $sshKey)
}
$target = "$user@$hostName"

if ($SyncEnvFile) {
  if (-not (Test-Path $SyncEnvFile)) { throw "SyncEnvFile not found: $SyncEnvFile" }
  $remoteEnvScp = ($installDir.TrimEnd("\") + "\.env").Replace("\", "/")
  Write-Host "`n==> Syncing env file to ${target}:$remoteEnvScp" -ForegroundColor Cyan
  if ($DryRun) {
    Write-Host "[DRY RUN] scp $($scpArgs -join ' ') `"$SyncEnvFile`" `"${target}:$remoteEnvScp`""
  } else {
    & scp @scpArgs $SyncEnvFile "${target}:$remoteEnvScp"
    if ($LASTEXITCODE -ne 0) { throw "scp failed ($LASTEXITCODE)" }
  }
}

$rRepo = Escape-PS $remoteRepo
$rInst = Escape-PS $installDir
$rBranch = Escape-PS $branch
$rEnvPath = Escape-PS ($installDir.TrimEnd("\") + "\.env")
$rRunPs1 = Escape-PS ($installDir.TrimEnd("\") + "\run.ps1")

$lines = @(
  "`$ErrorActionPreference = 'Stop'",
  "Write-Host '==> Pulling $rBranch in $rRepo' -ForegroundColor Cyan",
  "Set-Location '$rRepo'",
  "git pull origin '$rBranch'",
  "if (`$LASTEXITCODE -ne 0) { throw 'git pull failed' }",
  "Write-Host '==> Running install.ps1' -ForegroundColor Cyan",
  "& '.\deploy\windows\install.ps1' -InstallDir '$rInst' -SourceDir '$rRepo'",
  "if (Test-Path '$rEnvPath') { icacls '$rEnvPath' /inheritance:r /grant:r 'Administrators:F' 'SYSTEM:F' | Out-Null }",
  "Write-Host '==> Checking credentials' -ForegroundColor Cyan",
  "& '$rRunPs1' check",
  "Write-Host '==> Restarting scheduled task videogen' -ForegroundColor Cyan",
  "if (Get-ScheduledTask -TaskName 'videogen' -ErrorAction SilentlyContinue) { Stop-ScheduledTask videogen -ErrorAction SilentlyContinue; Start-ScheduledTask videogen }"
)

$profiles = switch ($Pipeline) {
  "main" { @("main") }
  "cartoon" { @("cartoon") }
  default { @("main", "cartoon") }
}
if ($RunRefresh) {
  foreach ($p in $profiles) {
    $lines += "Write-Host '==> refresh-metadata ($p)' -ForegroundColor Cyan"
    $lines += "& '$rRunPs1' refresh-metadata --pipeline $p"
  }
}
if ($RunRetry) {
  foreach ($p in $profiles) {
    $lines += "Write-Host '==> retry-uploads ($p)' -ForegroundColor Cyan"
    $lines += "& '$rRunPs1' retry-uploads --pipeline $p"
  }
}
$lines += "Write-Host '==> Redeploy complete.' -ForegroundColor Green"

$remoteScript = $lines -join "; "
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($remoteScript))

Write-Host "`n==> Redeploying to $target ($remoteRepo -> $installDir, branch: $branch)" -ForegroundColor Cyan
if ($DryRun) {
  Write-Host "[DRY RUN] Remote PowerShell:" -ForegroundColor Yellow
  $lines | ForEach-Object { Write-Host "  $_" }
  exit 0
}

& ssh @sshArgs $target "powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
if ($LASTEXITCODE -ne 0) { throw "SSH redeploy failed ($LASTEXITCODE)" }
Write-Host "`nDone." -ForegroundColor Green
