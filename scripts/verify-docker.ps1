[CmdletBinding()]
param([switch]$EngineOnly,[switch]$Isolated,[switch]$BuildOnly,[switch]$ReuseImage)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$platform = & docker.exe info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0 -or $platform -ne 'linux') {throw 'Connect to Docker Desktop in Linux container mode.'}
& docker.exe version --format 'Docker server {{.Server.Version}}'
if ($LASTEXITCODE -ne 0) {throw 'Docker handshake failed'}
if ($EngineOnly) {return}
if ($Isolated) {
    $settings = @{
        COMPOSE_FILE="compose.yaml;compose.verify.yaml"
        COMPOSE_PATH_SEPARATOR=';'
        COMPOSE_PROJECT_NAME='alphaforge-quant-v12-verify'
        AFQ_LEDGER_VOLUME='alphaforge-quant-v12-verify_ledger'
        AFQ_RESEARCH_VOLUME='alphaforge-quant-v12-verify_research'
        AFQ_IMAGE='alphaforge-quant:v12-verify'
        AFQ_ARCHIVE_POLL='0'
        AFQ_DEV_MODE='1'
    }
    $old = @{}
    try {
        foreach ($key in $settings.Keys) {
            $old[$key]=[Environment]::GetEnvironmentVariable($key,'Process')
            [Environment]::SetEnvironmentVariable($key,$settings[$key],'Process')
        }
        & "$PSScriptRoot\start.ps1" -Offline:$ReuseImage
        if (!$BuildOnly) {
            $python = Join-Path $PWD '.venv\Scripts\python.exe'
            if (!(Test-Path -LiteralPath $python)) {throw 'Use the project Python environment for the recovery drill.'}
            & $python "$PSScriptRoot\docker-drill.py"
            if ($LASTEXITCODE) {throw 'Isolated verification failed'}
        }
        & docker.exe compose ps --all
        if ($LASTEXITCODE) {throw 'Cannot list isolated verification services'}
    } finally {
        foreach ($key in $old.Keys) {[Environment]::SetEnvironmentVariable($key,$old[$key],'Process')}
    }
    return
}
if ($BuildOnly -or $ReuseImage) {throw 'Specify -Isolated for verification-only arguments.'}
& "$PSScriptRoot\start.ps1" -Verify
& docker.exe compose ps --all
if ($LASTEXITCODE -ne 0) {throw 'Cannot list services'}
