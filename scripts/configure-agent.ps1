. "$PSScriptRoot\autonomous-common.ps1"
if (!(Test-Path -LiteralPath '.env')) { & "$PSScriptRoot\start.ps1" -ConfigOnly }
$settings = Join-Path $AfqRoot '.env'
if (!(Select-String -LiteralPath $settings -Pattern '^\s*AFQ_SCHEDULER_PASSWORD=' -Quiet)) {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $secret = [BitConverter]::ToString($bytes).Replace('-', '')
    [IO.File]::AppendAllText($settings,([Environment]::NewLine + 'AFQ_SCHEDULER_PASSWORD=' + $secret + [Environment]::NewLine),[Text.UTF8Encoding]::new($false))
}
[void][IO.Directory]::CreateDirectory($AfqAgentRoot)
& $AfqPython -m automation.executor --check
if ($LASTEXITCODE -ne 0) { throw 'Executor preflight failed' }
Invoke-AfqCompose config --quiet
