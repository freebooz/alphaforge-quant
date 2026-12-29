. "$PSScriptRoot\autonomous-common.ps1"
Invoke-AfqOperation 'evaluate'
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
