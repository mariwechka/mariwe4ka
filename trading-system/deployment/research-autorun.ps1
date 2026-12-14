<#
Stage 45 autonomous research trigger (Task Scheduler "ATS-Research-Autorun", hourly).
Starts only pre-registered work whose own gate says it may run, always through research-job.ps1 (one heavy job,
<= 4 CPU, paused under load, deferred when D: is short of space):
  E3/E4  once e34.status().train_allowed is true in the ec43 agent's status (protocol40: 14 days, coverage >= 95 %,
         stale <= 1 %); one fit, never repeated over an existing result. The date alone never starts it.
Confirmations of ec42/ec43/ec44 are run by their agents themselves and are not started here.
Writes deployment/backups/watchdog/research-autorun.json for the panel.
#>
param([switch]$DryRun)
$ErrorActionPreference = "Stop"
$ctx = @("--context", "desktop-linux")
$repo = Split-Path $PSScriptRoot -Parent
$statePath = Join-Path $repo "deployment/backups/watchdog/research-autorun.json"
function Write-State($task, $state, $detail) {
  [ordered]@{ utc = [DateTimeOffset]::UtcNow.ToString("o"); task = $task; state = $state; detail = $detail } |
    ConvertTo-Json -Compress -Depth 4 | Set-Content -LiteralPath $statePath -Encoding UTF8
}
try {
  $status = (docker @ctx exec ats-stage20-api-1 cat /app/data/stage43_status.json) -join "`n" | ConvertFrom-Json
  $e = $status.e34
  if (-not $e) { Write-State "E3/E4" "unknown" "ec43 agent status has no e34 block"; exit 0 }
  if (-not $e.train_allowed) {
    Write-State "E3/E4" "waiting" ([ordered]@{ days_left = $e.days_left; required_days = $e.required_days }); exit 0
  }
  # The running agent can have loaded stage 45 code. Verify readiness with the current source
  # before downloading frames. e34.run checks the same requirement again on a data snapshot.
  $checked = docker @ctx exec -w /src ats-research-ec43agent python -B -c 'import json,time; from research.predictive.micro_models import readiness; print(json.dumps(readiness("/app/data/micro.sqlite3", int(time.time()))))'
  if ($LASTEXITCODE -ne 0) { throw "E3/E4 readiness check failed" }
  $gate = ($checked -join "`n") | ConvertFrom-Json
  if (-not $gate.ready) {
    Write-State "E3/E4" "waiting" ([ordered]@{ reason = "registered order-book coverage gate"; symbols = $gate.symbols })
    exit 0
  }
  $done = docker @ctx run --rm -v ats-research-data:/d alpine:3 sh -c 'grep -qs "\"status\": \"trained\"" /d/e34-result.json && echo yes'
  if ($done -eq "yes") { Write-State "E3/E4" "trained" "result in ats-research-data:/e34-result.json"; exit 0 }
  if ($DryRun) { Write-State "E3/E4" "ready (dry run)" "would download candles and start the fit"; exit 0 }
  Write-State "E3/E4" "downloading" "16 days of OKX 1m candles"
  # Light, network-only step (no SQLite access): 0.5 CPU.
  docker @ctx run --rm --cpus 0.5 --memory 1g --cpu-shares 128 -v ats-research-data:/data -v "${repo}:/src:ro" -w /src `
    -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python ats-stage41-research -m research.predictive.data /data/e34-frames 16 | Out-Null
  if ($LASTEXITCODE) { Write-State "E3/E4" "download_failed" "exit $LASTEXITCODE; retried next hour"; exit 0 }
  Write-State "E3/E4" "queued" "research-job.ps1 e34train"
  & (Join-Path $PSScriptRoot "research-job.ps1") -Name e34train -Image ats-stage41-research -Cpus 2 -Memory 4g `
    -Mounts @("ats-research-data:/data", "ats-stage20_ats_data:/vol") `
    -Command @("python", "-m", "research.predictive.e34run", "/data/e34-frames", "/vol/micro.sqlite3", "/data/e34-result.json")
  $code = $LASTEXITCODE
  Write-State "E3/E4" ($(if ($code -eq 0) { "finished" } elseif ($code -in 3, 4) { "deferred" } else { "failed" })) "research-job exit $code"
} catch {
  try { Write-State "E3/E4" "error" $_.Exception.Message } catch { }
}
