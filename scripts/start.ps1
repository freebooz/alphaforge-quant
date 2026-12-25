[CmdletBinding()]
param([switch]$Verify, [switch]$ConfigOnly, [switch]$Offline)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Invoke-AfqDocker {
    & docker.exe @args
    if ($LASTEXITCODE -ne 0) { throw 'Docker operation failed. Check Docker Desktop and docker compose ps -a.' }
}
function New-AfqSecret {
    $buf = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buf) } finally { $rng.Dispose() }
    return [BitConverter]::ToString($buf).Replace('-', '').ToLowerInvariant()
}
if (!(Test-Path -LiteralPath .env)) {
    $lines = @("POSTGRES_PASSWORD=$(New-AfqSecret)", "AFQ_TOKEN=$(New-AfqSecret)", 'AFQ_PORT=8888', 'AFQ_DEV_MODE=1', 'AFQ_CPUS=2', 'AFQ_MEMORY=4g')
    $handle = [IO.File]::Open((Join-Path $PWD '.env'), [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        $data = [Text.Encoding]::ASCII.GetBytes(($lines -join [Environment]::NewLine)+[Environment]::NewLine)
        $handle.Write($data,0,$data.Length)
    } finally { $handle.Dispose() }
}
Invoke-AfqDocker compose version
Invoke-AfqDocker compose config --quiet
if ($ConfigOnly) { Write-Output 'Compose config OK'; return }
Write-Output ("Host UTC {0:o} | CPUs {1} | Drive free {2:N1} GB" -f [DateTime]::UtcNow,[Environment]::ProcessorCount,($PWD.Drive.Free/1GB))
Invoke-AfqDocker info --format 'Docker {{.ServerVersion}} | CPUs {{.NCPU}} | RAM {{.MemTotal}} bytes'
$settings = [IO.File]::ReadAllLines("$pwd\.env")
foreach ($item in 'AFQ_API_PASSWORD','AFQ_WORKER_PASSWORD') {
    if (!($settings -match "^$item=")) {
        [IO.File]::AppendAllText("$pwd\.env", [Environment]::NewLine + "$item=$(New-AfqSecret)" + [Environment]::NewLine, [Text.Encoding]::ASCII)
    }
}
Invoke-AfqDocker compose config --quiet
if (!$Offline) { Invoke-AfqDocker compose build api }
if ($Offline) { Invoke-AfqDocker compose up -d --no-build --pull never --wait --wait-timeout 240 }
else { Invoke-AfqDocker compose up -d --no-build --wait --wait-timeout 240 }
$endpoint = (Invoke-AfqDocker compose port api 8000 | Select-Object -First 1).Trim()
if ($endpoint -notmatch '^127\.0\.0\.1:\d+$') { throw 'Unexpected binding' }
$base = "http://$endpoint"
$health = Invoke-RestMethod -Uri "$base/health/ready" -TimeoutSec 15
if (!$health.ready -or $health.live_trading) { throw 'Invalid mode or unavailable service' }
if ((Invoke-WebRequest -UseBasicParsing -Uri $base -TimeoutSec 15).Content -notmatch 'id="app"') { throw 'Web application unavailable' }
Invoke-AfqDocker compose exec -T worker python -m afq doctor
if ($Verify) {
    Invoke-AfqDocker compose exec -T worker python -m pytest -q -p no:cacheprovider
    Invoke-AfqDocker compose exec -T api python -m afq.smoke
}
Write-Output "Ready $base | Simulation only"
