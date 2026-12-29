. "$PSScriptRoot\autonomous-common.ps1"
$pending=(Invoke-AfqOperation).tasks | Where-Object { $_.owner -eq 'AGENT_A' -and $_.status -in 'READY','PENDING' }
if (!$pending) { Write-Output 'No independently confirmed development task'; return }
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
& $AfqPython -m automation.executor --once
if ($LASTEXITCODE -ne 0) {throw 'Executor failed'}
