. "$PSScriptRoot\autonomous-common.ps1"
Invoke-AfqOperation 'rollback'
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
