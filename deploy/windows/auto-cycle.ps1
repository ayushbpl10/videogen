<#
  Closed-loop automated redeploy, monitoring, self-healing, verification & feedback cycle for videogen.
  Stores all logs, pulled failure reports, and cycle state under data\feedback\ (gitignored via data/).

  Redeploys ONLY when origin/<branch> has new commits (-OnlyIfChanged). Every cycle captures both
  stdout and stderr (2>&1), pulls remote workflow/verification/failure JSONs, applies safe
  deterministic self-healing on the next cycle (quota cooldown, progressive compression on IG
  ProcessingFailedError), and writes data\feedback\latest-feedback.json for AI code-fix loops.

  Requires passwordless SSH key auth (DEPLOY_SSH_KEY in .env.deploy) for unattended runs.

  Examples:
    .\deploy\windows\auto-cycle.ps1 -Once
    .\deploy\windows\auto-cycle.ps1 -StopWhenClean -IntervalMinutes 15
    .\deploy\windows\auto-cycle.ps1 -InstallTask -IntervalMinutes 30
    .\deploy\windows\auto-cycle.ps1 -Once -DryRun
#>
param(
  [string]$EnvFile = "",
  [ValidateSet("main", "cartoon", "both")][string]$Pipeline = "both",
  [int]$IntervalMinutes = 15,
  [int]$IdleMinutes = 60,
  [int]$RefreshCooldownMinutes = 65,
  [int]$MaxCycles = 0,
  [int]$MaxSameFailures = 3,
  [switch]$Once,
  [switch]$StopWhenClean,
  [switch]$InstallTask,
  [switch]$DryRun
)
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).ProviderPath
$redeployScript = Join-Path $PSScriptRoot "redeploy-ssh.ps1"
$fbRoot = Join-Path $repoRoot "data\feedback"
$remoteFbDir = Join-Path $fbRoot "remote"
$statePath = Join-Path $fbRoot "auto-cycle-state.json"
$latestFeedbackPath = Join-Path $fbRoot "latest-feedback.json"
New-Item -ItemType Directory -Force $fbRoot, $remoteFbDir | Out-Null

