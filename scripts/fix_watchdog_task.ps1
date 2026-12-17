$ErrorActionPreference = 'Stop'
$taskName = 'NiftyBotWatchdog'
$root = 'C:\Users\DELL\Downloads\nifty_daily_bot'
$python = 'C:\Users\DELL\AppData\Local\Programs\Python\Python312\python.exe'
$action = New-ScheduledTaskAction -Execute $python -Argument 'scripts\run_bot_watchdog.py' -WorkingDirectory $root
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At '09:10'
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Trigger $trigger -Force | Out-Null
Write-Host "Task $taskName updated. WorkingDirectory=$root"
"