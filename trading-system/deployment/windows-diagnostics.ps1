param([Parameter(Mandatory)][string]$Destination)

$ErrorActionPreference = 'Stop'
$now = [DateTimeOffset]::UtcNow
$from = $now.AddDays(-7).LocalDateTime
$groups = [ordered]@{
    power = @{ LogName='System'; ProviderName='Microsoft-Windows-Kernel-Power'; Id=41,109 }
    shutdown = @{ LogName='System'; ProviderName='EventLog'; Id=6008 }
    requested_restart = @{ LogName='System'; ProviderName='User32'; Id=1074 }
    whea = @{ LogName='System'; ProviderName='Microsoft-Windows-WHEA-Logger' }
    bugcheck = @{ LogName='System'; ProviderName='Microsoft-Windows-WER-SystemErrorReporting'; Id=1001 }
    update = @{ LogName='System'; ProviderName='Microsoft-Windows-WindowsUpdateClient' }
    storage = @{ LogName='System'; ProviderName='disk','Ntfs','storahci','stornvme','iaStorAC','Microsoft-Windows-StorPort'; Level=1,2,3 }
    drivers = @{ LogName='System'; ProviderName='Display','Microsoft-Windows-DriverFrameworks-UserMode','Microsoft-Windows-Kernel-PnP'; Level=1,2,3 }
}
$events = [ordered]@{}
$unavailable = [Collections.Generic.List[string]]::new()
foreach ($key in $groups.Keys) {
    try {
        $filter = $groups[$key].Clone()
        $providers = @($filter.ProviderName)
        $filter.Remove("ProviderName")
        $filter.StartTime = $from
        $matches = foreach ($provider in $providers) {
            try {
                Get-WinEvent -FilterHashtable ($filter + @{ProviderName=$provider}) -MaxEvents 12
            } catch {
                if ($_.FullyQualifiedErrorId -notmatch 'NoMatchingEventsFound|NoMatchingProvidersFound') {
                    $unavailable.Add("$key/$provider")
                }
            }
        }
        $events[$key] = @($matches | Sort-Object TimeCreated -Descending | Select-Object -First 12 |
            ForEach-Object {
                $event = [ordered]@{ utc=$_.TimeCreated.ToUniversalTime().ToString('o'); provider=$_.ProviderName
                                    id=$_.Id; level=$_.Level; record=$_.RecordId }
                if ($_.Id -eq 41 -and $key -eq 'power') {
                    foreach ($node in ([xml]$_.ToXml()).Event.EventData.Data) {
                        if ($node.Name -in @('BugcheckCode','PowerButtonTimestamp','SleepInProgress')) {
                            $event[[string]$node.Name] = [string]$node.'#text'
                        }
                    }
                }
                $event
            })
    } catch {
        $events[$key] = @()
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { $unavailable.Add($key) }
    }
}
$temps = @()
try {
    $temps = @(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -OperationTimeoutSec 4 |
        Where-Object { $_.CurrentTemperature -gt 0 } |
        ForEach-Object { [math]::Round($_.CurrentTemperature / 10 - 273.15, 1) })
} catch { $unavailable.Add('acpi_temperatures') }
$cpu = $null
$ram = $null
try {
    $cpu = (Get-CimInstance Win32_Processor -OperationTimeoutSec 4 | Measure-Object LoadPercentage -Average).Average
    $os = Get-CimInstance Win32_OperatingSystem -OperationTimeoutSec 4
    $ram = [math]::Round(100 - 100.0 * $os.FreePhysicalMemory / $os.TotalVisibleMemorySize, 1)
} catch { $unavailable.Add('cpu_ram') }
$docker = @(docker --context desktop-linux ps --filter 'name=ats-' --format '{{.Names}}|{{.Status}}' 2>$null)
if ($LASTEXITCODE -ne 0) { $unavailable.Add('docker'); $docker = @() }
$sample = [ordered]@{ utc=$now.ToString('o'); cpu_pct=$cpu; ram_used_pct=$ram; acpi_c=$temps
                       docker=$docker; unavailable=@($unavailable) }
$row = $sample + @{events=$events}
$final = Join-Path $Destination 'windows-diagnostics.json'
$temp = "$final.tmp"
[IO.File]::WriteAllText($temp, ($row | ConvertTo-Json -Depth 7 -Compress))
[IO.File]::Move($temp, $final, $true)
$samples = Join-Path $Destination ('windows-samples-' + $now.ToString('yyyy-MM-dd') + '.jsonl')
$sample | ConvertTo-Json -Depth 4 -Compress | Add-Content -LiteralPath $samples -Encoding utf8
