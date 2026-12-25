[CmdletBinding()]
param([switch]$Verify, [switch]$ConfigOnly, [switch]$Offline, [switch]$OpenBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Invoke-AfqDocker {
    & docker.exe @args
    if ($LASTEXITCODE -ne 0) { throw "Docker failed ($LASTEXITCODE). Check Docker Desktop, docker compose ps -a and docker compose logs --tail 60." }
}
function New-AfqSecret {
    $buf = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buf) } finally { $rng.Dispose() }
    return [BitConverter]::ToString($buf).Replace('-', '').ToLowerInvariant()
}
function Initialize-AfqConfig {
    $path = Join-Path $PWD '.env'
    if (![IO.File]::Exists($path)) {
        [IO.File]::Copy((Join-Path $PWD '.env.example'), $path)
    }
    $lines = [IO.File]::ReadAllLines($path)
    $changed = $false
    foreach ($key in 'POSTGRES_PASSWORD','AFQ_API_PASSWORD','AFQ_WORKER_PASSWORD','AFQ_TOKEN') {
        $entries = @($lines -cmatch "^\s*(?:export\s+)?$key\s*=")
        if ($entries.Count -gt 1) { throw "Duplicate $key in .env" }
        if (!$entries.Count) {
            $lines += "$key=$(New-AfqSecret)"
        } elseif (($entries[0] -split '=',2)[1] -match '^\s*(?:""|'''')?\s*(?:#.*)?$') {
            $lines[[array]::IndexOf($lines,$entries[0])] = "$key=$(New-AfqSecret)"
        } else { continue }
        $changed = $true
    }
    if ($changed) {
        $tmp = "$path.$([Guid]::NewGuid()).tmp"
        [IO.File]::WriteAllLines($tmp, $lines, [Text.UTF8Encoding]::new($false))
        [IO.File]::Replace($tmp, $path, [NullString]::Value)
    }
}
if (!(Get-Command docker.exe -ErrorAction SilentlyContinue)) { throw 'Install Docker Desktop with Linux containers first.' }
Invoke-AfqDocker compose version
Initialize-AfqConfig
Invoke-AfqDocker compose config --quiet
if ($ConfigOnly) { Write-Output 'Compose config OK'; return }
if ($Verify -and $Offline) { throw '-Verify requires online access. Use -Offline separately.' }
Write-Output ("Host UTC {0:o} | CPUs {1} | Drive free {2:N1} GB" -f [DateTime]::UtcNow,[Environment]::ProcessorCount,($PWD.Drive.Free/1GB))
function Get-AfqEngineOS {
    $ErrorActionPreference = 'Continue'
    $platform = & docker.exe info --format '{{.OSType}}' 2>$null
    if ($LASTEXITCODE -eq 0) { return $platform }
}
$platform = Get-AfqEngineOS
if (!$platform -and !$env:DOCKER_HOST -and (Invoke-AfqDocker context show) -in 'default','desktop-linux') {
    Write-Output 'Starting Docker Desktop...'
    Invoke-AfqDocker desktop start --timeout 180
    $platform = Get-AfqEngineOS
}
if ($platform -ne 'linux') { throw 'Connect to a running local Docker engine in Linux container mode.' }
Invoke-AfqDocker info --format 'Docker {{.ServerVersion}} | CPUs {{.NCPU}} | RAM {{.MemTotal}} bytes'
if (!$Offline) {
    # BuildKit's registry token request runs in the CLI on Windows.
    $previousProxy = $env:HTTPS_PROXY
    try {
        if (!$previousProxy) {
            $proxy = [Net.WebRequest]::GetSystemWebProxy().GetProxy([uri]'https://auth.docker.io/')
            if ($proxy -and $proxy.IsLoopback -and $proxy.Scheme -eq 'http') {
                $env:HTTPS_PROXY = $proxy.GetLeftPart([UriPartial]::Authority)
                Write-Output 'Using Windows loopback proxy for the Docker build.'
            }
        }
        Invoke-AfqDocker compose build api
        Invoke-AfqDocker compose pull --policy missing db
    } finally {
        $env:HTTPS_PROXY = $previousProxy
    }
}
Invoke-AfqDocker compose up -d --no-build --pull never --wait --wait-timeout 240
function Get-AfqReadyUrl {
    $endpoint = (Invoke-AfqDocker compose port api 8000 | Select-Object -First 1).Trim()
    if ($endpoint -notmatch '^127\.0\.0\.1:\d+$') { throw 'Unexpected binding' }
    $url = "http://$endpoint"
    $health = Invoke-RestMethod -Uri "$url/health/ready" -TimeoutSec 15
    if (!$health.ready -or $health.environment -ne 'paper' -or $health.live_trading -ne $false) { throw 'Invalid mode or unavailable service' }
    if ((Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 15).Content -notmatch 'id="app"') { throw 'Web application unavailable' }
    return $url
}
$base = Get-AfqReadyUrl
Invoke-AfqDocker compose exec -T worker python -m afq doctor
if ($Verify) {
    Invoke-AfqDocker compose exec -T worker python -m pytest -q -p no:cacheprovider
    if ($env:COMPOSE_PROJECT_NAME -eq 'alphaforge-quant-verify') {
        $output = Invoke-AfqDocker compose exec -T api python -m afq.smoke --fixture
        Write-Output $output
        if (($output -join ' ') -notmatch 'HTTP OK \| ([a-f0-9]{32}) \|') { throw 'Missing verification run' }
        $rid = $Matches[1]
        Invoke-AfqDocker compose restart api worker
        Invoke-AfqDocker compose up -d --no-build --pull never --wait --wait-timeout 240
        $base = Get-AfqReadyUrl
        Invoke-AfqDocker compose exec -T worker python -m afq check-worker
        Invoke-AfqDocker compose exec -T api python -m afq.smoke --resume $rid
    } else {
        Invoke-AfqDocker compose exec -T api python -m afq.smoke
    }
}
Write-Output "Ready $base | Simulation only"
if ($OpenBrowser) { Start-Process -FilePath $base }
