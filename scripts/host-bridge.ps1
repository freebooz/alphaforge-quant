. "$PSScriptRoot\autonomous-common.ps1"
[void][IO.Directory]::CreateDirectory($AfqAgentRoot)
$signal = Join-Path $AfqAgentRoot 'stop'
if ((Test-Path -LiteralPath $signal) -or !(Test-Path -LiteralPath (Join-Path $AfqAgentRoot 'enabled'))) {return}
try { $handle=[IO.File]::Open((Join-Path $AfqAgentRoot 'daemon.lock'),'OpenOrCreate','ReadWrite','None') }
catch [IO.IOException] {return}
try {
    [IO.File]::WriteAllText((Join-Path $AfqAgentRoot 'daemon.pid'),[string]$PID)
    $ErrorActionPreference = 'Continue'
    while (!(Test-Path -LiteralPath $signal) -and (Test-Path -LiteralPath (Join-Path $AfqAgentRoot 'enabled'))) {
        & $AfqPython -m automation.executor --check | Set-Content -LiteralPath (Join-Path $AfqAgentRoot 'preflight.json') -Encoding UTF8
        & $AfqPython -u -m automation.executor
        if (!(Test-Path -LiteralPath $signal)) {Start-Sleep -Seconds 30}
    }
} finally { $handle.Dispose() }
