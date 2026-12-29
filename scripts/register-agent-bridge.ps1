[CmdletBinding()]
param([switch]$DefinitionOnly)
. "$PSScriptRoot\autonomous-common.ps1"
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
# RestartOnFailure alone does not rearm a task that exited before the bridge ran.
$retry = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$launch = New-ScheduledTaskAction -WorkingDirectory $AfqRoot -Execute 'powershell.exe' -Argument ('-WindowStyle Hidden -NoProfile -File "'+$PSScriptRoot+'\host-bridge.ps1"')
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartInterval (New-TimeSpan -Minutes 2) -RestartCount 20 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$definition = New-ScheduledTask -Action $launch -Trigger @($logon,$retry) -Principal $principal -Settings $settings
if ($DefinitionOnly) {return $definition}
Register-ScheduledTask -TaskName $AfqTask -InputObject $definition -Force | Select-Object TaskName,State
