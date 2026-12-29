<#
  SSH deployment & automation runner for Course Studio on the existing videogen Windows VM.
  Mirrors deploy\windows\redeploy-ssh.ps1 conventions:
    - Reads .env.deploy (gitignored via .env.*)
    - Uploads a temp .ps1 over scp and executes with powershell -File (avoids cmd.exe quoting bugs)
    - Reuses C:\videogen\.env (existing YOUTUBE_* token for thegdportfolio, GOOGLE_API_KEY, etc.)
    - Never prints secret values — only checks whether key names are configured
    - Logs every step to C:\videogen\logs\course-workflow-<ts>.log and .json

  Examples:
    .\deploy\windows\deploy-courses-ssh.ps1 -All
    .\deploy\windows\deploy-courses-ssh.ps1 -DeployCode -StartDashboard
    .\deploy\windows\deploy-courses-ssh.ps1 -Automate -Render -AutoApprove -Publish "udemy_bundle,youtube"
    .\deploy\windows\deploy-courses-ssh.ps1 -All -DryRun
#>
param(
  [string]$EnvFile = "",
  [ValidateSet("estimate", "edge_tts", "gemini_tts", "elevenlabs")][string]$TtsProvider = "edge_tts",
  [string]$Publish = "udemy_bundle,youtube",
  [string]$Manifest = "",
  [string]$Section = "",
  [string]$ExpectedChannel = "thegdportfolio",
  [int]$DashboardPort = 8090,
  [switch]$DeployCode,
  [switch]$FromGit,
  [switch]$CleanVideos,
  [switch]$Automate,
  [switch]$Render,
  [switch]$AutoApprove,
  [switch]$StartDashboard,
  [switch]$All,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"

if ($All) {
  $DeployCode = $true
  $Automate = $true
  $Render = $true
  $AutoApprove = $true
  $StartDashboard = $true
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

function Escape-PS([string]$Value) { return $Value.Replace("'", "''") }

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

# Upload local bundle tarball unless -FromGit is specified
$remoteBundle = "C:/Windows/Temp/course_studio_bundle.tar.gz"
if ($DeployCode -and -not $FromGit) {
  $tmpTar = Join-Path $env:TEMP ("course_studio_" + [guid]::NewGuid().ToString("N") + ".tar.gz")
  Write-Host "`n==> Packing Course Studio code, manifests, courses & dashboard helper" -ForegroundColor Cyan
  if ($DryRun) {
    Write-Host "[DRY RUN] tar -czf `"$tmpTar`" -C `"$repoRoot`" videogen/course_studio videogen/cli.py config/courses courses deploy/windows/course-dashboard.ps1"
    Write-Host "[DRY RUN] scp $($scpArgs -join ' ') `"$tmpTar`" `"${target}:$remoteBundle`""
  } else {
    & tar -czf $tmpTar -C $repoRoot videogen/course_studio videogen/cli.py config/courses courses deploy/windows/course-dashboard.ps1
    if ($LASTEXITCODE -ne 0) { throw "tar failed ($LASTEXITCODE)" }
    & scp @scpArgs $tmpTar "${target}:$remoteBundle"
    Remove-Item $tmpTar -Force -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { throw "scp bundle failed ($LASTEXITCODE)" }
  }
}

$rRepo = Escape-PS $remoteRepo
$rInst = Escape-PS $installDir.TrimEnd("\")
$rBranch = Escape-PS $branch
$rChan = Escape-PS $ExpectedChannel
$rTts = Escape-PS $TtsProvider
$rPub = Escape-PS $Publish
$rMan = Escape-PS $Manifest
$rSec = Escape-PS $Section
$rBundleWin = Escape-PS $remoteBundle.Replace("/", "\")

$lines = @(
  "`$ErrorActionPreference = 'Stop'",
  "`$ProgressPreference = 'SilentlyContinue'",
  "`$ts = Get-Date -Format 'yyyyMMdd-HHmmss'",
  "`$inst = '$rInst'",
  "`$logDir = Join-Path `$inst 'logs'",
  "New-Item -ItemType Directory -Force `$logDir | Out-Null",
  "`$logFile = Join-Path `$logDir `"course-workflow-`$ts.log`"",
  "`$reportFile = Join-Path `$logDir `"course-workflow-`$ts.json`"",
  "`$steps = New-Object System.Collections.Generic.List[object]",
  "`$failedCount = 0",
  "function Write-Log([string]`$Msg) { `$l = `"[`$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] `$Msg`"; Write-Host `$l; Add-Content -Path `$logFile -Value `$l -Encoding UTF8 }",
  "function Run-Step([string]`$Name, [scriptblock]`$Body, [switch]`$ContinueOnError) {",
  "  `$sw = [Diagnostics.Stopwatch]::StartNew(); Write-Log `"START: `$Name`"; `$status = 'OK'; `$err = ''",
  "  try { & `$Body } catch { `$status = 'FAILED'; `$err = `$_.Exception.Message; Write-Log `"ERROR in `$Name : `$err`"; if (-not `$ContinueOnError) { `$script:failedCount++ } }",
  "  `$sw.Stop(); Write-Log `"END: `$Name -> `$status (`$([int]`$sw.Elapsed.TotalSeconds)s)`"",
  "  `$steps.Add([ordered]@{ name = `$Name; status = `$status; seconds = [Math]::Round(`$sw.Elapsed.TotalSeconds, 2); error = `$err })",
  "}",
  "Set-Location `$inst",
  "`$app = Join-Path `$inst 'app'",
  "New-Item -ItemType Directory -Force `$app | Out-Null",
  "`$env:ENV_FILE = Join-Path `$inst '.env'",
  "`$env:DATA_DIR = Join-Path `$inst 'data'",
  "`$env:Path = `"`$inst\bin;`$inst\venv\Scripts;`$env:Path`"",
  "`$env:PYTHONPATH = `$app",
  "`$env:PYTHONUNBUFFERED = '1'",
  "`$env:COURSE_YOUTUBE_CHANNEL = '$rChan'",
  "`$py = Join-Path `$inst 'venv\Scripts\python.exe'; if (-not (Test-Path `$py)) { `$py = Join-Path `$inst '.venv\Scripts\python.exe' }; if (-not (Test-Path `$py)) { `$py = 'python' }",
  "Write-Log `"Using python: `$py`"",
  "Run-Step 'preflight_tools_and_keys' {",
  "  foreach (`$t in @('ffmpeg','ffprobe','rsvg-convert','java','node')) {",
  "    `$ok = [bool](Get-Command `$t -ErrorAction SilentlyContinue)",
  "    Write-Log `"tool `$t : `$ok`"",
  "  }",
  "  foreach (`$b in @('C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe','C:\Program Files\Microsoft\Edge\Application\msedge.exe','C:\Program Files\Google\Chrome\Application\chrome.exe')) {",
  "    if (Test-Path `$b) { Write-Log `"browser found: `$b`" }",
  "  }",
  "  if (Test-Path `$env:ENV_FILE) {",
  "    `$present = @()",
  "    foreach (`$raw in Get-Content `$env:ENV_FILE -Encoding UTF8) {",
  "      `$ln = `$raw.Trim()",
  "      if (-not `$ln -or `$ln.StartsWith('#') -or (`$ln -notmatch '=')) { continue }",
  "      `$k, `$v = `$ln.Split('=', 2)",
  "      if (`$v.Trim() -and `$k.Trim() -match '^(YOUTUBE_|GOOGLE_API_KEY|ELEVENLABS_|TEACHABLE_|GUMROAD_|VIMEO_|THINKIFIC_|MOODLE_)') { `$present += `$k.Trim() }",
  "    }",
  "    Write-Log (`"env keys set (names only): `" + (`$present -join ', '))",
  "  } else { Write-Log 'WARNING: .env not found in install dir' }",
  "}"
)

if ($DeployCode) {
  if ($FromGit) {
    $lines += "Run-Step 'deploy_from_git' { git -C '$rRepo' fetch origin; git -C '$rRepo' checkout '$rBranch'; git -C '$rRepo' pull --ff-only origin '$rBranch'; Copy-Item -Recurse -Force '$rRepo\videogen\course_studio' `"`$app\videogen\`"; Copy-Item -Force '$rRepo\videogen\cli.py' `"`$app\videogen\cli.py`"; Copy-Item -Recurse -Force '$rRepo\config\courses' `"`$app\config\`"; Copy-Item -Recurse -Force '$rRepo\courses' `"`$app\`"; Copy-Item -Force '$rRepo\deploy\windows\course-dashboard.ps1' `"`$inst\course-dashboard.ps1`" }"
  } else {
    $lines += "Run-Step 'deploy_from_bundle' { tar -xzf '$rBundleWin' -C `$app; Copy-Item -Force `"`$app\deploy\windows\course-dashboard.ps1`" `"`$inst\course-dashboard.ps1`"; Remove-Item '$rBundleWin' -Force -ErrorAction SilentlyContinue }"
  }
}

if ($CleanVideos) {
  $lines += "Run-Step 'clean_old_videos' { Get-ChildItem `"`$inst\data\courses`" -Recurse -Filter video_1080p.mp4 -ErrorAction SilentlyContinue | Remove-Item -Force; Write-Log 'Removed old video_1080p.mp4 files' }"
}

if ($Automate) {
  $autoArgs = @("-m", "videogen", "course", "automate", "--manifests-dir", "`$app\config\courses", "--courses-dir", "`$app\courses", "--library-dir", "`$inst\data\courses", "--bundles-dir", "`$inst\data\bundles")
  if ($Manifest) { $autoArgs += @("--manifest", $rMan) } else { $autoArgs += "--all-courses" }
  if ($Section) { $autoArgs += @("--section", $rSec) }
  $autoArgs += @("--tts-provider", $rTts)
  if ($Render) { $autoArgs += "--render" }
  if ($AutoApprove) { $autoArgs += "--auto-approve" }
  if ($Publish) { $autoArgs += @("--publish", $rPub) }
  $cmdJoined = ($autoArgs | ForEach-Object { if ($_ -like '`$*') { "`"$_`"" } else { "'$_'" } }) -join ", "
  $lines += "Run-Step 'course_automate' { & `$py @($cmdJoined); if (`$LASTEXITCODE -ne 0) { throw `"course automate exited `$LASTEXITCODE`" } }"
}

if ($StartDashboard) {
  $lines += "Run-Step 'dashboard_write_and_task' {"
  $lines += "  & `$py -m videogen course dashboard --write-only --manifests-dir `"`$app\config\courses`" --courses-dir `"`$app\courses`" --library-dir `"`$inst\data\courses`" --bundles-dir `"`$inst\data\bundles`""
  $lines += "  `$taskName = 'course-dashboard'"
  $lines += "  `$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument `"-NoProfile -ExecutionPolicy Bypass -File `"`$inst\course-dashboard.ps1`" -InstallDir `"`$inst`" -HostAddr 127.0.0.1 -Port $DashboardPort`""
  $lines += "  `$trigger = New-ScheduledTaskTrigger -AtStartup"
  $lines += "  `$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -RunLevel Highest"
  $lines += "  Register-ScheduledTask -TaskName `$taskName -Action `$action -Trigger `$trigger -Principal `$principal -Force | Out-Null"
  $lines += "  Stop-ScheduledTask -TaskName `$taskName -ErrorAction SilentlyContinue"
  $lines += "  Start-ScheduledTask -TaskName `$taskName"
  $lines += "  Write-Log 'Dashboard listening on http://127.0.0.1:$DashboardPort/'"
  $lines += "}"
}

$lines += @(
  "`$summary = [ordered]@{ timestamp = `$ts; failed_count = `$failedCount; steps = `$steps }",
  "`$summary | ConvertTo-Json -Depth 6 | Set-Content -Path `$reportFile -Encoding UTF8",
  "Copy-Item `$reportFile (Join-Path `$logDir 'course-workflow-latest.json') -Force",
  "Remove-Item `$PSCommandPath -Force -ErrorAction SilentlyContinue",
  "if (`$failedCount -gt 0) { exit 1 }"
)

$remoteScript = $lines -join "`r`n"

Write-Host "`n==> Course Studio SSH workflow -> $target ($installDir)" -ForegroundColor Cyan
if ($DryRun) {
  Write-Host "[DRY RUN] Remote PowerShell:" -ForegroundColor Yellow
  $lines | ForEach-Object { Write-Host "  $_" }
  Write-Host "`n[TUNNEL] Open dashboard locally after deploy:" -ForegroundColor Cyan
  Write-Host "  ssh -N -L ${DashboardPort}:127.0.0.1:${DashboardPort} $($sshArgs -join ' ') $target"
  exit 0
}

$tmpLocal = Join-Path $env:TEMP ("cs_remote_" + [guid]::NewGuid().ToString("N") + ".ps1")
$tmpRemote = "C:/Windows/Temp/cs_remote_" + [guid]::NewGuid().ToString("N") + ".ps1"
$tmpRemoteWin = $tmpRemote.Replace("/", "\")
try {
  Set-Content -Path $tmpLocal -Value $remoteScript -Encoding UTF8
  & scp @scpArgs $tmpLocal "${target}:$tmpRemote"
  if ($LASTEXITCODE -ne 0) { throw "scp remote script failed ($LASTEXITCODE)" }
  & ssh @sshArgs $target "powershell -NoProfile -ExecutionPolicy Bypass -File $tmpRemoteWin"
  $sshExit = $LASTEXITCODE
  if ($sshExit -ne 0) { throw "Course workflow failed (exit $sshExit); check $installDir\logs\course-workflow-latest.json" }
} finally {
  Remove-Item $tmpLocal -Force -ErrorAction SilentlyContinue
}

Write-Host "`nDone! View the remote dashboard securely via SSH tunnel:" -ForegroundColor Green
Write-Host "  ssh -N -L ${DashboardPort}:127.0.0.1:${DashboardPort} $($sshArgs -join ' ') $target"
Write-Host "  Open http://127.0.0.1:${DashboardPort}/"
