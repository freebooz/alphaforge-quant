. "$PSScriptRoot\autonomous-common.ps1"
& "$PSScriptRoot\start-autonomous.ps1"
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
