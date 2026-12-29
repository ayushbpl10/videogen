<#
  Helper script installed to C:\videogen\course-dashboard.ps1 by deploy-courses-ssh.ps1 / .sh.
  Matches C:\videogen\run.ps1 layout: venv\Scripts\python.exe, app\, bin\, .env (reusing existing
  YOUTUBE_* token for thegdportfolio) and serves the read-only Course Studio dashboard on 127.0.0.1:8090.
#>
param(
  [string]$InstallDir = "C:\videogen",
  [string]$HostAddr = "127.0.0.1",
  [int]$Port = 8090
)
$ErrorActionPreference = "Stop"
Set-Location $InstallDir
$env:ENV_FILE = Join-Path $InstallDir ".env"
$env:DATA_DIR = Join-Path $InstallDir "data"
$env:Path = "$InstallDir\bin;$InstallDir\venv\Scripts;$env:Path"
$env:PYTHONPATH = Join-Path $InstallDir "app"
$env:PYTHONUNBUFFERED = "1"
$env:COURSE_YOUTUBE_CHANNEL = if ($env:COURSE_YOUTUBE_CHANNEL) { $env:COURSE_YOUTUBE_CHANNEL } else { "thegdportfolio" }

$py = Join-Path $InstallDir "venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = Join-Path $InstallDir ".venv\Scripts\python.exe" }
if (-not (Test-Path $py)) { $py = "python" }

$logDir = Join-Path $InstallDir "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
& $py -m videogen course dashboard --host $HostAddr --port $Port --manifests-dir "$InstallDir\app\config\courses" --courses-dir "$InstallDir\app\courses" --library-dir "$InstallDir\data\courses" --bundles-dir "$InstallDir\data\bundles" *>> (Join-Path $logDir "course-dashboard.log")
