$ErrorActionPreference = 'Stop'
$register = Join-Path $PSScriptRoot 'register-agent-bridge.ps1'
if (!(Test-Path -LiteralPath $register)) {throw 'No repeated recovery trigger registered'}
$definition = & $register -DefinitionOnly
if ((Split-Path -Leaf $definition.Actions[0].Execute) -ne 'pythonw.exe' -or $definition.Actions[0].Arguments -ne '-m automation.executor') {throw 'Expected a windowless executor'}
$triggers = @($definition.Triggers)
if (!($triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' })) {throw 'Missing user logon trigger'}
$periodic = @($triggers | Where-Object { $_.Repetition.Interval -and !$_.Repetition.Duration })
if ($periodic.Count -ne 1) {throw 'Missing periodic watchdog'}
$policy = Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\automation\config\policy.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$interval = [Xml.XmlConvert]::ToTimeSpan($periodic[0].Repetition.Interval).TotalSeconds
if ($interval + $policy.poll_seconds -ge $policy.lease_seconds) {throw 'Recovery interval must leave at least one poll before lease expiry'}
if ($definition.Settings.MultipleInstances -ne 'IgnoreNew') {throw 'Multiple schedulers allowed'}
if ($definition.Principal.RunLevel -ne 'Limited') {throw 'Unexpected privilege change'}
Write-Output 'PASS: logon, recovery interval, single instance and limited principal'