if ($InstallTask) {
  $taskName = "videogen-autocycle"
  $argStr = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Once -Pipeline $Pipeline -IntervalMinutes $IntervalMinutes -RefreshCooldownMinutes $RefreshCooldownMinutes -MaxSameFailures $MaxSameFailures"
  if ($EnvFile) { $argStr += " -EnvFile `"$EnvFile`"" }
  $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argStr -WorkingDirectory $repoRoot
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
  if ($DryRun) {
    Write-Host "[DRY RUN] Would register scheduled task '$taskName': powershell.exe $argStr" -ForegroundColor Yellow
  } else {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Registered scheduled task '$taskName' (every $IntervalMinutes min)." -ForegroundColor Green
    Write-Host "Feedback JSON: $latestFeedbackPath" -ForegroundColor Gray
  }
  exit 0
}

function Load-State {
  if (Test-Path $statePath) {
    try { return Get-Content $statePath -Raw -Encoding UTF8 | ConvertFrom-Json } catch {}
  }
  return [pscustomobject]@{
    cycle = 0
    last_refresh_skip_until = ""
    last_failure_sig = ""
    same_failure_streak = 0
    compress_level = 0
  }
}

function Save-State($State) {
  $State | ConvertTo-Json -Depth 6 | Set-Content -Path $statePath -Encoding UTF8
}

function Get-RecentFailures([string]$Dir) {
  $items = @()
  if (-not (Test-Path $Dir)) { return $items }
  Get-ChildItem $Dir -Filter "*.json" -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notin @("workflow-latest.json", "verification_main.json", "verification_cartoon.json") } |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 10 |
    ForEach-Object {
      try {
        $f = Get-Content $_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        $tb = [string]($f.traceback)
        if ($tb.Length -gt 800) { $tb = $tb.Substring($tb.Length - 800) }
        $items += [ordered]@{
          file = $_.Name
          id = $f.id
          timestamp = $f.timestamp
          kind = $f.kind
          stage = $f.stage
          error_type = $f.error_type
          error_message = $f.error_message
          traceback_tail = $tb
        }
      } catch {}
    }
  return $items
}

function Build-Feedback($State, [int]$Cycle, [string]$CycleLog, [bool]$SshOk, [string]$SshErr) {
  $wf = $null
  $wfPath = Join-Path $remoteFbDir "workflow-latest.json"
  if (Test-Path $wfPath) {
    try { $wf = Get-Content $wfPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch {}
  }
  $ver = [ordered]@{}
  $totalIssues = 0
  $metaIssues = 0
  $igIssues = 0
  $ytIssues = 0
  foreach ($p in @("main", "cartoon")) {
    if ($Pipeline -ne "both" -and $Pipeline -ne $p) { continue }
    $vp = Join-Path $remoteFbDir "verification_$p.json"
    if (Test-Path $vp) {
      try {
        $v = Get-Content $vp -Raw -Encoding UTF8 | ConvertFrom-Json
        $ver[$p] = $v
        $totalIssues += @($v.issues).Count
        foreach ($it in @($v.issues)) {
          $joined = (@($it.problems) -join " ")
          if ($joined -match "metadata") { $metaIssues++ }
          if ($joined -match "Instagram") { $igIssues++ }
          if ($joined -match "YouTube") { $ytIssues++ }
        }
      } catch {}
    }
  }
  $recentFailures = @(Get-RecentFailures $remoteFbDir)
  $wfFailed = if ($wf) { [int]$wf.failed } else { 0 }
  $hasProcessingFailed = $false
  $hasQuotaError = $false
  $hasCodeError = $false
  foreach ($f in $recentFailures) {
    $msg = "$($f.error_type) $($f.error_message)"
    if ($msg -match "ProcessingFailedError") { $hasProcessingFailed = $true }
    if ($msg -match "quota|429|PerDay|404|safety reviewer unavailable") { $hasQuotaError = $true }
    if ($f.error_type -and $f.error_type -notin @("RuntimeError", "TimeoutError", "ConnectionError") -and $f.kind -ne "verification_failed" -and $f.kind -ne "provider_exhausted" -and -not ($f.kind -eq "workflow_failed" -and $f.stage -match "^verify_")) {
      $hasCodeError = $true
    }
  }
  if ($metaIssues -gt 0 -and (Test-Path $CycleLog)) {
    $logTail = (Get-Content $CycleLog -Tail 200 -ErrorAction SilentlyContinue) -join "`n"
    if ($logTail -match "safety reviewer unavailable|quota|429|404") { $hasQuotaError = $true }
    if ($logTail -match "ProcessingFailedError") { $hasProcessingFailed = $true }
  }

  $sigParts = @()
  if (-not $SshOk) { $sigParts += "ssh_failed:$SshErr" }
  if ($wfFailed -gt 0) { $sigParts += "wf_failed:$wfFailed" }
  $sigParts += "issues:$totalIssues(yt=$ytIssues,ig=$igIssues,meta=$metaIssues)"
  if ($recentFailures.Count -gt 0) { $sigParts += "top:$($recentFailures[0].kind):$($recentFailures[0].error_type)" }
  $sig = ($sigParts -join "|")
  if ($sig -eq $State.last_failure_sig -and ($totalIssues -gt 0 -or $wfFailed -gt 0 -or -not $SshOk)) {
    $State.same_failure_streak = [int]$State.same_failure_streak + 1
  } else {
    $State.same_failure_streak = if ($totalIssues -gt 0 -or $wfFailed -gt 0 -or -not $SshOk) { 1 } else { 0 }
  }
  $State.last_failure_sig = $sig

  $autoActions = @()
  if ($hasQuotaError) {
    $State.last_refresh_skip_until = (Get-Date).AddMinutes($RefreshCooldownMinutes).ToString("o")
    $autoActions += "pause_refresh_until_$($State.last_refresh_skip_until)"
  }
  if ($hasProcessingFailed -and $igIssues -gt 0) {
    $State.compress_level = [math]::Min([int]$State.compress_level + 1, 3)
    $autoActions += "progressive_compress_level_$($State.compress_level)"
  } elseif ($igIssues -eq 0) {
    $State.compress_level = 0
  }

  $needsCodeFix = $false
  $recommendations = @()
  if (-not $SshOk) {
    $status = "SSH_FAILED"
    $recommendations += "Check SSH connectivity / DEPLOY_SSH_KEY passwordless auth and inspect $CycleLog"
    if ($State.same_failure_streak -ge $MaxSameFailures) { $needsCodeFix = $true }
  } elseif ($totalIssues -eq 0 -and $wfFailed -eq 0) {
    $status = "HEALTHY"
    $recommendations += "All verified videos pass YouTube, Instagram Shorts, and metadata checks."
  } else {
    if ($hasCodeError -or ($State.same_failure_streak -ge $MaxSameFailures -and -not $hasQuotaError)) {
      $status = "NEEDS_CODE_FIX"
      $needsCodeFix = $true
      $recommendations += "Inspect recent_failures tracebacks and cycle log, fix code, run 100% coverage Docker tests, commit & push; next cycle auto-redeploys."
    } else {
      $status = "RETRYING"
      if ($hasProcessingFailed) { $recommendations += "Next cycle will re-compress large failing Shorts and retry Instagram uploads." }
      if ($hasQuotaError) { $recommendations += "LLM quota/404 detected; refresh-metadata paused until cooldown expires." }
      if ($ytIssues -gt 0) { $recommendations += "Missing YouTube uploads will be retried automatically." }
    }
  }

  $feedback = [ordered]@{
    timestamp = (Get-Date).ToString("o")
    cycle = $Cycle
    status = $status
    needs_code_fix = $needsCodeFix
    redeployed = if ($wf) { [bool]$wf.redeployed } else { $false }
    git_head = if ($wf) { [string]$wf.git_head } else { "" }
    workflow_failed = $wfFailed
    total_issues = $totalIssues
    issue_counts = [ordered]@{ youtube = $ytIssues; instagram = $igIssues; metadata = $metaIssues }
    failure_signature = $sig
    same_failure_streak = [int]$State.same_failure_streak
    auto_actions_next_cycle = $autoActions
    recommended_actions = $recommendations
    verification = $ver
    recent_failures = $recentFailures
    ssh_error = $SshErr
    log_file = $CycleLog
  }
  $feedback | ConvertTo-Json -Depth 10 | Set-Content -Path $latestFeedbackPath -Encoding UTF8
  return $feedback
}

