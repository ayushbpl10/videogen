<#
  Daily automated worker installed at C:\videogen\course-auto-publish.ps1.
  Runs every 24 hours via Windows Scheduled Task 'course-auto-publish':
    - Uses a lock file so overlapping runs cannot collide
    - Loads C:\videogen\.env (reusing existing YOUTUBE_* token, zero secrets hardcoded)
    - Generates missing Edge Neural audio, renders missing 1080p30 -16 LUFS MP4s
    - Uploads the next allowed batch to YouTube (skips already-uploaded via SHA-256 ledger;
      pauses cleanly on uploadLimitExceeded / quotaExceeded until the next 24h run)
    - Updates Udemy bundles, COURSE_REVIEW_REPORT.md, and dashboard.html
    - Ensures 'course-dashboard' scheduled task stays running on 127.0.0.1:8090
#>
param(
  [string]$InstallDir = "C:\videogen",
  [ValidateSet("estimate", "edge_tts", "gemini_tts", "elevenlabs")][string]$TtsProvider = "edge_tts",
  [string]$Publish = "udemy_bundle,youtube",
  [string]$ExpectedChannel = "",
  [int]$DashboardPort = 8090
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$app = Join-Path $InstallDir "app"
$data = Join-Path $InstallDir "data"
$logDir = Join-Path $InstallDir "logs"
$lockDir = Join-Path $data "courses"
New-Item -ItemType Directory -Force $logDir, $lockDir | Out-Null

$logFile = Join-Path $logDir "course-auto-publish.log"
$statusFile = Join-Path $logDir "course-auto-publish-latest.json"
$lockFile = Join-Path $lockDir ".auto_publish.lock"

function Write-Log([string]$Msg) {
  $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Msg"
  try { Add-Content -Path $logFile -Value $line -Encoding UTF8 } catch {}
}

# Stale lock guard (ignore lock older than 12 hours)
if (Test-Path $lockFile) {
  $age = (Get-Date) - (Get-Item $lockFile).LastWriteTime
  if ($age.TotalHours -lt 12) {
    Write-Log "SKIP: previous course-auto-publish run still active (lock age: $([int]$age.TotalMinutes)m)"
    exit 0
  }
  Write-Log "WARN: removing stale lock file (age: $([int]$age.TotalHours)h)"
  Remove-Item $lockFile -Force -ErrorAction SilentlyContinue
}

$sw = [Diagnostics.Stopwatch]::StartNew()
$exitCode = 0
$errMsg = ""
Set-Content -Path $lockFile -Value "$PID $(Get-Date -Format o)" -Encoding UTF8

try {
  Set-Location $InstallDir
  $env:ENV_FILE = Join-Path $InstallDir ".env"
  $env:DATA_DIR = $data
  $env:Path = "$InstallDir\bin;$InstallDir\venv\Scripts;$env:Path"
  $env:PYTHONPATH = $app
  $env:PYTHONUNBUFFERED = "1"
  $env:COURSE_YOUTUBE_CHANNEL = $ExpectedChannel

  $py = Join-Path $InstallDir "venv\Scripts\python.exe"
  if (-not (Test-Path $py)) { $py = Join-Path $InstallDir ".venv\Scripts\python.exe" }
  if (-not (Test-Path $py)) { $py = "python" }

  # Ensure dashboard scheduled task is alive
  try {
    $dashTask = Get-ScheduledTask -TaskName "course-dashboard" -ErrorAction SilentlyContinue
    if ($dashTask -and $dashTask.State -ne "Running") {
      Start-ScheduledTask -TaskName "course-dashboard"
      Write-Log "Restarted course-dashboard task (port $DashboardPort)"
    }
  } catch {
    Write-Log "WARN: could not verify course-dashboard task: $($_.Exception.Message)"
  }

  Write-Log "START: course automate (tts=$TtsProvider, publish=$Publish)"
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    & $py -m videogen course automate `
      --all-courses `
      --manifests-dir (Join-Path $app "config\courses") `
      --courses-dir (Join-Path $app "courses") `
      --library-dir (Join-Path $data "courses") `
      --bundles-dir (Join-Path $data "bundles") `
      --tts-provider $TtsProvider `
      --render `
      --auto-approve `
      --publish $Publish 2>&1 | ForEach-Object { Write-Log "$_" }
    $exitCode = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prevEap
  }
  Write-Log "END: course automate exit=$exitCode"
} catch {
  $exitCode = 1
  $errMsg = $_.Exception.Message
  Write-Log "ERROR: $errMsg"
} finally {
  $sw.Stop()
  Remove-Item $lockFile -Force -ErrorAction SilentlyContinue
  $summary = [ordered]@{
    timestamp = (Get-Date -Format o)
    exit_code = $exitCode
    duration_sec = [Math]::Round($sw.Elapsed.TotalSeconds, 1)
    tts_provider = $TtsProvider
    publish = $Publish
    error = $errMsg
  }
  try { $summary | ConvertTo-Json | Set-Content -Path $statusFile -Encoding UTF8 } catch {}
}
exit $exitCode
