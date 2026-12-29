. "$PSScriptRoot\autonomous-common.ps1"
if (!(Select-String -LiteralPath '.env' -Pattern '^AFQ_SCHEDULER_PASSWORD=.{32,}' -Quiet)) {throw 'Run configure-agent.ps1 first'}
$env:AFQ_REVISION=(git rev-parse HEAD)
$active=Invoke-AfqCompose ps --status running -q db
if ($active) {
    $busy=Invoke-AfqCompose exec -T db psql -U afq -d afq -Atc "SELECT count(*) FROM jobs WHERE state IN ('running','queued')"
    if ($busy -ne '0') {throw 'Deployment deferred during training'}
}
Invoke-AfqCompose up -d --no-build --pull never --wait --wait-timeout 240
[void][IO.Directory]::CreateDirectory($AfqAgentRoot)
[IO.File]::WriteAllText((Join-Path $AfqAgentRoot 'enabled'),'autonomous')
$signal = Join-Path $AfqAgentRoot 'stop'
if (Test-Path -LiteralPath $signal) {Remove-Item -LiteralPath $signal}
$state=Invoke-AfqOperation
if ($state.scheduler.state -eq 'PAUSED') {Invoke-AfqOperation 'resume'}
$task = Get-ScheduledTask -TaskName $AfqTask -ErrorAction SilentlyContinue
if ($task) {
    if ($task.State -ne 'Running') {Start-ScheduledTask -TaskName $AfqTask}
} else {
    Start-Process -FilePath powershell.exe -WindowStyle Hidden -ArgumentList @('-NoProfile','-File',('"' + $PSScriptRoot+'\host-bridge.ps1"')) -WorkingDirectory $AfqRoot
}
$state.scheduler
