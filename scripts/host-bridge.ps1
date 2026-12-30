# Manual fallback for installations without a logon task. The executor owns the lock.
. "$PSScriptRootutonomous-common.ps1"
if ((Test-Path -LiteralPath (Join-Path $AfqAgentRoot 'stop')) -or !(Test-Path -LiteralPath (Join-Path $AfqAgentRoot 'enabled'))) {return}
Start-Process -FilePath (Get-AfqPythonWindowless) -WindowStyle Hidden -ArgumentList @('-m','automation.executor') -WorkingDirectory $AfqRoot
