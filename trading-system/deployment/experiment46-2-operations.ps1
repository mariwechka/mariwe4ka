param([string]$Docker, [string]$Root, $Problems, $Critical)

$directory = Join-Path $Root 'experiment-46.2'
$final = Join-Path $directory 'final.json'
if (Test-Path -LiteralPath $final) { return }
$doc = Join-Path $PSScriptRoot '../docs/research/stage46_2/STAGE46_2_MINIMUM_CAPITAL_REPORT.md'

function Show-Number($Value, [string]$Format = '0.0000') {
    if ($null -eq $Value) { return '—' }
    ([double]$Value).ToString($Format, [Globalization.CultureInfo]::InvariantCulture)
}

function Show-Time($Value, [DateTimeOffset]$Start) {
    if ($null -eq $Value) { return '—' }
    $at = [DateTimeOffset]::FromUnixTimeMilliseconds([long]$Value).ToOffset($Start.Offset)
    '{0:MM-dd HH:mm:ss} (+{1})' -f $at, ($at - $Start).ToString('d\.hh\:mm\:ss')
}

function Write-Snapshot($Report, [string]$Heading, [string]$Name) {
    $target = Join-Path $directory $Name
    if (-not (Test-Path -LiteralPath $target)) {
        Save-Text $target ($Report | ConvertTo-Json -Depth 30)
    }
    $current = Get-Content -LiteralPath $doc -Raw -Encoding utf8
    if ($current -match ('(?m)^' + [regex]::Escape($Heading) + '\s*$')) { return }
    $start = [DateTimeOffset]::Parse($Report.start)
    $lines = @(
        '', '', $Heading, '',
        "Отсечка $($Report.cutoff). Слоты $($Report.observed_slots) из $($Report.expected_slots). Контрактов со входом: $($Report.distinct_contracts_entered). Контрактов с подтверждённым исходом: $($Report.distinct_decisive_contracts).",
        '',
        '| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |',
        '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
    )
    foreach ($a in $Report.accounts) {
        $returnPct = if ($null -ne $a.net_return) { Show-Number ($a.net_return * 100) '0.00' } else { '—' }
        $pf = if ($a.wins -gt 0 -and $a.losses -eq 0) { '∞' } else { Show-Number $a.profit_factor }
        $lines += "| $($a.initial_azn) | $(Show-Number $a.initial_usdt) | $(Show-Number $a.balance_usdt) | $(Show-Number $a.balance_azn) | $($a.trades) | $($a.wins) / $($a.losses) | $(Show-Number $a.net_usdt) | $returnPct | $(Show-Number ($a.drawdown * 100) '0.00') | $pf | $(Show-Number $a.fees) | $(Show-Number $a.average_stake) | $($a.open_positions) / $($a.void) |"
    }
    $lines += '', '| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |',
        '|---:|---|---|---|---|---|---|---|'
    foreach ($a in $Report.accounts) {
        $holdReasons = ($a.holds.GetEnumerator() | ForEach-Object { "$($_.Key) ($($_.Value))" }) -join ', '
        $times = foreach ($pct in '10', '25', '50', '100') { Show-Time $a.growth[$pct] $start }
        $lines += "| $($a.initial_azn) | $(Show-Time $a.first_entry $start) | $(Show-Time $a.first_profit $start) | $($times -join ' | ') | $holdReasons |"
    }
    $m = $Report.minimum_capital
    $lines += '', "Минимумы, USDT. R1 — $(Show-Number $m.R1); Dynamic Stake у лучшей котировки — $(Show-Number $m.dynamic_at_best_quote); с неопределённостью — $(Show-Number $m.with_model_uncertainty); с комиссиями и глубиной — $(Show-Number $m.with_fees_and_book); фактический баланс при входе — $(Show-Number $m.observed_entry)."
    $eligible = @($Report.accounts | Where-Object trades -gt 0 | ForEach-Object initial_azn)
    if ($eligible.Count) { $lines += "Входы разрешены в сценариях с начальным капиталом $($eligible -join ', ') AZN." }
    else { $lines += 'Входов нет. Практический минимум за этот период не установлен.' }
    $lines += 'Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.', ''
    Save-Text $doc ($current + ($lines -join [char]10))
}

try {
    $raw = & $Docker --context desktop-linux exec -w /src ats-diag42 python -B -m research.predictive.experiment46_2
    if ($LASTEXITCODE -ne 0) { throw 'virtual capital observer failed' }
    if (-not $raw) { return }
    $snapshot = ($raw -join [char]10) | ConvertFrom-Json -AsHashtable -DateKind String
    $null = New-Item -ItemType Directory -Force -Path $directory
    Save-Text (Join-Path $directory 'status.json') ($snapshot | ConvertTo-Json -Depth 30)
    $gap = $snapshot.latest_gap
    if ($gap) {
        $alert = Join-Path $directory 'latest-gap.json'
        $previous = if (Test-Path -LiteralPath $alert) {
            Get-Content -LiteralPath $alert -Raw | ConvertFrom-Json -AsHashtable -DateKind String
        }
        if (-not $previous -or $previous.first_slot -ne $gap.first_slot) {
            $gap | ConvertTo-Json -Compress |
                Add-Content -LiteralPath (Join-Path $directory 'gaps.jsonl') -Encoding utf8
            $Critical.Add("Этап 46.2: пропущено $($gap.missed_slots) слотов подряд с $($gap.first_slot + 1)-го.")
        }
        if (-not $previous -or $previous.first_slot -ne $gap.first_slot -or $previous.missed_slots -lt $gap.missed_slots) {
            Save-Text $alert ($gap | ConvertTo-Json -Compress)
        }
    }
    foreach ($checkpoint in $snapshot.checkpoints) {
        Write-Snapshot $checkpoint "## Замер $($checkpoint.hour) ч" ('{0:00}h.json' -f [int]$checkpoint.hour)
    }
    if (-not $snapshot.active) {
        Write-Snapshot $snapshot '## Итог после расчёта открытых позиций' 'settled.json'
        Save-Text $final ($snapshot | ConvertTo-Json -Depth 30)
    }
} catch {
    $Problems.Add('experiment46_2_observer_or_archive_failed')
    $Critical.Add("Этап 46.2: сбой записи наблюдений или отчёта. $($_.Exception.GetType().Name)")
    Write-Warning $_.Exception.Message
}
