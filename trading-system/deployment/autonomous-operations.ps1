param(
    [Parameter(Mandatory)][string]$Docker,
    [Parameter(Mandatory)][string]$Destination,
    [Parameter(Mandatory)][AllowEmptyCollection()][System.Collections.Generic.List[string]]$Problems
)

$ErrorActionPreference = 'Stop'
$ctx = @('--context', 'desktop-linux')
$now = [DateTimeOffset]::UtcNow
$local = $now.ToOffset([TimeSpan]::FromHours(4))
$root = Join-Path $Destination 'autonomous'
$daily = Join-Path $root 'daily'
$results = Join-Path $root 'results'
$null = New-Item -ItemType Directory -Force -Path $daily, $results

function Save-Text([string]$Path, [string]$Value) {
    $temp = "$Path.tmp"
    [IO.File]::WriteAllText($temp, $Value)
    [IO.File]::Move($temp, $Path, $true)
}

function Read-JsonInMonitor([string]$Name) {
    $raw = & $Docker @ctx exec ats-diag42 cat "/app/data/$Name" 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $raw) { throw "cannot read $Name" }
    return ($raw -join "`n") | ConvertFrom-Json -AsHashtable -DateKind String
}

$containers = [ordered]@{}
$names = 'ats-research-ec41','ats-research-ec42ws','ats-research-ec42agent','ats-research-ec43agent','ats-diag42'
$format = '{{.Name}}|{{.State.Status}}|{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}'
$rows = @(& $Docker @ctx inspect --format $format @names 2>$null)
foreach ($line in $rows) {
    $name, $state, $volume = $line.TrimStart('/') -split '\|', 3
    $containers[$name] = $state
    if ($volume -ne 'ats-research-data') {
        $Problems.Add("research_volume_identity_$name")
    } elseif ($state -eq 'exited') {
        $null = & $Docker @ctx start $name 2>$null
        if ($LASTEXITCODE -eq 0) {
            $containers[$name] = 'recovery_requested'
        } else {
            $Problems.Add("research_recovery_failed_$name")
        }
    } elseif ($state -notin @('running', 'restarting')) {
        $Problems.Add("research_container_${name}_$state")
    }
}
foreach ($name in $names) {
    if (-not $containers.Contains($name)) { $Problems.Add("research_container_missing_$name") }
}

