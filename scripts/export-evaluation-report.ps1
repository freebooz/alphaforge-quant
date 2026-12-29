param([string]$OutputPath)
. "$PSScriptRoot\autonomous-common.ps1"
$report=(Invoke-AfqOperation).evaluation
if (!$report) {throw 'No verified evaluation yet'}
$json=$report | ConvertTo-Json -Depth 25
if ($OutputPath) {Set-Content -LiteralPath $OutputPath -Encoding UTF8 -Value $json} else {Write-Output $json}
