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
  "    & `$Body",
  "    if (`$LASTEXITCODE -and `$LASTEXITCODE -ne 0) { throw `"exit code `$LASTEXITCODE`" }",
  "  } catch {",
  "    `$status = 'FAILED'; `$errMsg = `$_.Exception.Message; `$script:failedCount++",
  "    Write-Log `"FAILED: `$Name - `$errMsg`"",
  "    `$fRec = [ordered]@{ id = `"workflow-`$ts-`$Name`"; timestamp = (Get-Date).ToString('s'); kind = 'workflow_failed'; stage = `$Name; error_type = `$_.Exception.GetType().Name; error_message = `$errMsg; traceback = (`$_ | Out-String); log_file = `$logFile }",
  "    `$fPath = Join-Path `$failDir (`"workflow-`$ts-`" + (`$Name -replace '[^a-zA-Z0-9_-]','_') + '.json')",
  "    `$fRec | ConvertTo-Json -Depth 6 | Set-Content -Path `$fPath -Encoding UTF8",
  "    Write-Log `"  Failure saved: `$fPath`"",
  "  } finally {",
  "    `$sw.Stop()",
  "    `$secs = [math]::Round(`$sw.Elapsed.TotalSeconds, 1)",
  "    `$steps.Add([ordered]@{ step = `$Name; status = `$status; seconds = `$secs; error = `$errMsg })",
  "    if (`$status -eq 'OK') { Write-Log `"OK: `$Name (`${secs}s)`" }",
  "  }",
  "  if (`$status -eq 'FAILED' -and -not `$ContinueOnError) { Save-Report; throw `"Fatal step failed: `$Name - `$errMsg`" }",
  "}",
  "`$script:verifySummary = `$null",
  "function Save-Report {",
  "  `$rep = [ordered]@{ timestamp = `$ts; branch = '$rBranch'; failed = `$failedCount; log_file = `$logFile; steps = `$steps; verification = `$script:verifySummary }",
  "  `$rep | ConvertTo-Json -Depth 8 | Set-Content -Path `$reportFile -Encoding UTF8",
  "  Write-Host `"`n==> WORKFLOW SUMMARY (report: `$reportFile)`" -ForegroundColor Cyan",
  "  foreach (`$s in `$steps) { `$c = if (`$s.status -eq 'OK') { 'Green' } else { 'Red' }; Write-Host (`"  [{0,-6}] {1,-30} ({2}s) {3}`" -f `$s.status, `$s.step, `$s.seconds, `$s.error) -ForegroundColor `$c }",
  "  if (`$script:verifySummary) {",
  "    `$vs = `$script:verifySummary",
  "    Write-Host `"`n==> VIDEO VERIFICATION SUMMARY`" -ForegroundColor Cyan",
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
  "Run-Step 'git_pull' { Set-Location '$rRepo'; git pull origin '$rBranch' }",
  "Run-Step 'install' { Set-Location '$rRepo'; & '.\deploy\windows\install.ps1' -InstallDir '$rInst' -SourceDir '$rRepo' }",
  "Run-Step 'lock_env_acl' { if (Test-Path '$rEnvPath') { icacls '$rEnvPath' /inheritance:r /grant:r 'Administrators:F' 'SYSTEM:F' | Out-Null } } -ContinueOnError",
  "Run-Step 'check_credentials' { & '$rRunPs1' check } -ContinueOnError",
  "Run-Step 'restart_service' { if (Get-ScheduledTask -TaskName 'videogen' -ErrorAction SilentlyContinue) { Stop-ScheduledTask videogen -ErrorAction SilentlyContinue; Start-ScheduledTask videogen } } -ContinueOnError"
)

