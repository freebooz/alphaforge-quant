. "$PSScriptRoot\autonomous-common.ps1"
[void][IO.Directory]::CreateDirectory($AfqAgentRoot)
[IO.File]::WriteAllText((Join-Path $AfqAgentRoot 'stop'),'stop')
Invoke-AfqOperation 'pause'
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler
Invoke-AfqCompose stop scheduler
