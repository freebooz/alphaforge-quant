[CmdletBinding()]
param([int]$Port=0)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $PWD '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath 'web\dist\index.html')) {
    throw 'Build first with .\scripts\verify-local.ps1 -TestOnly'
}
if (!(Test-Path -LiteralPath '.env')) {
    $values = @()
    foreach($label in 'POSTGRES_PASSWORD','AFQ_TOKEN'){
        $bytes=New-Object byte[] 32
        $rng=[Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        $values += "$label=$([BitConverter]::ToString($bytes).Replace('-','').ToLowerInvariant())"
    }
    $values+='AFQ_PORT=8888'
    $values+='AFQ_DEV_MODE=1'
    New-Item -Path '.env' -ItemType File -Value (($values -join [Environment]::NewLine)+[Environment]::NewLine) | Out-Null
}
$lines=[IO.File]::ReadAllLines("$pwd\.env")
$key=($lines | Where-Object {$_ -match '^AFQ_TOKEN='}) -replace '^AFQ_TOKEN=',''
$env:AFQ_DEV_MODE=if ($lines -contains 'AFQ_DEV_MODE=0') {'0'} else {'1'}
if ($lines -contains 'AFQ_ARCHIVE_POLL=0') { $env:AFQ_ARCHIVE_POLL='0' }
if ($env:AFQ_DEV_MODE -ne '1' -and $key.Length -lt 24) {throw 'AFQ_TOKEN missing or too short'}
if (!$Port){$Port=[int](($lines | Where-Object {$_ -match '^AFQ_PORT='}) -replace '^AFQ_PORT=','')}
if (!$Port){$Port=8888}
if ($Port -lt 1 -or $Port -gt 65535) { throw 'Invalid port' }
$base="http://127.0.0.1:$Port"
$env:AFQ_MODE='paper'
$env:AFQ_DATA_DIR="$pwd\afq-data"
$env:AFQ_REQUIRE_RUST='1'
$env:PYTHONUTF8='1'
$env:OMP_NUM_THREADS='2'
$env:OPENBLAS_NUM_THREADS='1'
$env:POLARS_MAX_THREADS='2'
$env:TMP="$pwd\.dev\tmp"
$env:TEMP=$env:TMP
$env:TMPDIR=$env:TMP
[IO.Directory]::CreateDirectory($env:TMP) | Out-Null
if ($env:AFQ_DB_HOST){throw 'Local launch uses SQLite. Unset AFQ_DB_HOST for this mode.'}
function Test-AfqLocal {
    try {
        $check=Invoke-RestMethod -Uri "$base/health/ready" -TimeoutSec 2
        return ($check.ready -eq $true -and $check.login_required -eq ($env:AFQ_DEV_MODE -ne '1') -and $check.live_trading -eq $false -and $check.environment -eq 'paper')
    } catch {return $false}
}
function Start-AfqComponent {
    param([string]$Name, [string[]]$Options)
    $process=Start-Process -FilePath $python -WorkingDirectory $PWD -WindowStyle Hidden -ArgumentList $Options -PassThru -RedirectStandardOutput "$pwd\.dev\$Name.out.log" -RedirectStandardError "$pwd\.dev\$Name.err.log"
    [IO.File]::WriteAllText("$pwd\.dev\$Name.pid",[string]$process.Id)
    Write-Output "$Name PID $($process.Id)"
}
& $python -m afq migrate
if ($LASTEXITCODE -ne 0){throw 'Migration failed'}
if (!(Test-AfqLocal)) {
    $test=[Net.Sockets.TcpListener]::new([ipaddress]::Loopback,$Port)
    try { $test.Start() } finally { $test.Stop() }
    if ($env:AFQ_DEV_MODE -ne '1') {
        $env:AFQ_TOKEN=$key
        foreach ($label in 'AFQ_VIEWER_TOKEN','AFQ_VALIDATOR_TOKEN','AFQ_RISK_TOKEN') {
            $value=($lines | Where-Object {$_ -match "^$label="}) -replace "^$label=",''
            if ($value) {[Environment]::SetEnvironmentVariable($label,$value,'Process')}
        }
    }
    Start-AfqComponent -Name 'afq-api' -Options @('-m','uvicorn','afq.api:app','--no-proxy-headers','--host','127.0.0.1','--port',"$Port")
    $env:AFQ_TOKEN=$null
    $env:AFQ_VIEWER_TOKEN=$null
    $env:AFQ_VALIDATOR_TOKEN=$null
    $env:AFQ_RISK_TOKEN=$null
}
$worker=$null
if (Test-Path -LiteralPath '.dev\afq-worker.pid') {
    $worker=Get-Process -Id ([int][IO.File]::ReadAllText("$pwd\.dev\afq-worker.pid")) -ErrorAction SilentlyContinue
}
if (!$worker -or $worker.Path -ne $python) {
    Start-AfqComponent -Name 'afq-worker' -Options @('-m','afq','worker')
}
for($attempt=0;$attempt -lt 30;$attempt++) {
    Start-Sleep -Milliseconds 500
    if ((Test-AfqLocal) -and (Test-Path -LiteralPath 'afq-data\worker.json')) {
        & $python -m afq check-worker 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Output "Ready $base | Dev mode $env:AFQ_DEV_MODE | Paper only"
            return
        }
    }
}
throw 'Local service failed. Inspect .dev\afq-api.err.log and .dev\afq-worker.err.log.'
