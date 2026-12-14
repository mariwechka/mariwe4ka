[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[a-z0-9][a-z0-9_-]+$')][string]$Project,
    [Parameter(Mandatory)][string]$EnvFile,
    [string]$Overrides = '',
    [switch]$FixedTime,
    [ValidateRange(1, 65535)][int]$HttpsPort = 443
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$logDir = Join-Path $root 'deployment/backups/watchdog'
New-Item -Type Directory -Force -Path $logDir | Out-Null
$lockPath = Join-Path $logDir "$Project.lock"
try {
    $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
} catch [IO.IOException] {
    return
}

$services = @('postgres', 'redis', 'api', 'worker', 'research', 'experimental', 'web', 'backup', 'autoheal')
$docker = (Get-Command docker.exe).Source
$compose = @('--context', 'desktop-linux', 'compose', '-p', $Project, '-f', 'deployment/docker-compose.yml')
foreach ($file in ($Overrides -split ',')) {
    if ($file) { $compose += @('-f', $file) }
}
$compose += @('--env-file', $EnvFile)
if ($FixedTime) {
    $services += @('fixed-time', 'predictive', 'microstructure')
    $compose += @('--profile', 'fixed-time')
}
$problems = [Collections.Generic.List[string]]::new()
$reportDay = $null

try {
    if ((Get-Item -LiteralPath $root).PSDrive.Free -lt 2GB) { $problems.Add('windows_disk_low') }
    $clockStatus = (& w32tm.exe /query /status 2>$null | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $clockStatus -match 'Local CMOS Clock|Free-running System Clock') {
        $problems.Add('windows_time_source')
    } elseif (($clockStatus -split '\r?\n', 2)[0] -match ':\s*3\s*\(') {
        $problems.Add('windows_time_unsynchronized')
    }
    try {
        $before = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        $server = [long](Invoke-RestMethod 'https://www.okx.com/api/v5/public/time' -TimeoutSec 5).data[0].ts
        $after = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        if ($server -le 0 -or $after -lt $before -or $after - $before -gt 1500) {
            $problems.Add('windows_okx_time_unverified')
        } elseif (($server - $after) -gt 1000 -or ($server - $before) -lt -1000) {
            $problems.Add('windows_okx_time_offset')
        }
    } catch {
        $problems.Add('windows_okx_public_network')
    }

    $null = & $docker --context desktop-linux info --format '{{.ServerVersion}}' 2>$null
    if ($LASTEXITCODE -ne 0) {
        $null = & $docker desktop start --detach 2>$null
        $problems.Add('docker_engine_start_requested')
    } else {
        # Only start an already provisioned cluster, with its original named PostgreSQL volume.
        $volumeProject = & $docker --context desktop-linux volume inspect "${Project}_pg_data" --format '{{index .Labels "com.docker.compose.project"}}' 2>$null
        if ($LASTEXITCODE -ne 0 -or $volumeProject -ne $Project) {
            $problems.Add('postgres_volume_identity')
        } else {
            $rows = @(& $docker @compose ps -a --format json 2>$null | ForEach-Object { $_ | ConvertFrom-Json })
            if ($LASTEXITCODE -ne 0) {
                $problems.Add('compose_status_error')
            } else {
                $missing = @($services | Where-Object { $_ -notin @($rows.Service) })
                $duplicate = @($rows | Group-Object Service | Where-Object { $_.Name -in $services -and $_.Count -gt 1 })
                if ($missing.Count -or $duplicate.Count) {
                    $problems.Add('compose_missing_or_duplicate')
                } else {
                    $stopped = @($rows | Where-Object { $_.Service -in $services -and $_.State -in @('created', 'exited') })
                    if ($stopped.Count) {
                        $null = & $docker @compose start @($stopped.Service) 2>$null
                        $problems.Add('compose_recovery_requested')
                        if ($LASTEXITCODE -ne 0) { $problems.Add('compose_recovery_failed') }
                    }
                    foreach ($row in $rows) {
                        if ($row.Service -in $services -and ($row.Health -eq 'unhealthy' -or $row.State -ne 'running')) {
                            $problems.Add("container_$($row.Service)_$($row.State)_$($row.Health)")
                        }
                    }
                    $backupResult = & $docker @compose logs --since 30h --tail 20 backup 2>$null |
                        Select-String 'backup (ok:|FAILED)' | Select-Object -Last 1
                    if ($backupResult -and $backupResult.Line -match 'backup FAILED') {
                        $problems.Add('backup_last_attempt_failed')
                    }
                }
            }
        }
        $health = & curl.exe --silent --show-error --insecure --proto '=https' --max-time 8 "https://localhost:$HttpsPort/api/health" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $health) {
            $problems.Add('local_health_unavailable')
        } else {
            $status = $health | ConvertFrom-Json
            foreach ($key in @('database', 'redis', 'worker', 'experimental')) {
                if ($status.$key -ne 'ok') { $problems.Add("health_$key") }
            }
            if ($status.paper_protection -eq 'degraded') { $problems.Add('health_paper_protection') }
            if ($status.research_review -and $status.research_review -ne 'ok') { $problems.Add('research_review_stale') }
            if ($status.experimental_watch) {
                $reportDay = $status.experimental_watch.report_day
                foreach ($key in @('feed', 'protection', 'daily_reports')) {
                    if ($status.experimental_watch.$key -ne 'ok') { $problems.Add("experimental_$key") }
                }
                if ($status.experimental_watch.clock -ne 'synchronized') { $problems.Add('experimental_clock') }
            }
        }
    }
} catch {
    $problems.Add("watchdog_$($_.Exception.GetType().Name)")
} finally {
    try {
        $statusPath = Join-Path $logDir "$Project.json"
        $history = Join-Path $logDir "$Project.log"
        $statusText = (@($problems | Sort-Object -Unique) -join ',')
        $old = if (Test-Path -LiteralPath $statusPath) { Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json }
        $row = [ordered]@{ utc = [DateTimeOffset]::UtcNow.ToString('o'); problems = $statusText; report_day = $reportDay }
        if (-not $old -or $old.problems -ne $statusText -or $old.report_day -ne $reportDay) {
            if ((Test-Path -LiteralPath $history) -and (Get-Item -LiteralPath $history).Length -ge 1MB) {
                Move-Item -LiteralPath $history -Destination (Join-Path $logDir "$Project.previous.log") -Force
            }
            $row | ConvertTo-Json -Compress | Add-Content -LiteralPath $history -Encoding UTF8
            if ($statusText) { Write-Warning $statusText }
        }
        $row | ConvertTo-Json -Compress | Set-Content -LiteralPath $statusPath -Encoding UTF8
        try {
            # Stage 45: Windows-side disk and memory figures for diag42/health45 and the panel; never affects the watchdog.
            $raw0 = @(Get-CimInstance Win32_PerfRawData_PerfDisk_PhysicalDisk | Where-Object Name -ne '_Total')
            Start-Sleep -Seconds 3
            $raw1 = @(Get-CimInstance Win32_PerfRawData_PerfDisk_PhysicalDisk | Where-Object Name -ne '_Total')
            $disks = foreach ($b in $raw1) {
                $a = $raw0 | Where-Object Name -eq $b.Name
                $dt = [double]($b.Timestamp_PerfTime - $a.Timestamp_PerfTime) / $b.Frequency_PerfTime
                $ms = { param($n, $d) if ($d -gt 0) { [math]::Round(1000.0 * $n / $b.Frequency_PerfTime / $d, 1) } }
                [ordered]@{
                    name = $b.Name
                    busy_pct = [math]::Round([math]::Min(100, 100 - 100.0 * ($b.PercentIdleTime - $a.PercentIdleTime) / ($b.Timestamp_Sys100NS - $a.Timestamp_Sys100NS)), 1)
                    queue = [int]$b.CurrentDiskQueueLength
                    read_ms = & $ms ($b.AvgDiskSecPerRead - $a.AvgDiskSecPerRead) ($b.AvgDiskSecPerRead_Base - $a.AvgDiskSecPerRead_Base)
                    write_ms = & $ms ($b.AvgDiskSecPerWrite - $a.AvgDiskSecPerWrite) ($b.AvgDiskSecPerWrite_Base - $a.AvgDiskSecPerWrite_Base)
                    read_iops = [math]::Round(($b.DiskReadsPersec - $a.DiskReadsPersec) / $dt, 1)
                    write_iops = [math]::Round(($b.DiskWritesPersec - $a.DiskWritesPersec) / $dt, 1)
                    read_kbs = [math]::Round(($b.DiskReadBytesPersec - $a.DiskReadBytesPersec) / 1KB / $dt)
                    write_kbs = [math]::Round(($b.DiskWriteBytesPersec - $a.DiskWriteBytesPersec) / 1KB / $dt)
                }
            }
            $os = Get-CimInstance Win32_OperatingSystem
            [ordered]@{
                utc = [DateTimeOffset]::UtcNow.ToString('o')
                boot_utc = $os.LastBootUpTime.ToUniversalTime().ToString('o')
                ram_total_gb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 2)
                ram_free_gb = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
                disks = @($disks)
                volumes = @(Get-Volume -DriveLetter C, D | ForEach-Object {
                    [ordered]@{ drive = "$($_.DriveLetter)"; size_gb = [math]::Round($_.Size / 1GB, 1); free_gb = [math]::Round($_.SizeRemaining / 1GB, 1); health = "$($_.HealthStatus)" } })
            } | ConvertTo-Json -Depth 4 -Compress | Set-Content -LiteralPath (Join-Path $logDir 'host-metrics.json') -Encoding UTF8
        } catch { }
        try {
            & (Join-Path $PSScriptRoot 'windows-diagnostics.ps1') -Destination $logDir
        } catch {
            Write-Warning "Windows diagnostics: $($_.Exception.GetType().Name)"
        }
        if ($Project -eq 'ats-stage20' -and $FixedTime) {
            try {
                & (Join-Path $PSScriptRoot 'autonomous-operations.ps1') -Docker $docker -Destination $logDir -Problems $problems
            } catch {
                Write-Warning "Autonomous operations: $($_.Exception.GetType().Name)"
            }
        }
    } finally {
        $lock.Dispose()
    }
}
