# Register Windows Scheduled Tasks for the NIFTY bot (Mon-Fri, IST).
# Run from an elevated PowerShell in the project folder:
#   powershell -ExecutionPolicy Bypass -File scripts\install_scheduler.ps1
# Tasks created:
#   NiftyBotPreopen   09:00  pre-open token check / auto-renew
#   NiftyBotUI        09:00  dashboard on http://127.0.0.1:8000
#   NiftyBotWatchdog  09:10  starts bot.main and restarts it after a crash
# Remove them with scripts\uninstall_scheduler.ps1.

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..").Path
$Python = (Get-Command python).Source

function Register-BotTask {
    param([string]$Name, [string]$Script, [string]$At, [string]$Description)
    $action = New-ScheduledTaskAction -Execute $Python -Argument $Script -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -Description $Description -Force | Out-Null
    Write-Host "Registered $Name at $At"
}

Register-BotTask -Name "NiftyBotPreopen"  -Script "scripts\preopen_check.py"    -At "09:00" -Description "NIFTY bot pre-open Dhan token check and auto-renew"
Register-BotTask -Name "NiftyBotUI"       -Script "-m bot.ui"                  -At "09:00" -Description "NIFTY bot dashboard (http://127.0.0.1:8000)"
Register-BotTask -Name "NiftyBotWatchdog" -Script "scripts\run_bot_watchdog.py" -At "09:10" -Description "NIFTY bot watchdog (paper/live per .env, restart on crash)"
Write-Host "Done. Check with: Get-ScheduledTask -TaskName 'NiftyBot*'"
