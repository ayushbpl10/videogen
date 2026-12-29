<#
  Native Windows install (no Docker): Node + ffmpeg + OpenReels + Python venv + videogen,
  registered as a startup scheduled task that runs the daily scheduler.
  Run in an elevated PowerShell:  .\deploy\windows\install.ps1 [-InstallDir C:\videogen]
#>
param(
  [string]$InstallDir = "C:\videogen",
  [string]$SourceDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
  [string]$PnpmVersion = "10.34.9"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Run($exe, $argList, $dir) {
  Push-Location $dir
  try { & $exe @argList; if ($LASTEXITCODE -ne 0) { throw "$exe $($argList -join ' ') failed ($LASTEXITCODE)" } } finally { Pop-Location }
}

foreach ($t in "node", "git", "python") { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { throw "$t is required on PATH" } }
if ([int]((node -v).TrimStart("v").Split(".")[0]) -lt 22) { throw "Node 22+ required, found $(node -v)" }

$app = Join-Path $InstallDir "app"
$orDir = Join-Path $InstallDir "openreels"
$bin = Join-Path $InstallDir "bin"
$venv = Join-Path $InstallDir "venv"
$data = Join-Path $InstallDir "data"
$logs = Join-Path $InstallDir "logs"
New-Item -ItemType Directory -Force $InstallDir, $bin, $data, $logs | Out-Null

Step "Back up config (it is never overwritten by an upgrade)"
$backup = Join-Path $InstallDir ("backup\" + (Get-Date -Format "yyyyMMdd-HHmmss"))
New-Item -ItemType Directory -Force $backup | Out-Null
foreach ($f in @(".env", "topics.yaml", "cartoons.yaml", "data\settings.json", "data\state.json", "data\state_cartoon.json", "data\genvis_usage.json")) {
  $src = Join-Path $InstallDir $f
  if (Test-Path $src) { Copy-Item $src (Join-Path $backup ($f -replace "[\\/]", "_")) -Force }
}
Get-ChildItem (Join-Path $InstallDir "backup") -Directory | Sort-Object Name -Descending | Select-Object -Skip 10 | Remove-Item -Recurse -Force

Step "Sync videogen code to $app"
New-Item -ItemType Directory -Force $app | Out-Null
robocopy $SourceDir $app /MIR /XD .git data output __pycache__ .venv .pytest_cache tests /XF .env /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }
$global:LASTEXITCODE = 0
# keep user-edited topics file across upgrades
$topics = Join-Path $InstallDir "topics.yaml"
if (-not (Test-Path $topics)) { Copy-Item (Join-Path $app "config\topics.yaml") $topics }
$cartoons = Join-Path $InstallDir "cartoons.yaml"
if (-not (Test-Path $cartoons)) { Copy-Item (Join-Path $app "config\cartoons.yaml") $cartoons }

Step "ffmpeg"
if (-not (Test-Path (Join-Path $bin "ffmpeg.exe")) -and -not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  $zip = Join-Path $env:TEMP "ffmpeg.zip"
  Invoke-WebRequest "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
  $expected = (Invoke-WebRequest "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256" -UseBasicParsing).Content.ToString().Trim().Split()[0]
  if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $expected.ToUpper()) { Remove-Item $zip -Force; throw "ffmpeg checksum mismatch" }
  $x = Join-Path $env:TEMP "ffmpeg-x"; Remove-Item $x -Recurse -Force -ErrorAction SilentlyContinue
  Expand-Archive $zip $x -Force
  Get-ChildItem $x -Recurse -Include ffmpeg.exe, ffprobe.exe | Copy-Item -Destination $bin -Force
}

Step "OpenReels (pinned)"
$ref = (Select-String -Path (Join-Path $app "Dockerfile") -Pattern "ARG OPENREELS_REF=(\w+)").Matches[0].Groups[1].Value
if (-not (Test-Path (Join-Path $orDir "package.json"))) {
  New-Item -ItemType Directory -Force $orDir | Out-Null
  Run git @("init", "-q") $orDir
  Run git @("remote", "add", "origin", "https://github.com/tsensei/OpenReels.git") $orDir
  Run git @("fetch", "-q", "--depth", "1", "origin", $ref) $orDir
  Run git @("checkout", "-q", "FETCH_HEAD") $orDir
}
$args_ts = Join-Path $orDir "src\cli\args.ts"
$c = [IO.File]::ReadAllText($args_ts)
if (-not $c.Contains('Disable AI video')) {
  $needle = '    .option("--usage",'
  if (-not $c.Contains($needle)) { throw "OpenReels args.ts layout changed; cannot patch" }
  $add = '    .option("--no-music", "Disable music").option("--no-video", "Disable AI video").option("--no-stock-verify", "Disable stock verification")' + "`n"
  [IO.File]::WriteAllText($args_ts, $c.Replace($needle, $add + $needle), (New-Object Text.UTF8Encoding($false)))
}
# Upstream spawns "npx" for the Kokoro worker, which fails on Windows (npx is npx.cmd). Use node + tsx directly.
$kokoro = Join-Path $orDir "src\providers\tts\kokoro.ts"
$k = [IO.File]::ReadAllText($kokoro)
if (-not $k.Contains("tsx/dist/cli.mjs")) {
  $k2 = [regex]::Replace($k, '"npx",\s*\["tsx", WORKER_PATH, configPath\]', 'process.execPath, [fileURLToPath(new URL("../../../node_modules/tsx/dist/cli.mjs", import.meta.url)), WORKER_PATH, configPath]')
  if ($k2 -eq $k) { throw "OpenReels kokoro.ts layout changed; cannot patch" }
  [IO.File]::WriteAllText($kokoro, $k2, (New-Object Text.UTF8Encoding($false)))
}
$env:Path = "$bin;$env:Path"
$env:ONNXRUNTIME_NODE_INSTALL_CUDA = "skip"
$env:CI = "true"
Run corepack @("enable") $orDir
Run corepack @("prepare", "pnpm@$PnpmVersion", "--activate") $orDir
Run pnpm @("install", "--frozen-lockfile", "--filter=!docs") $orDir
Run pnpm @("exec", "remotion", "browser", "ensure") $orDir

Step "Python venv"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) { Run python @("-m", "venv", $venv) $InstallDir }
Run (Join-Path $venv "Scripts\pip.exe") @("install", "--quiet", "-r", (Join-Path $app "requirements.txt")) $InstallDir

Step "Config"
$envFile = Join-Path $InstallDir ".env"
if (-not (Test-Path $envFile)) { Copy-Item (Join-Path $app ".env.example") $envFile; Write-Host "Created $envFile - fill in your keys." -ForegroundColor Yellow }
(Get-Content (Join-Path $PSScriptRoot "run.ps1") -Raw).Replace("__INSTALL_DIR__", $InstallDir) | Set-Content (Join-Path $InstallDir "run.ps1") -Encoding UTF8
# Lock down secrets file to Administrators + SYSTEM
icacls $envFile /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" | Out-Null

Step "Scheduled task 'videogen' (starts at boot, restarts on failure)"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\run.ps1`" serve"
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 5) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "videogen" -Action $action -Trigger $trigger -Settings $settings -User "SYSTEM" -RunLevel Highest -Force | Out-Null

Write-Host "`nInstalled. Next:" -ForegroundColor Green
Write-Host "  1. Edit $envFile (keys) and $topics (topics)"
Write-Host "  2. Test:   powershell -File $InstallDir\run.ps1 run --category space --no-upload"
Write-Host "  3. Start:  Start-ScheduledTask videogen   (logs: $logs\videogen.log)"