$critical = [System.Collections.Generic.List[string]]::new()
$experimentDir = Join-Path $root 'experiment-46.1'
$experimentFile = Join-Path $experimentDir 'status.json'
$previousExperiment = $null
if (Test-Path -LiteralPath $experimentFile) {
    try { $previousExperiment = Get-Content -Raw -LiteralPath $experimentFile | ConvertFrom-Json -AsHashtable -DateKind String }
    catch { $Problems.Add('experiment46_1_archive_unreadable') }
}
if ($containers['ats-diag42'] -eq 'running' -and $previousExperiment.active -ne $false) {
    try {
        $raw = & $Docker @ctx exec -w /src ats-diag42 python -B -m research.predictive.experiment46_1 2>$null
        if ($LASTEXITCODE -ne 0) { throw 'experiment observer failed' }
        if ($raw) {
            $state = ($raw -join "`n") | ConvertFrom-Json -AsHashtable -DateKind String
            $null = New-Item -ItemType Directory -Force -Path $experimentDir
            foreach ($report in $state.checkpoints) {
                $target = Join-Path $experimentDir ("{0:00}h.json" -f [int]$report.hour)
                if (-not (Test-Path -LiteralPath $target)) {
                    Save-Text $target ($report | ConvertTo-Json -Depth 30)
                }
                if ([int]$report.hour -ge 24) {
                    $doc = Join-Path $PSScriptRoot '../docs/research/stage46_1/STAGE46_1_10AZN_EXPERIMENT.md'
                    $current = Get-Content -LiteralPath $doc -Raw
                    $heading = "## Замер $($report.hour) ч"
                    if ($current -notmatch ('(?m)^' + [regex]::Escape($heading) + '\s*$')) {
                        $why = ($report.refusal_reasons.GetEnumerator() | ForEach-Object { "$($_.Key) = $($_.Value)" }) -join ', '
                        $targets = ($report.targets | ForEach-Object {
                            if ($_.reached_at) { "$($_.azn) AZN — $($_.reached_at)" }
                            else { "$($_.azn) AZN — не достигнуто" }
                        }) -join ', '
                        $lines = @(
                            '', '', $heading, '',
                            "Отсечка $($report.cutoff). Записано $($report.recorded_at).",
                            "Старт $($report.initial_azn) AZN / $($report.initial_usdt) USDT. Итог $($report.balance_azn) AZN / $($report.balance_usdt) USDT.",
                            "Чистый результат $($report.net_usdt) USDT, доходность $($report.net_return * 100)%. Комиссии $($report.fees_usdt) USDT, максимальная просадка $($report.max_drawdown * 100)%.",
                            "Сделки $($report.trades), независимые события по сделкам $($report.independent_events), победы $($report.wins), поражения $($report.losses). Win Rate и Profit Factor не определены при отсутствии сделок.",
                            "Циклы HOLD $($report.holds). Сохранено $($report.observed_slots) из $($report.expected_slots) слотов. Причины по наблюдениям моделей — $why.",
                            "Цели — $targets. Причин убытков по сделкам нет, поскольку входов не было.",
                            "Минимальный капитал по лимиту R1 — $($report.minimum_capital_usdt) USDT. Прибыли нет. Журнал не содержит торговой выборки для оценки преимущества.",
                            ''
                        )
                        Save-Text $doc ($current + ($lines -join "`n"))
                    }
                }
            }
            Save-Text $experimentFile ($state | ConvertTo-Json -Depth 30)
        }
    } catch {
        $Problems.Add('experiment46_1_observer_failed')
    }
}

if (Test-Path -LiteralPath (Join-Path $PSScriptRoot '../docs/research/stage46_2/STAGE46_2_MINIMUM_CAPITAL_REPORT.md')) {
    & (Join-Path $PSScriptRoot 'experiment46-2-operations.ps1') -Docker $Docker -Root $root -Problems $Problems -Critical $critical
}
$health = $null
try {
    $health = Read-JsonInMonitor 'health45_status.json'
    if ($now.ToUnixTimeMilliseconds() - [long]$health.generated_ms -gt 300000) {
        $critical.Add('Отчёт монитора просрочен больше чем на 5 минут.')
    }
    foreach ($item in $health.alerts) {
        if ($item.level -eq 'critical') { $critical.Add([string]$item.text) }
    }
} catch {
    $critical.Add('Монитор Docker недоступен.')
}
foreach ($problem in $Problems) {
    if ($problem -match '^(research_(volume_identity|container|recovery_failed)_|postgres_volume_identity|compose_missing_or_duplicate|compose_recovery_failed|backup_last_attempt_failed)') {
        $critical.Add($problem)
    }
}

if ($containers['ats-diag42'] -eq 'running') {
    $milestones = @('stage43-models.json','e34-result.json')
    foreach ($stage in 42,43,44) {
        if ($health -and $health.research["ec$stage"].validation -eq 'DONE') {
            $milestones += "stage$stage-confirm.json"
        }
    }
    $pending = @($milestones | Where-Object { -not (Test-Path -LiteralPath (Join-Path $results $_)) })
    if ($pending.Count) {
        $reader = @'
import json, sys
from pathlib import Path
out = {}
for name in sys.argv[1:]:
    try:
        text = (Path("/data") / name).read_text(encoding="utf-8")
        result = json.loads(text)
    except (OSError, ValueError):
        continue
    if not isinstance(result, dict):
        continue
    if name == "stage43-models.json":
        valid = bool(result.get("_hash") and result.get("_frozen_ms"))
    elif name == "e34-result.json":
        valid = result.get("status") == "trained"
    else:
        valid = result.get("mode") == "confirmatory" and bool(result.get("protocol"))
    if valid:
        out[name] = text
print(json.dumps(out))
'@
        $raw = $reader | & $Docker @ctx exec -i ats-diag42 python -B - @pending 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) {
            $found = ($raw -join "`n") | ConvertFrom-Json -AsHashtable
            foreach ($name in $pending) {
                if ($found.Contains($name)) { Save-Text (Join-Path $results $name) $found[$name] }
            }
        } else {
            $Problems.Add('research_result_archive_failed')
        }
    }
    if ($local -ge [DateTimeOffset]::Parse('2026-12-16T05:30:00+04:00') -and
        -not (Test-Path -LiteralPath (Join-Path $results 'stage43-models.json'))) {
        $critical.Add('Файл замороженных моделей ec43 пока отсутствует. Проверьте состояние агента и нагрузку.')
    }
}

