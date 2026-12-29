[CmdletBinding()]
param([switch]$Offline,[switch]$NoLogonTask)
. "$PSScriptRoot\autonomous-common.ps1"
& "$PSScriptRoot\configure-agent.ps1"
if (!$Offline) {
    $proxy = [Net.WebRequest]::GetSystemWebProxy().GetProxy([uri]'https://auth.docker.io/')
    if (!$env:HTTPS_PROXY -and $proxy.IsLoopback -and $proxy.Scheme -eq 'http') { $env:HTTPS_PROXY=$proxy.GetLeftPart([UriPartial]::Authority) }
    Invoke-AfqCompose build api
}
if (!$NoLogonTask) {
    & "$PSScriptRoot\register-agent-bridge.ps1"
}
& "$PSScriptRoot\start-autonomous.ps1"
