[CmdletBinding()]
param([switch]$DefinitionOnly, [switch]$Run)
. "$PSScriptRoot\autonomous-common.ps1"
if ($Run) {
    $log = Join-Path $AfqRoot '.dev\paper-backup.log'
    $guard = [IO.File]::Open((Join-Path $AfqRoot '.dev\release.lock'),'OpenOrCreate','ReadWrite','None')
    try {
        & $AfqPython -X utf8 "$PSScriptRoot\paper-backup.py" --scheduled *> $log
        if ($LASTEXITCODE -ne 0) { throw 'Paper backup failed. See .dev/paper-backup.log' }
    } finally { $guard.Dispose() }
    return
}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -Daily -At '11:10'
$arguments = '-WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" -Run'
$action = New-ScheduledTaskAction -WorkingDirectory $AfqRoot -Execute 'powershell.exe' -Argument $arguments
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 55) -RestartInterval (New-TimeSpan -Minutes 30) -RestartCount 3
$definition = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings
if ($DefinitionOnly) {return $definition}
Register-ScheduledTask -TaskName 'AlphaForge-Quant-PaperBackup-v6' -InputObject $definition -Force | Select-Object TaskName, State
