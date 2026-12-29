<#
  Helper script installed to C:\videogen\course-dashboard.ps1.
  Matches C:\videogen\run.ps1 layout: venv\Scripts\python.exe, app\, bin\, .env (reusing existing
  YOUTUBE_* token) and serves the read-only Course Studio dashboard on 127.0.0.1:8090.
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

$py = Join-Path $InstallDir "venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = Join-Path $InstallDir ".venv\Scripts\python.exe" }
if (-not (Test-Path $py)) { $py = "python" }

$logDir = Join-Path $InstallDir "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$logFile = Join-Path $logDir "course-dashboard.log"

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
  & $py -m videogen course dashboard `
    --host $HostAddr `
    --port $Port `
    --manifests-dir "$InstallDir\app\config\courses" `
    --courses-dir "$InstallDir\app\courses" `
    --library-dir "$InstallDir\data\courses" `
    --bundles-dir "$InstallDir\data\bundles" 2>&1 | ForEach-Object {
      $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $_"
      try { Add-Content -Path $logFile -Value $line -Encoding UTF8 } catch {}
    }
} finally {
  $ErrorActionPreference = $prevEap
}
