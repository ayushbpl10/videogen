<#
  Redeploy and operate videogen on a remote Windows VM over SSH using settings from an env file
  (default: .env.deploy, which is gitignored via .env.*).

  Uses SSH key auth (DEPLOY_SSH_KEY) or interactive SSH prompt. Never stores plaintext passwords.

  Examples:
    # Full redeploy + compress large Shorts + enable IG on old cartoon Shorts + refresh + backfill
    .\deploy\windows\redeploy-ssh.ps1 -All

    # Refresh YouTube titles/descriptions/hashtags for both channels
    .\deploy\windows\redeploy-ssh.ps1 -RunRefresh -Pipeline both

    # Sync local .env, redeploy, and update encrypted backup in videogen_creds
    .\deploy\windows\redeploy-ssh.ps1 -SyncEnvFile C:\path\to\vm.env -UpdateBackup

    # Preview generated remote PowerShell without connecting
    .\deploy\windows\redeploy-ssh.ps1 -All -UpdateBackup -DryRun
#>
param(
  [string]$EnvFile = "",
  [string]$SyncEnvFile = "",
  [string]$CredsRepo = "",
  [int]$MaxMb = 7,
  [ValidateSet("main", "cartoon", "both")][string]$Pipeline = "both",
  [switch]$CompressLarge,
  [switch]$EnableCartoonIg,
  [switch]$RunRefresh,
  [switch]$RunRetry,
  [switch]$UpdateBackup,
  [switch]$All,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"

if ($All) {
  $CompressLarge = $true
  $EnableCartoonIg = $true
  $RunRefresh = $true
  $RunRetry = $true
}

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
if (-not $CredsRepo) { $CredsRepo = $cfg["DEPLOY_CREDS_REPO"] }
if (-not $CredsRepo) { $CredsRepo = "C:\videogen-src\videogen_creds" }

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
$rInst = Escape-PS $installDir.TrimEnd("\")
$rBranch = Escape-PS $branch
$rEnvPath = Escape-PS ($installDir.TrimEnd("\") + "\.env")
$rRunPs1 = Escape-PS ($installDir.TrimEnd("\") + "\run.ps1")
$rCreds = Escape-PS $CredsRepo.TrimEnd("\")

$lines = @(
  "`$ErrorActionPreference = 'Stop'",
  "`$ProgressPreference = 'SilentlyContinue'",
  "Remove-Item (Join-Path `$env:TEMP 'vg_verify.tar.gz') -Force -ErrorAction SilentlyContinue",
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

if ($CompressLarge) {
  $lines += "Write-Host '==> Compressing short.mp4 files over $MaxMb MB' -ForegroundColor Cyan"
  $lines += "`$ff = '$rInst\bin\ffmpeg.exe'"
  $lines += "`$limit = $MaxMb * 1MB"
  $lines += "Get-ChildItem '$rInst\data\library\*\short.mp4' -ErrorAction SilentlyContinue | Where-Object { `$_.Length -gt `$limit } | ForEach-Object { `$in = `$_.FullName; `$tmp = `"`$in.ig.mp4`"; `$mb = [math]::Round(`$_.Length/1MB,1); Write-Host `"  Compressing `$mb MB: `$(`$_.Directory.Name)`"; & `$ff -y -loglevel error -i `$in -c:v libx264 -preset medium -crf 29 -maxrate 1500k -bufsize 3000k -pix_fmt yuv420p -c:a aac -b:a 96k -ar 48000 -movflags +faststart `$tmp; if (`$LASTEXITCODE -eq 0 -and (Test-Path `$tmp) -and (Get-Item `$tmp).Length -lt `$_.Length) { Move-Item `$tmp `$in -Force; Write-Host `"    -> `$([math]::Round((Get-Item `$in).Length/1MB,1)) MB`" -ForegroundColor Green } else { Remove-Item `$tmp -Force -ErrorAction SilentlyContinue } }"
}

if ($EnableCartoonIg) {
  $lines += "Write-Host '==> Enabling instagram target on old cartoon Shorts' -ForegroundColor Cyan"
  $lines += "Get-ChildItem '$rInst\data\library\*\meta.json' -ErrorAction SilentlyContinue | ForEach-Object { `$m = Get-Content `$_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json; if (`$m.kind -eq 'cartoon' -and `$m.format -ne 'long' -and (`$m.targets -notcontains 'instagram')) { `$m.targets = @(`$m.targets) + 'instagram'; `$m | ConvertTo-Json -Depth 10 | Set-Content `$_.FullName -Encoding UTF8; Write-Host `"  Enabled IG: `$(`$_.Directory.Name)`" } }"
}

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
if ($UpdateBackup) {
  $lines += "Write-Host '==> Updating AES-256 GPG backup in $rCreds' -ForegroundColor Cyan"
  $lines += "`$gpg = if (Get-Command gpg -ErrorAction SilentlyContinue) { 'gpg' } else { 'C:\Program Files\Git\usr\bin\gpg.exe' }"
  $lines += "`$tmp = Join-Path `$env:TEMP 'vg_backup'; `$tar = Join-Path `$env:TEMP 'videogen_backup.tar.gz'"
  $lines += "Remove-Item `$tmp, `$tar -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force `$tmp | Out-Null"
  $lines += "foreach (`$f in @('.env','topics.yaml','cartoons.yaml','data\state.json','data\state_cartoon.json')) { `$s = Join-Path '$rInst' `$f; if (Test-Path `$s) { Copy-Item `$s (Join-Path `$tmp (Split-Path `$f -Leaf)) -Force } }"
  $lines += "tar -czf `$tar -C `$tmp ."
  $lines += "& `$gpg --yes --symmetric --cipher-algo AES256 -o '$rCreds\videogen_creds_encrypted.tar.gz.gpg' `$tar"
  $lines += "if (`$LASTEXITCODE -ne 0) { Remove-Item `$tmp, `$tar -Recurse -Force -ErrorAction SilentlyContinue; throw 'gpg failed' }"
  $lines += "Remove-Item `$tmp, `$tar -Recurse -Force -ErrorAction SilentlyContinue"
  $lines += "Set-Location '$rCreds'; git add videogen_creds_encrypted.tar.gz.gpg; git commit -m 'Update encrypted backup'; git push origin main"
}
$lines += "Write-Host '==> Redeploy complete.' -ForegroundColor Green"

$remoteScript = $lines -join "`r`n"

Write-Host "`n==> Redeploying to $target ($remoteRepo -> $installDir, branch: $branch)" -ForegroundColor Cyan
if ($DryRun) {
  Write-Host "[DRY RUN] Remote PowerShell:" -ForegroundColor Yellow
  $lines | ForEach-Object { Write-Host "  $_" }
  exit 0
}

$tmpLocal = Join-Path $env:TEMP ("vg_remote_" + [guid]::NewGuid().ToString("N") + ".ps1")
$tmpRemote = "C:/Windows/Temp/vg_remote_" + [guid]::NewGuid().ToString("N") + ".ps1"
$tmpRemoteWin = $tmpRemote.Replace("/", "\")
try {
  Set-Content -Path $tmpLocal -Value $remoteScript -Encoding UTF8
  & scp @scpArgs $tmpLocal "${target}:$tmpRemote"
  if ($LASTEXITCODE -ne 0) { throw "scp remote script failed ($LASTEXITCODE)" }
  $ttyArgs = if ($UpdateBackup) { @("-t") } else { @() }
  & ssh @ttyArgs @sshArgs $target "powershell -NoProfile -ExecutionPolicy Bypass -Command `"try { & '$tmpRemoteWin' } finally { Remove-Item '$tmpRemoteWin' -Force -ErrorAction SilentlyContinue }`""
  if ($LASTEXITCODE -ne 0) { throw "SSH redeploy failed ($LASTEXITCODE)" }
} finally {
  Remove-Item $tmpLocal -Force -ErrorAction SilentlyContinue
}
Write-Host "`nDone." -ForegroundColor Green