if ($CompressLarge) {
  $lines += "Run-Step 'compress_large_shorts' { `$ff = '$rInst\bin\ffmpeg.exe'; `$limit = $MaxMb * 1MB; Get-ChildItem '$rInst\data\library\*\short.mp4' -ErrorAction SilentlyContinue | Where-Object { `$_.Length -gt `$limit } | ForEach-Object { `$in = `$_.FullName; `$tmp = `"`$in.ig.mp4`"; `$mb = [math]::Round(`$_.Length/1MB,1); Write-Log `"Compressing `$mb MB: `$(`$_.Directory.Name)`"; & `$ff -y -loglevel error -i `$in -c:v libx264 -preset medium -crf 29 -maxrate 1500k -bufsize 3000k -pix_fmt yuv420p -c:a aac -b:a 96k -ar 48000 -movflags +faststart `$tmp; if (`$LASTEXITCODE -eq 0 -and (Test-Path `$tmp) -and (Get-Item `$tmp).Length -lt `$_.Length) { Move-Item `$tmp `$in -Force; Write-Log `"  -> `$([math]::Round((Get-Item `$in).Length/1MB,1)) MB`" } else { Remove-Item `$tmp -Force -ErrorAction SilentlyContinue } }; `$global:LASTEXITCODE = 0 } -ContinueOnError"
}

if ($EnableCartoonIg) {
  $lines += "Run-Step 'enable_cartoon_ig_targets' { Get-ChildItem '$rInst\data\library\*\meta.json' -ErrorAction SilentlyContinue | ForEach-Object { `$m = Get-Content `$_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json; if (`$m.kind -eq 'cartoon' -and `$m.format -ne 'long' -and (`$m.targets -notcontains 'instagram')) { `$m.targets = @(`$m.targets) + 'instagram'; `$m | ConvertTo-Json -Depth 10 | Set-Content `$_.FullName -Encoding UTF8; Write-Log `"Enabled IG: `$(`$_.Directory.Name)`" } } } -ContinueOnError"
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
$lines += "Run-Step 'verify_all_videos' { `$total = 0; `$ytOk = 0; `$igOk = 0; `$shortsTotal = 0; `$metaOk = 0; `$issues = New-Object System.Collections.Generic.List[object]; Get-ChildItem '$rInst\data\library\*\meta.json' -ErrorAction SilentlyContinue | Where-Object { `$_.Directory.Name -ne 'held' } | Sort-Object { `$_.Directory.Name } | ForEach-Object { `$total++; `$m = Get-Content `$_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json; `$probs = @(); `$isShort = (`$m.format -ne 'long'); `$ytId = [string](`$m.uploaded.youtube); `$igId = [string](`$m.uploaded.instagram); if (`$ytId -and -not (`$ytId -match '^(FAILED|SKIPPED)')) { `$ytOk++ } else { `$probs += `"missing YouTube (`$ytId)`" }; if (`$isShort) { `$shortsTotal++; if (`$igId -and -not (`$igId -match '^(FAILED|SKIPPED)')) { `$igOk++ } else { `$probs += `"missing Instagram (`$igId)`" } }; `$yd = [string]`$m.youtube_description; `$tags = @(`$m.hashtags); `$mOk = (`$yd.Length -gt 0) -and (`$tags.Count -gt 0) -and (`$yd.ToLower() -notmatch '#reels') -and ((-not `$isShort) -or (`$yd.ToLower() -match '#shorts')); if (`$mOk) { `$metaOk++ } else { `$probs += 'metadata needs refresh' }; if (`$probs.Count -gt 0) { `$issues.Add([ordered]@{ folder = `$_.Directory.Name; kind = [string]`$m.kind; format = [string]`$m.format; problems = `$probs }) } }; `$script:verifySummary = [ordered]@{ total = `$total; yt_ok = `$ytOk; shorts_total = `$shortsTotal; ig_ok = `$igOk; meta_ok = `$metaOk; issues = `$issues }; Write-Log (`"Verify: total=`$total yt=`$ytOk/`$total ig=`$igOk/`$shortsTotal meta=`$metaOk/`$total issues=`$(`$issues.Count)`"); if (`$issues.Count -gt 0) { throw `"`$(`$issues.Count) video(s) still missing uploads or refreshed metadata`" } } -ContinueOnError"
$lines += "Save-Report"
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
  & ssh @ttyArgs @sshArgs $target "powershell -NoProfile -ExecutionPolicy Bypass -Command `"try { & '$tmpRemoteWin' } finally { Remove-Item '$tmpRemoteWin' -Force -ErrorAction SilentlyContinue }`""
  if ($LASTEXITCODE -ne 0) { throw "Workflow completed with failures (exit $LASTEXITCODE); check $installDir\logs\ and $installDir\data\failures\." }
} finally {
  Remove-Item $tmpLocal -Force -ErrorAction SilentlyContinue
}
Write-Host "`nDone." -ForegroundColor Green
