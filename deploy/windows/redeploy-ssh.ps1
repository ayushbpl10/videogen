<#
  Step-by-step SSH deployment & operations workflow for videogen on a remote Windows VM.
  Reads connection/path settings from an env file (default: .env.deploy, gitignored via .env.*).

  Every step runs through Run-Step with timing, console output, persistent transcript logging
  (C:\videogen\logs\workflow-<ts>.log), structured JSON summary (workflow-<ts>.json), and
  per-step failure records in C:\videogen\data\failures\workflow-<ts>-<step>.json.

  Uses SSH key auth (DEPLOY_SSH_KEY) or interactive SSH prompt. Never stores plaintext passwords.

  Examples:
    .\deploy\windows\redeploy-ssh.ps1 -All
    .\deploy\windows\redeploy-ssh.ps1 -All -UpdateBackup
    .\deploy\windows\redeploy-ssh.ps1 -RunRefresh -Pipeline both
    .\deploy\windows\redeploy-ssh.ps1 -All -UpdateBackup -DryRun
#>
param(
  [string]$EnvFile = "",
  [string]$SyncEnvFile = "",
  [string]$CredsRepo = "",
  [string]$FeedbackDir = "",
  [int]$MaxMb = 7,
  [int]$RecompressCrf = 29,
  [int]$MaxRateKbps = 1500,
  [ValidateSet("main", "cartoon", "both")][string]$Pipeline = "both",
  [switch]$OnlyIfChanged,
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

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).ProviderPath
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
  "`$ts = Get-Date -Format 'yyyyMMdd-HHmmss'",
  "`$logDir = '$rInst\logs'",
  "`$failDir = '$rInst\data\failures'",
  "New-Item -ItemType Directory -Force `$logDir, `$failDir | Out-Null",
  "`$logFile = Join-Path `$logDir `"workflow-`$ts.log`"",
  "`$reportFile = Join-Path `$logDir `"workflow-`$ts.json`"",
  "`$steps = New-Object System.Collections.Generic.List[object]",
  "`$failedCount = 0",
  "function Write-Log([string]`$Msg) { `$line = `"[`$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] `$Msg`"; Write-Host `$line; Add-Content -Path `$logFile -Value `$line -Encoding UTF8 }",
  "function Run-Step([string]`$Name, [scriptblock]`$Body, [switch]`$ContinueOnError) {",
  "  `$sw = [Diagnostics.Stopwatch]::StartNew()",
  "  Write-Log `"START: `$Name`"",
  "  `$status = 'OK'; `$errMsg = ''",
  "  try {",
  "    `$global:LASTEXITCODE = 0",
  "    `$prevEap = `$ErrorActionPreference",
  "    `$ErrorActionPreference = 'Continue'",
  "    try { & `$Body } finally { `$ErrorActionPreference = `$prevEap }",
  "    if (`$LASTEXITCODE -and `$LASTEXITCODE -ne 0) { throw `"exit code `$LASTEXITCODE`" }",
  "  } catch {",
  "    `$status = 'FAILED'; `$errMsg = `$_.Exception.Message; `$script:failedCount++",
  "    Write-Log `"FAILED: `$Name - `$errMsg`"",
  "    `$fRec = [ordered]@{ id = `"workflow-`$ts-`$Name`"; timestamp = (Get-Date).ToString('s'); kind = 'workflow_failed'; stage = `$Name; error_type = `$_.Exception.GetType().Name; error_message = `$errMsg; traceback = (`$_ | Out-String); log_file = `$logFile }",
  "    `$fPath = Join-Path `$failDir (`"workflow-`$ts-`" + (`$Name -replace '[^a-zA-Z0-9_-]','_') + '.json')",
  "    [System.IO.File]::WriteAllText(`$fPath, (`$fRec | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new(`$false))",
  "    Write-Log `"  Failure saved: `$fPath`"",
  "  } finally {",
  "    `$sw.Stop()",
  "    `$secs = [math]::Round(`$sw.Elapsed.TotalSeconds, 1)",
  "    `$steps.Add([ordered]@{ step = `$Name; status = `$status; seconds = `$secs; error = `$errMsg })",
  "    if (`$status -eq 'OK') { Write-Log `"OK: `$Name (`${secs}s)`" }",
  "  }",
  "  if (`$status -eq 'FAILED' -and -not `$ContinueOnError) { Save-Report; throw `"Fatal step failed: `$Name - `$errMsg`" }",
  "}",
  "`$script:verifySummary = @{}",
  "`$script:redeployed = `$false",
  "`$script:gitHead = ''",
  "function Save-Report {",
  "  `$rep = [ordered]@{ timestamp = `$ts; branch = '$rBranch'; git_head = `$script:gitHead; redeployed = `$script:redeployed; failed = `$failedCount; log_file = `$logFile; steps = `$steps; verification = `$script:verifySummary }",
  "  `$repJson = `$rep | ConvertTo-Json -Depth 8",
  "  `$utf8NoBom = [System.Text.UTF8Encoding]::new(`$false)",
  "  [System.IO.File]::WriteAllText(`$reportFile, `$repJson, `$utf8NoBom)",
  "  [System.IO.File]::WriteAllText((Join-Path `$logDir 'workflow-latest.json'), `$repJson, `$utf8NoBom)",
  "  Write-Host `"`n==> WORKFLOW SUMMARY (report: `$reportFile)`" -ForegroundColor Cyan",
  "  foreach (`$s in `$steps) { `$c = if (`$s.status -eq 'OK') { 'Green' } elseif (`$s.status -eq 'SKIP') { 'Gray' } else { 'Red' }; Write-Host (`"  [{0,-6}] {1,-30} ({2}s) {3}`" -f `$s.status, `$s.step, `$s.seconds, `$s.error) -ForegroundColor `$c }",
  "  foreach (`$pk in `$script:verifySummary.Keys) {",
  "    `$vs = `$script:verifySummary[`$pk]",
  "    Write-Host `"`n==> VIDEO VERIFICATION SUMMARY (`$pk)`" -ForegroundColor Cyan",
  "    Write-Host (`"  Total archived: {0} | YT ok: {1}/{0} | IG Shorts ok: {2}/{3} | Metadata ok: {4}/{0}`" -f `$vs.total, `$vs.yt_ok, `$vs.ig_ok, `$vs.shorts_total, `$vs.meta_ok)",
  "    if (`$vs.issues.Count -gt 0) {",
  "      Write-Host (`"  Pending/issues ({0}):`" -f `$vs.issues.Count) -ForegroundColor Yellow",
  "      `$vs.issues | Select-Object -First 25 | ForEach-Object { Write-Host (`"    - {0}: {1}`" -f `$_.folder, (`$_.problems -join '; ')) -ForegroundColor Yellow }",
  "    } else {",
  "      Write-Host `"  ALL videos uploaded and metadata verified!`" -ForegroundColor Green",
  "    }",
  "  }",
  "  Write-Host `"  Log file: `$logFile`" -ForegroundColor Gray",
  "}",
  "Remove-Item (Join-Path `$env:TEMP 'vg_verify.tar.gz') -Force -ErrorAction SilentlyContinue",
  "`$script:needDeploy = `$true"
)

