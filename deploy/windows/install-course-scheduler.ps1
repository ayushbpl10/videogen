<#
  Registers two permanent Windows Scheduled Tasks on C:\videogen:
    1. 'course-dashboard'    -> runs at boot, restarts on failure, serves http://127.0.0.1:8090/
    2. 'course-auto-publish' -> runs every 24 hours (daily at -DailyTime, StartWhenAvailable),
                                renders missing MP4s and publishes the next YouTube batch cleanly

  Run once in elevated RDP PowerShell on the VM:
    powershell -ExecutionPolicy Bypass -File C:\videogen-src\repo\deploy\windows\install-course-scheduler.ps1 -RunNow
#>
param(
  [string]$InstallDir = "C:\videogen",
  [string]$RepoDir = "C:\videogen-src\repo",
  [string]$DailyTime = "09:00",
  [int]$DashboardPort = 8090,
  [ValidateSet("estimate", "edge_tts", "gemini_tts", "elevenlabs")][string]$TtsProvider = "edge_tts",
  [string]$Publish = "udemy_bundle,youtube",
  [string]$ExpectedChannel = "",
  [switch]$RunNow
)
$ErrorActionPreference = "Stop"

$app = Join-Path $InstallDir "app"
New-Item -ItemType Directory -Force $app, (Join-Path $InstallDir "logs"), (Join-Path $InstallDir "data\courses"), (Join-Path $InstallDir "data\bundles") | Out-Null

# 1. Sync latest course studio code & helper scripts into C:\videogen
Write-Host "==> Syncing latest Course Studio code from $RepoDir to $InstallDir" -ForegroundColor Cyan
New-Item -ItemType Directory -Force (Join-Path $app "videogen\course_studio"), (Join-Path $app "config\courses"), (Join-Path $app "courses") | Out-Null
Copy-Item -Recurse -Force (Join-Path $RepoDir "videogen\course_studio\*") (Join-Path $app "videogen\course_studio\")
Copy-Item -Force (Join-Path $RepoDir "videogen\cli.py") (Join-Path $app "videogen\cli.py")
Copy-Item -Recurse -Force (Join-Path $RepoDir "config\courses\*") (Join-Path $app "config\courses\")
Copy-Item -Recurse -Force (Join-Path $RepoDir "courses\*") (Join-Path $app "courses\")
Copy-Item -Force (Join-Path $RepoDir "deploy\windows\course-dashboard.ps1") (Join-Path $InstallDir "course-dashboard.ps1")
Copy-Item -Force (Join-Path $RepoDir "deploy\windows\course-auto-publish.ps1") (Join-Path $InstallDir "course-auto-publish.ps1")

$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest

# 2. Permanent Dashboard task (always-on, restarts on failure)
Write-Host "==> Registering scheduled task 'course-dashboard' (127.0.0.1:$DashboardPort)" -ForegroundColor Cyan
$dashAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\course-dashboard.ps1`" -InstallDir `"$InstallDir`" -HostAddr 127.0.0.1 -Port $DashboardPort"
$dashTrigger = New-ScheduledTaskTrigger -AtStartup
$dashSettings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 5) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "course-dashboard" -Action $dashAction -Trigger $dashTrigger -Settings $dashSettings -Principal $principal -Force | Out-Null
Stop-ScheduledTask -TaskName "course-dashboard" -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*course dashboard*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-ScheduledTask -TaskName "course-dashboard"

# 3. Daily 24-hour Auto-Publish task
Write-Host "==> Registering scheduled task 'course-auto-publish' (daily at $DailyTime)" -ForegroundColor Cyan
$pubArg = "-NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\course-auto-publish.ps1`" -InstallDir `"$InstallDir`" -TtsProvider $TtsProvider -Publish `"$Publish`" -DashboardPort $DashboardPort"
if ($ExpectedChannel) { $pubArg += " -ExpectedChannel `"$ExpectedChannel`"" }
$pubAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $pubArg
$pubTrigger = New-ScheduledTaskTrigger -Daily -At $DailyTime
$pubSettings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 30) -ExecutionTimeLimit (New-TimeSpan -Hours 8) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "course-auto-publish" -Action $pubAction -Trigger $pubTrigger -Settings $pubSettings -Principal $principal -Force | Out-Null

if ($RunNow) {
  Write-Host "==> Triggering 'course-auto-publish' now in the background" -ForegroundColor Cyan
  Stop-ScheduledTask -TaskName "course-auto-publish" -ErrorAction SilentlyContinue
  Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*course automate*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Remove-Item (Join-Path $InstallDir "data\courses\.auto_publish.lock") -Force -ErrorAction SilentlyContinue
  Start-ScheduledTask -TaskName "course-auto-publish"
}

Write-Host "`nDone! Permanent tasks installed:" -ForegroundColor Green
Get-ScheduledTask -TaskName "course-dashboard", "course-auto-publish" | Format-Table TaskName, State
Write-Host "Dashboard:   http://127.0.0.1:$DashboardPort/"
Write-Host "Worker log:  $InstallDir\logs\course-auto-publish.log"
Write-Host "Last status: $InstallDir\logs\course-auto-publish-latest.json"
