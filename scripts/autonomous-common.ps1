$ErrorActionPreference = 'Stop'
$AfqRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $AfqRoot
$AfqPython = Join-Path $AfqRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $AfqPython)) { $AfqPython = (Get-Command python.exe).Source }
function Get-AfqPythonWindowless {
    $exe = Join-Path (Split-Path -Parent $AfqPython) 'pythonw.exe'
    if (!(Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Missing windowless Python: $exe" }
    return $exe
}
$AfqEndpoint = 'http://127.0.0.1:8888/api/v1/autonomous'
$AfqTask = 'AlphaForge-Quant-AgentBridge-v3'
$AfqAgentRoot = Join-Path $AfqRoot '.dev\agent-service'
function Invoke-AfqCompose {
    & docker.exe compose --profile autonomous @args
    if ($LASTEXITCODE -ne 0) { throw "Compose failed ($LASTEXITCODE)" }
}
function Invoke-AfqOperation([string]$Action) {
    $headers = @{}
    if ($env:AFQ_TOKEN) { $headers.Authorization = 'Bearer ' + $env:AFQ_TOKEN }
    if ($Action) {
        return Invoke-RestMethod -Uri "$AfqEndpoint/control" -Method Post -Headers $headers -ContentType 'application/json' -Body (@{action=$Action} | ConvertTo-Json) -TimeoutSec 20
    }
    return Invoke-RestMethod -Uri $AfqEndpoint -Headers $headers -TimeoutSec 20
}
function Invoke-AfqIsolationTests([string]$Expression) {
    $dir = '.dev/agent-tests-' + [guid]::NewGuid().ToString('N')
    & $AfqPython -m pytest -q -p no:cacheprovider tests/test_autonomous.py tests/test_autonomous_evaluation.py tests/test_autonomous_continuity.py tests/test_autonomous_shadow.py -k $Expression "--basetemp=$dir"
    if ($LASTEXITCODE -ne 0) { throw 'Autonomous checks failed' }
}
