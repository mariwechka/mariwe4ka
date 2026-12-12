<#
Stage 40: Windows Time polls time.windows.com only every SpecialPollInterval = 32768 s (9.1 h) while this PC's clock
drifts about 0.16 s per hour, so it was 0.88 s behind OKX on 12.12.2026. This sets the poll to 15 minutes and resyncs.
Run once in an elevated PowerShell (Windows asks for administrator confirmation). Changes only the W32Time poll interval.
#>
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Start-Process pwsh -Verb RunAs -ArgumentList "-NoProfile", "-File", "`"$PSCommandPath`""
  return
}
$key = "HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient"
"before: SpecialPollInterval = $((Get-ItemProperty $key).SpecialPollInterval) s"
Set-ItemProperty $key -Name SpecialPollInterval -Value 900 -Type DWord
w32tm /config /update
w32tm /resync /rediscover
"after: SpecialPollInterval = $((Get-ItemProperty $key).SpecialPollInterval) s"
w32tm /query /status
Read-Host "Done. Press Enter to close"