if ($OnlyIfChanged) {
  $lines += @(
    "Run-Step 'git_check' { Set-Location '$rRepo'; git fetch origin '$rBranch'; `$localSha = (git rev-parse HEAD).Trim(); `$remoteSha = (git rev-parse 'origin/$rBranch').Trim(); `$script:gitHead = `$localSha; if (`$localSha -eq `$remoteSha) { `$script:needDeploy = `$false; Write-Log `"Code up to date (`$localSha); skipping redeploy.`"; `$steps.Add([ordered]@{ step = 'redeploy'; status = 'SKIP'; seconds = 0; error = 'up to date' }) } else { Write-Log `"New commits detected (`$localSha -> `$remoteSha); redeploying.`" } }"
  )
}

$lines += @(
  "if (`$script:needDeploy) {",
  "  Run-Step 'git_pull' { Set-Location '$rRepo'; git pull origin '$rBranch'; `$script:gitHead = (git rev-parse HEAD).Trim(); `$script:redeployed = `$true }",
  "  Run-Step 'install' { Set-Location '$rRepo'; & '.\deploy\windows\install.ps1' -InstallDir '$rInst' -SourceDir '$rRepo' }",
  "  Run-Step 'lock_env_acl' { if (Test-Path '$rEnvPath') { icacls '$rEnvPath' /inheritance:r /grant:r 'Administrators:F' 'SYSTEM:F' | Out-Null } } -ContinueOnError",
  "  Run-Step 'check_credentials' { & '$rRunPs1' check } -ContinueOnError",
  "  Run-Step 'restart_service' { if (Get-ScheduledTask -TaskName 'videogen' -ErrorAction SilentlyContinue) { Stop-ScheduledTask videogen -ErrorAction SilentlyContinue; Start-ScheduledTask videogen } } -ContinueOnError",
  "} else {",
  "  Run-Step 'check_credentials' { & '$rRunPs1' check } -ContinueOnError",
  "}"
)

if ($CompressLarge) {
  $bufKbps = $MaxRateKbps * 2
  $scaleArg = if ($MaxMb -le 3) { "-vf 'scale=720:1280' " } else { "" }
  $aRate = if ($MaxMb -le 3) { "64k" } else { "96k" }
  $lines += "Run-Step 'compress_large_shorts' { `$ff = '$rInst\bin\ffmpeg.exe'; `$limit = $MaxMb * 1MB; Get-ChildItem '$rInst\data\library\*\short.mp4' -ErrorAction SilentlyContinue | Where-Object { `$_.Length -gt `$limit } | ForEach-Object { `$mp = Join-Path `$_.Directory.FullName 'meta.json'; `$skipDone = `$false; if (Test-Path `$mp) { try { `$m = [System.IO.File]::ReadAllText(`$mp, [System.Text.Encoding]::UTF8) | ConvertFrom-Json; `$ig = [string]`$m.uploaded.instagram; if (`$ig -and -not `$ig.StartsWith('FAILED') -and -not `$ig.StartsWith('SKIPPED')) { `$skipDone = `$true } } catch {} }; if (`$skipDone) { return }; `$in = `$_.FullName; `$tmp = `"`$in.ig.mp4`"; `$mb = [math]::Round(`$_.Length/1MB,1); Write-Log `"Compressing `$mb MB (crf=$RecompressCrf, maxrate=${MaxRateKbps}k): `$(`$_.Directory.Name)`"; & `$ff -y -loglevel error -i `$in $scaleArg-c:v libx264 -preset medium -crf $RecompressCrf -maxrate ${MaxRateKbps}k -bufsize ${bufKbps}k -pix_fmt yuv420p -c:a aac -b:a $aRate -ar 48000 -movflags +faststart `$tmp; if (`$LASTEXITCODE -eq 0 -and (Test-Path `$tmp) -and (Get-Item `$tmp).Length -lt `$_.Length) { Move-Item `$tmp `$in -Force; Write-Log `"  -> `$([math]::Round((Get-Item `$in).Length/1MB,1)) MB`" } else { Remove-Item `$tmp -Force -ErrorAction SilentlyContinue } }; `$global:LASTEXITCODE = 0 } -ContinueOnError"
}

if ($EnableCartoonIg) {
  $lines += "Run-Step 'enable_cartoon_ig_targets' { `$utf8NoBom = [System.Text.UTF8Encoding]::new(`$false); Get-ChildItem '$rInst\data\library\*\meta.json' -ErrorAction SilentlyContinue | ForEach-Object { `$raw = [System.IO.File]::ReadAllText(`$_.FullName, [System.Text.Encoding]::UTF8); `$m = `$raw | ConvertFrom-Json; `$changed = (`$raw.Length -gt 0 -and [int]`$raw[0] -eq 0xFEFF); if (`$m.kind -eq 'cartoon' -and `$m.format -ne 'long' -and (`$m.targets -notcontains 'instagram')) { `$m.targets = @(`$m.targets) + 'instagram'; `$changed = `$true; Write-Log `"Enabled IG: `$(`$_.Directory.Name)`" }; if (`$changed) { [System.IO.File]::WriteAllText(`$_.FullName, (`$m | ConvertTo-Json -Depth 10), `$utf8NoBom) } } } -ContinueOnError"
}

$profiles = switch ($Pipeline) {
  "main" { @("main") }
  "cartoon" { @("cartoon") }
  default { @("main", "cartoon") }
}
if ($RunRefresh) {
  foreach ($p in $profiles) {
    $lines += "Run-Step 'refresh_metadata_$p' { & '$rRunPs1' refresh-metadata --pipeline $p } -ContinueOnError"
  }
}
if ($RunRetry) {
  foreach ($p in $profiles) {
    $lines += "Run-Step 'retry_uploads_$p' { & '$rRunPs1' retry-uploads --pipeline $p } -ContinueOnError"
  }
}
if ($UpdateBackup) {
  $lines += "Run-Step 'update_gpg_backup' { `$gpg = if (Get-Command gpg -ErrorAction SilentlyContinue) { 'gpg' } else { 'C:\Program Files\Git\usr\bin\gpg.exe' }; `$tmp = Join-Path `$env:TEMP 'vg_backup'; `$tar = Join-Path `$env:TEMP 'videogen_backup.tar.gz'; try { Remove-Item `$tmp, `$tar -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force `$tmp | Out-Null; foreach (`$f in @('.env','topics.yaml','cartoons.yaml','data\state.json','data\state_cartoon.json')) { `$s = Join-Path '$rInst' `$f; if (Test-Path `$s) { Copy-Item `$s (Join-Path `$tmp (Split-Path `$f -Leaf)) -Force } }; tar -czf `$tar -C `$tmp .; if (`$LASTEXITCODE -ne 0) { throw 'tar failed' }; & `$gpg --yes --symmetric --cipher-algo AES256 -o '$rCreds\videogen_creds_encrypted.tar.gz.gpg' `$tar; if (`$LASTEXITCODE -ne 0) { throw 'gpg failed' }; Set-Location '$rCreds'; git add videogen_creds_encrypted.tar.gz.gpg; git commit -m 'Update encrypted backup'; git push origin main } finally { Remove-Item `$tmp, `$tar -Recurse -Force -ErrorAction SilentlyContinue } } -ContinueOnError"
}
foreach ($p in $profiles) {
  $lines += "Run-Step 'verify_$p' { & '$rRunPs1' verify --pipeline $p } -ContinueOnError"
}
$lines += "`$script:verifySummary = @{}"
foreach ($p in $profiles) {
  $lines += "try { `$vp = '$rInst\data\verification_$p.json'; if (Test-Path `$vp) { `$script:verifySummary['$p'] = Get-Content `$vp -Raw -Encoding UTF8 | ConvertFrom-Json } } catch {}"
}
$lines += "Save-Report"
if ($FeedbackDir) {
  $lines += "`$fbTmp = Join-Path `$env:TEMP 'vg_feedback_dir'; Remove-Item `$fbTmp -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force `$fbTmp | Out-Null"
  $lines += "Copy-Item (Join-Path `$logDir 'workflow-latest.json') (Join-Path `$fbTmp 'workflow-latest.json') -Force -ErrorAction SilentlyContinue"
  foreach ($p in $profiles) {
    $lines += "Copy-Item '$rInst\data\verification_$p.json' (Join-Path `$fbTmp 'verification_$p.json') -Force -ErrorAction SilentlyContinue"
    $lines += "Copy-Item '$rInst\data\analytics_$p.json' (Join-Path `$fbTmp 'analytics_$p.json') -Force -ErrorAction SilentlyContinue"
  }
  $lines += "Get-ChildItem `$failDir -Filter '*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 15 | ForEach-Object { Copy-Item `$_.FullName (Join-Path `$fbTmp `$_.Name) -Force }"
  $lines += "tar -czf 'C:\Windows\Temp\vg_feedback.tar.gz' -C `$fbTmp ."
  $lines += "Remove-Item `$fbTmp -Recurse -Force -ErrorAction SilentlyContinue"
}
$lines += "Remove-Item `$PSCommandPath -Force -ErrorAction SilentlyContinue"
$lines += "if (`$failedCount -gt 0) { exit 1 }"

$remoteScript = $lines -join "`r`n"

Write-Host "`n==> Running SSH workflow on $target ($remoteRepo -> $installDir, branch: $branch)" -ForegroundColor Cyan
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
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    & ssh @ttyArgs @sshArgs $target "powershell -NoProfile -ExecutionPolicy Bypass -File $tmpRemoteWin"
    $sshExit = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prevEap
  }
  if ($FeedbackDir) {
    New-Item -ItemType Directory -Force $FeedbackDir | Out-Null
    $localFbTar = Join-Path $env:TEMP ("vg_feedback_" + [guid]::NewGuid().ToString("N") + ".tar.gz")
    try {
      & scp @scpArgs "${target}:C:/Windows/Temp/vg_feedback.tar.gz" $localFbTar
      if ($LASTEXITCODE -eq 0 -and (Test-Path $localFbTar)) {
        Get-ChildItem $FeedbackDir -Filter "*.json" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
        & tar -xzf $localFbTar -C $FeedbackDir
        Write-Host "==> Pulled feedback bundle to $FeedbackDir" -ForegroundColor Cyan
      }
      & ssh @sshArgs $target "del /f /q C:\Windows\Temp\vg_feedback.tar.gz 2>nul" | Out-Null
    } finally {
      Remove-Item $localFbTar -Force -ErrorAction SilentlyContinue
    }
  }
  if ($sshExit -ne 0) { throw "Workflow completed with failures (exit $sshExit); check $installDir\logs\ and $installDir\data\failures\." }
} finally {
  Remove-Item $tmpLocal -Force -ErrorAction SilentlyContinue
}
Write-Host "`nDone." -ForegroundColor Green
