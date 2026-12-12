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
  [ValidateRange(0.25, 6)] [double]$Cpus = 4,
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
  if ((Get-Load) -gt 6) { Write-Log "VM load above 6; nothing started"; exit 4 }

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
  Write-Log "started $Kind job: cpus=$Cpus memory=$Memory"

  $paused = $false; $calm = 0; $pauses = 0
  while ((docker @ctx inspect -f "{{.State.Running}}" $container) -eq "true") {
    Start-Sleep -Seconds 10
    $bad = Get-Unhealthy; $load = Get-Load
    if (-not $paused -and ($bad -or $load -gt 10)) {
      docker @ctx pause $container | Out-Null; $paused = $true; $pauses++; $calm = 0
      Write-Log "paused: unhealthy=[$($bad -join ',')] load=$load"
    } elseif ($paused) {
      if (-not $bad -and $load -lt 6) { $calm++ } else { $calm = 0 }
      if ($calm -ge 3) { docker @ctx unpause $container | Out-Null; $paused = $false; Write-Log "resumed: load=$load" }
    }
  }
  $code = docker @ctx inspect -f "{{.State.ExitCode}}" $container
  docker @ctx logs --tail 20 $container 2>&1 | ForEach-Object { Write-Host $_ }
  docker @ctx rm $container | Out-Null
  $restarted = @(); $after = Get-Starts
  for ($i = 0; $i -lt $trading.Count; $i++) { if ($starts[$i] -ne $after[$i]) { $restarted += $trading[$i] } }
  Write-Log "finished: exit=$code pauses=$pauses trading restarts during job=[$($restarted -join ',')]"
  exit [int]$code
} finally { $lock.Dispose() }
