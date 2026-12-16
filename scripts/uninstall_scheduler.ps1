# Remove the NIFTY bot scheduled tasks created by install_scheduler.ps1.
$ErrorActionPreference = "Continue"
foreach ($name in @("NiftyBotPreopen", "NiftyBotUI", "NiftyBotWatchdog")) {
    try {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Removed $name"
    } catch {
        Write-Host "Not found: $name"
    }
}
