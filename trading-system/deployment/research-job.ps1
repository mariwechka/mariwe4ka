<#
Stage 40 research governor: one heavy job at a time (research or full test run), hard CPU/RAM caps,
lowest CPU priority, and automatic pause while trading containers degrade.

Example:
  pwsh deployment/research-job.ps1 -Name growth40 -Cpus 4 -Memory 3g -Mounts @("C:\...\data:/data") `
       -Command @("python","-m","research.predictive.growth40","/data/stage40-growth.jsonl")
Re-running the same command resumes a job whose script checkpoints (growth40 does).
#>
param(
  [Parameter(Mandatory)] [string]$Name,
  [Parameter(Mandatory)] [string[]]$Command,
  [string]$Image = "ats-stage40-prod",
  [ValidateRange(0.25, 4)] [double]$Cpus = 4,  # stage 45: heavy jobs never above 4 CPU
  [string]$Memory = "2g",
  [string[]]$Mounts = @(),
  [ValidateSet("research", "test")] [string]$Kind = "research"
)
$ErrorActionPreference = "Stop"
if ($Command.Count -eq 1) { $Command = @($Command[0] -split "[\s,]+" | Where-Object { $_ }) }  # pwsh -File passes one string
$ctx = @("--context", "desktop-linux")
$repo = Split-Path $PSScriptRoot -Parent
$trading = "fixed-time", "experimental", "worker", "microstructure", "predictive"
$logDir = Join-Path $env:LOCALAPPDATA "ATS"; New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "research-jobs.log"
function Write-Log($m) { $line = "$(Get-Date -Format s) [$Name] $m"; Add-Content $log $line; Write-Host $line }
# Stage 45: current job state for diag42/health45 and the panel (System Health & Research Progress).
$statePath = Join-Path $repo "deployment/backups/watchdog/research-job.json"
function Write-State($state, $reason, $load) {
  try { [ordered]@{ utc = [DateTimeOffset]::UtcNow.ToString("o"); name = $Name; kind = $Kind; cpus = $Cpus; state = $state
                    reason = $reason; load = $load } | ConvertTo-Json -Compress | Set-Content -LiteralPath $statePath -Encoding UTF8 } catch { }
}
# Stage 45: D: free space from the watchdog's host-metrics.json (refreshed every 3 min). Unknown if older than 15 min.
function Get-FreeD {
  try { $h = Get-Content (Join-Path $repo "deployment/backups/watchdog/host-metrics.json") -Raw | ConvertFrom-Json
        if (([DateTimeOffset]::UtcNow - [DateTimeOffset]::Parse($h.utc)).TotalMinutes -gt 15) { return $null }
        return [double]($h.volumes | Where-Object drive -eq "D").free_gb } catch { return $null }
}
$MinFreeGb = 50  # below this only collectors and trading keep writing; research output waits
function Get-Load { [double]((docker @ctx exec ats-stage20-api-1 cat /proc/loadavg) -split " ")[0] }
function Get-Unhealthy {
  $trading | Where-Object { (docker @ctx inspect -f "{{.State.Health.Status}}" "ats-stage20-$_-1" 2>$null) -ne "healthy" }
}
function Get-Starts { $trading | ForEach-Object { docker @ctx inspect -f "{{.State.StartedAt}}" "ats-stage20-$_-1" } }

# One heavy job in the whole machine: a lock file plus a check for any labelled container still running.
$lockPath = Join-Path $logDir "research.lock"
try { $lock = [IO.File]::Open($lockPath, "OpenOrCreate", "ReadWrite", "None") }
catch { Write-Log "another research job or test run holds the lock; nothing started"; exit 3 }
try {
  $running = docker @ctx ps -q --filter "label=ats.research"
  if ($running) { Write-Log "a labelled research container is still running; nothing started"; exit 3 }
  $bad = Get-Unhealthy
  if ($bad) { Write-Log "trading containers not healthy ($($bad -join ', ')); nothing started"; exit 4 }
  $load0 = Get-Load
  if ($load0 -gt 6) { Write-Log "VM load above 6; nothing started"; Write-State "deferred" "VM load $load0 above 6" $load0; exit 4 }
  $freeD = Get-FreeD
  if ($null -ne $freeD -and $freeD -lt $MinFreeGb) {
    Write-Log "D: free $freeD GB below $MinFreeGb GB; nothing started"; Write-State "deferred" "D: free $freeD GB below $MinFreeGb GB" $load0; exit 4
  }

  $starts = Get-Starts
  $container = "ats-research-$Name"
  docker @ctx rm -f $container 2>$null | Out-Null
  $runArgs = @("run", "-d", "--name", $container, "--label", "ats.research=$Kind", "--cpus", $Cpus, "--memory", $Memory,
            "--memory-swap", $Memory, "--cpu-shares", "128", "--network", "none",
            "-v", "${repo}:/src:ro", "-w", "/src", "-e", "PYTHONDONTWRITEBYTECODE=1")
  foreach ($m in $Mounts) { $runArgs += @("-v", $m) }
  $runArgs += @("--entrypoint", $Command[0], $Image) + $Command[1..($Command.Count - 1)]
  docker @ctx @runArgs | Out-Null
  if ($LASTEXITCODE) { Write-Log "docker run failed ($LASTEXITCODE)"; docker @ctx rm -f $container 2>$null | Out-Null; exit 5 }
  Write-Log "started $Kind job: cpus=$Cpus memory=$Memory"; Write-State "running" "" $load0

  $paused = $false; $calm = 0; $pauses = 0
  while ((docker @ctx inspect -f "{{.State.Running}}" $container) -eq "true") {
    Start-Sleep -Seconds 10
    $bad = Get-Unhealthy; $load = Get-Load
    if (-not $paused -and ($bad -or $load -gt 8)) {
      docker @ctx pause $container | Out-Null; $paused = $true; $pauses++; $calm = 0
      Write-Log "paused: unhealthy=[$($bad -join ',')] load=$load"; Write-State "paused" "unhealthy=[$($bad -join ',')] load=$load" $load
    } elseif ($paused) {
      if (-not $bad -and $load -lt 5) { $calm++ } else { $calm = 0 }
      if ($calm -ge 3) { docker @ctx unpause $container | Out-Null; $paused = $false; Write-Log "resumed: load=$load"; Write-State "running" "resumed" $load }
    }
  }
  $code = docker @ctx inspect -f "{{.State.ExitCode}}" $container
  docker @ctx logs --tail 20 $container 2>&1 | ForEach-Object { Write-Host $_ }
  docker @ctx rm $container | Out-Null
  $restarted = @(); $after = Get-Starts
  for ($i = 0; $i -lt $trading.Count; $i++) { if ($starts[$i] -ne $after[$i]) { $restarted += $trading[$i] } }
  Write-Log "finished: exit=$code pauses=$pauses trading restarts during job=[$($restarted -join ',')]"
  Write-State "finished" "exit=$code pauses=$pauses" (Get-Load)
  exit [int]$code
} finally { $lock.Dispose() }