$stamp = $local.ToString('yyyy-MM-dd')
$dailyJson = Join-Path $daily "$stamp.json"
$readinessDir = Join-Path $root 'readiness'
$null = New-Item -ItemType Directory -Force -Path $readinessDir
$readinessJson = Join-Path $readinessDir "$stamp.json"
if ($local.Hour -ge 18 -and $health -and $containers['ats-diag42'] -eq 'running' -and -not (Test-Path -LiteralPath $readinessJson)) {
    try {
        $raw = & $Docker @ctx exec -w /src ats-diag42 python -B -m research.predictive.readiness_report 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $raw) { throw 'readiness snapshot failed' }
        $readiness = ($raw -join "`n") | ConvertFrom-Json -AsHashtable
        if (-not $readiness.registered) { throw 'research monitor status is stale' }
        Save-Text $readinessJson ($readiness | ConvertTo-Json -Depth 40)
    } catch {
        $Problems.Add('research_readiness_not_saved')
    }
}
if ($health -and $containers['ats-diag42'] -eq 'running' -and -not (Test-Path -LiteralPath $dailyJson)) {
    try {
        $report = Read-JsonInMonitor 'health45_reports.json'
        $window = $report.windows['24h']
        if (-not $window -or $window.lab.error -or $window.shadow_tracks.error -or
            $now.ToUnixTimeMilliseconds() - [long]$report.generated_ms -gt 4500000) {
            throw 'daily source is missing, stale or unreadable'
        }
        $dailyData = [ordered]@{
            saved_at = $local.ToString('o')
            report = $window
            research = $health.research
            data_quality = $health.data_quality
            backups = $health.backups
            alerts = $health.alerts
            critical = $critical.ToArray()
        }
        Save-Text $dailyJson ($dailyData | ConvertTo-Json -Depth 60)
    } catch {
        $Problems.Add('daily_report_not_saved')
    }
}
$statusPath = Join-Path $root 'status.json'
$previous = $null
if (Test-Path -LiteralPath $statusPath) {
    try { $previous = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json -AsHashtable -DateKind String }
    catch { Write-Warning 'Previous autonomous status is unreadable.' }
}
$newCritical = @($critical | Where-Object { -not $previous -or $_ -notin $previous.critical })
$latestIncident = if ($previous) { $previous.latest_critical_incident }
if ($newCritical.Count) {
    $latestIncident = [ordered]@{ at = $local.ToString('o'); alerts = $newCritical }
    $latestIncident | ConvertTo-Json -Depth 8 -Compress |
        Add-Content -LiteralPath (Join-Path $root 'critical-incidents.jsonl') -Encoding utf8
}
$status = [ordered]@{
    checked_at = $local.ToString('o')
    containers = $containers
    critical = $critical.ToArray()
    daily_report = if (Test-Path -LiteralPath $dailyJson) { "$stamp.json" }
    readiness = if (Test-Path -LiteralPath $readinessJson) { "$stamp.json" }
    milestones = @(Get-ChildItem -LiteralPath $results -Filter '*.json' -File | Select-Object -ExpandProperty Name)
    monitor_alerts = @(if ($health) { $health.alerts })
    latest_critical_incident = $latestIncident
    watchdog_problems = $Problems.ToArray()
}
Save-Text $statusPath ($status | ConvertTo-Json -Depth 20)
foreach ($alert in $critical) { Write-Warning $alert }
