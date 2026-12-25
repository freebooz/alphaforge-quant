[CmdletBinding()]
param([switch]$EngineOnly, [int]$Port=0)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if ($Port -lt 0 -or $Port -gt 65535) {throw 'Invalid port'}
if (!$EngineOnly) {
    & "$PSScriptRoot\start.ps1" -ConfigOnly
}
$platform = & docker.exe info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0) {throw 'Cannot access the configured Docker engine. Run from a Docker-enabled local user session.'}
if ($platform -ne 'linux') {throw 'Linux containers are required'}
& docker.exe version --format 'Docker server {{.Server.Version}}'
if ($LASTEXITCODE -ne 0) {throw 'Docker handshake failed'}
if ($EngineOnly) {return}
$previous = @{}
foreach ($name in 'COMPOSE_PROJECT_NAME','AFQ_DOCKER_PORT','AFQ_IMAGE','AFQ_ARCHIVE_POLL') {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name,'Process')
}
try {
    $env:COMPOSE_PROJECT_NAME='alphaforge-quant-verify'
    $env:AFQ_IMAGE='alphaforge-quant:verify'
    $env:AFQ_ARCHIVE_POLL='0'
    $env:AFQ_DOCKER_PORT=[string]$Port
    & "$PSScriptRoot\start.ps1" -Verify
    & docker.exe compose ps --all
    if ($LASTEXITCODE -ne 0) {throw 'Cannot list verification services'}
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process')
    }
}
