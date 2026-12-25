[CmdletBinding()]
param([switch]$Offline, [switch]$Archive, [switch]$TestOnly, [int]$Epochs=5)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$env:AFQ_MODE='paper'
$env:AFQ_REQUIRE_RUST='1'
$env:PYTHONUTF8='1'
$env:OMP_NUM_THREADS='2'
$env:OPENBLAS_NUM_THREADS='1'
$env:POLARS_MAX_THREADS='2'
$env:TMP="$PWD\.dev\tmp"
$env:TEMP=$env:TMP
$env:TMPDIR=$env:TMP
$env:npm_config_cache="$PWD\.dev\npm"
$env:CARGO_HOME="$PWD\.dev\cargo"
[IO.Directory]::CreateDirectory($env:TMP) | Out-Null
if (Test-Path -LiteralPath '.dev\rust-local\bin\rustc.exe') {
    $env:Path="$PWD\.dev\rust-local\bin;$env:Path"
}
$python = "$PWD\.venv\Scripts\python.exe"
function Invoke-AfqStep {
    param([string]$Program)
    & $Program @args
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with status $LASTEXITCODE" }
}
if (!(Test-Path -LiteralPath $python)) {
    if ($Offline) { throw 'Offline setup requires an existing .venv' }
    Invoke-AfqStep py.exe -3 -m venv .venv
    Invoke-AfqStep $python -m pip install -r requirements.txt
}
Invoke-AfqStep $python -m pip check
Invoke-AfqStep cargo.exe test --locked --offline
Invoke-AfqStep cargo.exe build --locked --release --offline
if (!$Offline -and !(Test-Path -LiteralPath web\node_modules)) {
    Invoke-AfqStep npm.cmd --prefix web ci --no-audit --no-fund
}
Invoke-AfqStep npm.cmd --prefix web run build
Invoke-AfqStep $python -m afq doctor
Invoke-AfqStep $python -m pytest -q
if ($TestOnly) { return }
$modeFlags = @()
if ($Offline) { $modeFlags += '--offline' }
if ($Archive) {
    Invoke-AfqStep $python -m afq history @modeFlags
    $modeFlags += '--archive'
}
Invoke-AfqStep $python -m afq research --epochs $Epochs @modeFlags