$state = Load-State
$runCount = 0

while ($true) {
  $runCount++
  $state.cycle = [int]$state.cycle + 1
  $ts = Get-Date -Format "yyyyMMdd-HHmmss"
  $cycleLog = Join-Path $fbRoot "cycle-$ts.log"

  $redeployParams = @{
    Pipeline = $Pipeline
    OnlyIfChanged = $true
    RunRetry = $true
    FeedbackDir = $remoteFbDir
  }
  if ($EnvFile) { $redeployParams["EnvFile"] = $EnvFile }
  if ($state.cycle -eq 1) { $redeployParams["EnableCartoonIg"] = $true }

  $needRefresh = $true
  if (Test-Path $latestFeedbackPath) {
    try {
      $prevFb = Get-Content $latestFeedbackPath -Raw -Encoding UTF8 | ConvertFrom-Json
      if ($null -ne $prevFb.issue_counts -and [int]$prevFb.issue_counts.metadata -eq 0 -and $prevFb.verification) {
        $needRefresh = $false
      }
    } catch {}
  }
  $skipRefresh = -not $needRefresh
  if ($state.last_refresh_skip_until) {
    try {
      if ((Get-Date) -lt [datetime]$state.last_refresh_skip_until) { $skipRefresh = $true }
    } catch {}
  }
  if (-not $skipRefresh) { $redeployParams["RunRefresh"] = $true }

  if ([int]$state.compress_level -ge 3) {
    $redeployParams["CompressLarge"] = $true
    $redeployParams["MaxMb"] = 3
    $redeployParams["RecompressCrf"] = 35
    $redeployParams["MaxRateKbps"] = 700
  } elseif ([int]$state.compress_level -eq 2) {
    $redeployParams["CompressLarge"] = $true
    $redeployParams["MaxMb"] = 4
    $redeployParams["RecompressCrf"] = 33
    $redeployParams["MaxRateKbps"] = 950
  } elseif ([int]$state.compress_level -eq 1) {
    $redeployParams["CompressLarge"] = $true
    $redeployParams["MaxMb"] = 5
    $redeployParams["RecompressCrf"] = 31
    $redeployParams["MaxRateKbps"] = 1200
  }

  $argPreview = ($redeployParams.GetEnumerator() | ForEach-Object { if ($_.Value -is [bool]) { "-$($_.Key)" } else { "-$($_.Key) $($_.Value)" } }) -join " "
  Write-Host "`n==> [Cycle $($state.cycle)] $(Get-Date -Format 's') | redeploy-ssh.ps1 $argPreview" -ForegroundColor Cyan

  if ($DryRun) {
    Write-Host "[DRY RUN] Would run: $redeployScript $argPreview" -ForegroundColor Yellow
    Write-Host "[DRY RUN] Would write feedback to: $latestFeedbackPath" -ForegroundColor Yellow
    exit 0
  }

  $sshOk = $true
  $sshErr = ""
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    & $redeployScript @redeployParams 2>&1 | ForEach-Object {
      if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { $_ }
    } | Tee-Object -FilePath $cycleLog
    if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
      $wfCheck = Join-Path $remoteFbDir "workflow-latest.json"
      if (-not (Test-Path $wfCheck)) {
        $sshOk = $false
        $sshErr = "redeploy-ssh exited $LASTEXITCODE"
      }
    }
  } catch {
    $errTxt = $_.Exception.Message
    if ($errTxt -match "Workflow completed with failures" -and (Test-Path (Join-Path $remoteFbDir "workflow-latest.json"))) {
      Write-Host "[Cycle $($state.cycle)] Workflow reported verification/step failures (feedback pulled)." -ForegroundColor Yellow
    } else {
      $sshOk = $false
      $sshErr = $errTxt
      Add-Content -Path $cycleLog -Value "[AUTO-CYCLE ERROR] $sshErr" -Encoding UTF8
      Write-Host "[Cycle $($state.cycle)] SSH/workflow error: $sshErr" -ForegroundColor Yellow
    }
  } finally {
    $ErrorActionPreference = $prevEap
  }

  $fb = Build-Feedback -State $state -Cycle $state.cycle -CycleLog $cycleLog -SshOk $sshOk -SshErr $sshErr
  Save-State $state

  $sc = if ($fb.status -eq "HEALTHY") { "Green" } elseif ($fb.status -eq "NEEDS_CODE_FIX") { "Red" } else { "Yellow" }
  Write-Host ("==> [Cycle {0}] STATUS={1} | issues={2} (yt={3} ig={4} meta={5}) | streak={6} | feedback={7}" -f $fb.cycle, $fb.status, $fb.total_issues, $fb.issue_counts.youtube, $fb.issue_counts.instagram, $fb.issue_counts.metadata, $fb.same_failure_streak, $latestFeedbackPath) -ForegroundColor $sc

  if ($Once) {
    if ($fb.status -eq "HEALTHY") { exit 0 }
    if ($fb.status -eq "NEEDS_CODE_FIX") { exit 2 }
    exit 1
  }
  if ($StopWhenClean -and $fb.status -eq "HEALTHY") {
    Write-Host "All checks HEALTHY; stopping cycle." -ForegroundColor Green
    exit 0
  }
  if ($MaxCycles -gt 0 -and $runCount -ge $MaxCycles) {
    Write-Host "Reached MaxCycles=$MaxCycles; stopping." -ForegroundColor Gray
    exit 0
  }

  $waitMins = if ($fb.status -eq "HEALTHY") { $IdleMinutes } else { $IntervalMinutes }
  Write-Host "Sleeping $waitMins minute(s) before next cycle..." -ForegroundColor Gray
  Start-Sleep -Seconds ($waitMins * 60)
}
