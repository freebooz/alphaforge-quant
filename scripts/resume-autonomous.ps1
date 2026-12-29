. "$PSScriptRoot\autonomous-common.ps1"
Invoke-AfqOperation 'resume'
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
