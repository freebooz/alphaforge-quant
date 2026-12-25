[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$python="$pwd\.venv\Scripts\python.exe"
$env:AFQ_DATA_DIR="$pwd\afq-data"
$env:PYTHONUTF8='1'
$active=& $python -c "from afq.jobs import connect,sql; db=connect(); conn=db.__enter__(); print(sql(conn,'''SELECT count(*) AS n FROM jobs WHERE state IN ('running','queued')''').fetchone()['n']); db.__exit__(None,None,None)"
if ($LASTEXITCODE -ne 0 -or [int]$active -ne 0) {throw 'Wait for active tasks to finish before stopping.'}
foreach($name in @('afq-api','afq-worker')) {
    $path=Join-Path $pwd ".dev\$name.pid"
    if (!(Test-Path -LiteralPath $path)) {continue}
    $main=Get-Process -Id ([int][IO.File]::ReadAllText($path)) -ErrorAction SilentlyContinue
    if (!$main) {continue}
    if ($main.Path -ne $python -or [Math]::Abs(($main.StartTime-(Get-Item -LiteralPath $path).LastWriteTime).TotalSeconds) -gt 10) {
        throw "Stale process record for $name"
    }
    $children=@(Get-Process -Name python -ErrorAction SilentlyContinue | Where-Object { $_.Parent.Id -eq $main.Id })
    if ($children.Count -gt 1) {throw "Unexpected child list for $name"}
    if ($children.Count -eq 1) {Stop-Process -InputObject $children[0]}
    else {Stop-Process -InputObject $main}
    [void]$main.WaitForExit(3000)
    Write-Output "Stopped $name"
}
