. "$PSScriptRoot\autonomous-common.ps1"
Invoke-AfqOperation 'pause'
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
