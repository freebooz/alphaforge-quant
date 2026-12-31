[CmdletBinding()]
param([switch]$Verify, [switch]$ConfigOnly, [switch]$Offline, [switch]$OpenBrowser, [switch]$Watch, [switch]$Automatic, [switch]$Gpu)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
# A separate watcher starts with a fresh environment. Keep this checkout's
# explicit device selection across automatic releases, never across projects.
$deviceReceipt = Join-Path $PWD '.dev\release-device.txt'
$defaultProject = !$env:COMPOSE_PROJECT_NAME -and !$env:COMPOSE_FILE -and !$Verify
if ($Gpu) {
    $env:AFQ_TRAIN_DEVICE = 'cuda'
} elseif ($Automatic -and $defaultProject -and !$env:AFQ_TRAIN_DEVICE -and [IO.File]::Exists($deviceReceipt)) {
    if ([IO.File]::ReadAllText($deviceReceipt).Trim() -eq 'cuda') {
        $env:AFQ_TRAIN_DEVICE = 'cuda'
        Write-Output 'Using GPU worker from the last successful local deployment.'
    }
}
$gpuWorker = $env:AFQ_TRAIN_DEVICE -eq 'cuda'
if ($gpuWorker) {
    $files = if ($env:COMPOSE_FILE) { $env:COMPOSE_FILE -split ';' } else { @('compose.yaml') }
    if ($files -notcontains 'compose.gpu.yaml') {
        $env:COMPOSE_FILE = (@($files) + 'compose.gpu.yaml') -join ';'
    }
}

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
    foreach ($key in 'POSTGRES_PASSWORD','AFQ_API_PASSWORD','AFQ_WORKER_PASSWORD','AFQ_TOKEN','AFQ_AI_MASTER') {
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
. "$PSScriptRoot\release-inputs.ps1"
[void][IO.Directory]::CreateDirectory("$PWD\.dev")
$isolated=$env:COMPOSE_PROJECT_NAME -eq 'alphaforge-quant-v12-verify'
if (!$isolated -and (Test-Path -LiteralPath '.dev\agent-service\enabled') -and !(Test-Path -LiteralPath '.dev\agent-service\stop')) {
    $env:COMPOSE_PROFILES='autonomous'
    $env:AFQ_REVISION=(git rev-parse HEAD)
}
$lockName=if ($isolated) {'release-v12-verify.lock'} else {'release.lock'}
$deploymentLock = [IO.File]::Open("$PWD\.dev\$lockName",'OpenOrCreate','ReadWrite','None')
try {
$revision=Get-AfqReleaseFingerprint
if ($Verify -and $Offline) { throw '-Verify requires online access. Use -Offline separately.' }
Write-Output ("Host UTC {0:o}" -f [DateTime]::UtcNow)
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
Invoke-AfqDocker info --format 'Docker {{.ServerVersion}}'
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
        # Docker Desktop may discard the old image ID when build replaces its last tag.
        # Keep one local reference for isolated probes tied to the running scheduler.
        if (!$isolated -and $env:COMPOSE_PROFILES -eq 'autonomous') {
            $schedulerId = Invoke-AfqDocker compose ps --status running -q scheduler
            if ($schedulerId) {
                $runningImage = Invoke-AfqDocker inspect --format '{{.Image}}' $schedulerId
                if ($runningImage -notmatch '^sha256:[0-9a-f]{64}$') { throw 'Invalid scheduler image ID' }
                & docker.exe image inspect --format '{{.Id}}' $runningImage | Out-Null
                if ($LASTEXITCODE -eq 0) {
                    Invoke-AfqDocker image tag $runningImage alphaforge-quant:bridge-previous
                } else {
                    Write-Warning 'Previous scheduler image is already unavailable. Proceeding with recovery build.'
                }
            }
        }
        Invoke-AfqDocker compose build api
        if ($gpuWorker) { Invoke-AfqDocker compose build worker }
        Invoke-AfqDocker compose pull --policy missing db
    } finally {
        $env:HTTPS_PROXY = $previousProxy
    }
}
if (!$gpuWorker -and !$isolated -and !$env:COMPOSE_FILE -and (Test-Path -LiteralPath "$env:windir\System32\nvml.dll")) {
    # Use utility-only GPU access if the CPU image can read NVML. Keep this
    # optional probe before the final version and handover checks.
    $workerImage = (Invoke-AfqDocker compose config --format json | ConvertFrom-Json).services.worker.image
    $probe = $null
    try {
        $probe = & docker.exe run --rm --pull never --network none --read-only --cap-drop ALL --runtime nvidia -e NVIDIA_VISIBLE_DEVICES=0 -e NVIDIA_DRIVER_CAPABILITIES=utility --entrypoint python $workerImage -c "from afq.native_resources import gpu; print(int(gpu()['gpu_name'] is not None))" 2>$null
    } catch { $probe = $null }
    if ($LASTEXITCODE -eq 0 -and $probe -eq '1') {
        $env:AFQ_MONITOR_RUNTIME='nvidia'
        $env:NVIDIA_VISIBLE_DEVICES='0'
        Write-Output 'Worker GPU monitoring enabled (Rust NVML, utility only).'
    }
}
# Gate only the short replacement phase. Leave in-flight work and builds alone.
$updateLock = $null
try {
    if (!$isolated) {
        $updateLock = [IO.File]::Open("$PWD\.dev\service-update.lock",'OpenOrCreate','ReadWrite','None')
    }
    if ($Automatic) {
        if ($revision -ne (Get-AfqReleaseFingerprint)) { throw 'Source changed while building. Will publish the new revision.' }
        $dbRunning = Invoke-AfqDocker compose ps --status running -q db
        if ($dbRunning) {
            $count = Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT count(*) FROM jobs WHERE state IN ('running','queued')"
            if ($count -ne '0') { throw 'Deployment deferred while training tasks are active.' }
            $hasRooms = Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT to_regclass('public.ws_rooms') IS NOT NULL"
            if ($hasRooms -eq 't') {
                $ledgers = Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT name FROM public.ws_rooms"
                foreach ($ledger in $ledgers) {
                    if ($ledger -notmatch '^room_(owner|[a-f0-9]{32})_(cn|hk|us)$') { throw 'Invalid workspace name' }
                    $count = Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT count(*) FROM $ledger.jobs WHERE state IN ('running','queued')"
                    if ($count -ne '0') { throw 'Deployment deferred while workspace training tasks are active.' }
                    if ($env:COMPOSE_PROFILES -eq 'autonomous') {
                        $count = Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT count(*) FROM $ledger.automation_tasks WHERE status IN ('CLAIMED','RUNNING','EVALUATING','CANDIDATE_READY','PENDING','READY')"
                        if ($count -ne '0') {throw 'Deployment deferred during a workspace agent handover.'}
                    }
                }
            }
            if ($env:COMPOSE_PROFILES -eq 'autonomous') {
                $count=Invoke-AfqDocker compose exec -T db psql -U afq -d afq -Atc "SELECT count(*) FROM automation_tasks WHERE status IN ('RUNNING','EVALUATING','CANDIDATE_READY','PENDING','READY')"
                if ($count -ne '0') {throw 'Deployment deferred during an agent handover.'}
            }
        }
    }
    Invoke-AfqDocker compose up -d --no-build --pull never --wait --wait-timeout 240
} finally {
    if ($updateLock) { $updateLock.Dispose() }
}
function Get-AfqReadyUrl {
    if ($isolated) {
        Invoke-AfqDocker compose exec -T api python -m afq.smoke --read-only
        return 'container loopback (no host port)'
    }
    $endpoint = (Invoke-AfqDocker compose port api 8000 | Select-Object -First 1).Trim()
    if ($endpoint -ne '127.0.0.1:8888') { throw 'Unexpected binding' }
    $url = "http://$endpoint"
    $health = Invoke-RestMethod -Uri "$url/health/ready" -TimeoutSec 15
    if (!$health.ready -or $health.environment -ne 'paper' -or $health.live_trading -ne $false) { throw 'Invalid mode or unavailable service' }
    $index=Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 15 -Headers @{'Cache-Control'='no-cache'}
    if ($index.Content -notmatch 'afq-workbench' -or $index.Content -notmatch 'src="(/assets/index-[\w-]+\.js)"') { throw 'Wrong UI version. Rebuild the application.' }
    $bundle=$Matches[1]
    $served=Invoke-WebRequest -UseBasicParsing -Uri "$url$bundle" -TimeoutSec 15
    $served.RawContentStream.Position=0
    $sha=[Security.Cryptography.SHA256]::Create()
    try {
        $hash=[BitConverter]::ToString($sha.ComputeHash($served.RawContentStream)).Replace('-','')
    } finally {
        $sha.Dispose()
    }
    $expected=((Invoke-AfqDocker compose exec -T api sha256sum "/app/web/dist$bundle") -split ' ')[0]
    if ($hash -ne $expected) { throw 'Published application does not match the Docker image.' }
    Write-Host "Verified UI $bundle SHA256 $hash"
    return $url
}
$base = Get-AfqReadyUrl
Invoke-AfqDocker compose exec -T worker python -m afq doctor
if ($gpuWorker) {
    Invoke-AfqDocker compose exec -T worker python -c "import torch; from afq.resources import training_gpu; assert torch.cuda.is_available(), 'CUDA unavailable'; print(torch.__version__, training_gpu())"
}
if ($Verify) {
    Invoke-AfqDocker compose exec -T worker python -m pytest -q -p no:cacheprovider
    Invoke-AfqDocker compose exec -T api python -m afq.smoke --read-only
}
Write-Output "Ready $base | Simulation only"
if (!$Offline -and !$isolated) {
    if ($defaultProject -and $env:AFQ_TRAIN_DEVICE -in @('cuda','cpu','auto')) {
        [IO.File]::WriteAllText($deviceReceipt,$env:AFQ_TRAIN_DEVICE)
    }
    [IO.File]::WriteAllText("$PWD\.dev\release-version.txt",$revision)
}
} finally {
    $deploymentLock.Dispose()
}
if ($Watch) {
    & "$PSScriptRoot\watch.ps1" -Background
}
if ($OpenBrowser) { Start-Process -FilePath $base }
