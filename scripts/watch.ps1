[CmdletBinding()]
param([switch]$Stop,[switch]$Status,[switch]$Background)
$ErrorActionPreference='Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
. "$PSScriptRoot\release-inputs.ps1"
$dir = Join-Path $root '.dev'
[void][IO.Directory]::CreateDirectory($dir)
$lock = Join-Path $dir 'release-watch.lock'
$signal = Join-Path $dir 'release-watch.stop'
$log = Join-Path $dir 'release-watch.log'
$receipt = Join-Path $dir 'release-version.txt'
function Write-AfqWatchLog([string]$Message) {
    [IO.File]::AppendAllText($log,"$(Get-Date -Format s) $Message" + [Environment]::NewLine)
}
if ($Background) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $info.Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $PSCommandPath + '"'
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    [Diagnostics.Process]::Start($info).Dispose()
    return
}
if ($Stop) {
    [IO.File]::WriteAllText($signal,'stop')
    Write-Output 'Stop requested. Any in-progress build will finish first.'
    return
}
try {
    $handle=[IO.File]::Open($lock,'OpenOrCreate','ReadWrite','None')
} catch [IO.IOException] {
    Write-Output 'Auto publish already running.'
    if ($Status) { Get-Content -LiteralPath $log -Tail 4 }
    return
}
if ($Status) {
    $handle.Dispose()
    Write-Output 'Auto publish stopped.'
    return
}
try {
    [IO.File]::WriteAllText($signal,'running')
    Write-AfqWatchLog "Watching source files for Docker 127.0.0.1:8888 (PID $PID)"
    $cache=@{}
    $refreshAt=[datetime]::MinValue
    $pending=''
    $lastFailure=''
    $retryAt=[datetime]::MinValue
    while ([IO.File]::ReadAllText($signal) -ne 'stop') {
        Start-Sleep -Seconds 4
        try {
            # The watcher can reuse unchanged files. The publisher always hashes all inputs.
            if ((Get-Date) -ge $refreshAt) {
                $cache.Clear()
                $refreshAt=(Get-Date).AddMinutes(2)
            }
            $current=Get-AfqReleaseFingerprint -Cache $cache
            if ([IO.File]::Exists($receipt) -and [IO.File]::ReadAllText($receipt).Trim() -eq $current) {
                $pending=''
                continue
            }
            if ($current -ne $pending) { $pending=$current; continue }
            if ($current -eq $lastFailure -and (Get-Date) -lt $retryAt) { continue }
            if ([IO.File]::ReadAllText($signal) -eq 'stop') { break }
            Write-AfqWatchLog "Publishing $($current.Substring(0,12))"
            # No second listener. The same Compose project builds and then replaces its services.
            $buildLog=Join-Path $dir 'release-build.log'
            $process=Start-Process -FilePath powershell.exe -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $PSScriptRoot + '\start.ps1"'),'-Automatic') -WorkingDirectory $root -NoNewWindow -Wait -PassThru -RedirectStandardOutput $buildLog -RedirectStandardError "$buildLog.err"
            if ($process.ExitCode -ne 0) { throw "Build or readiness check failed ($($process.ExitCode)). See .dev/release-build.log and .err" }
            Write-AfqWatchLog "Ready http://127.0.0.1:8888/ $($current.Substring(0,12))"
            $pending=''
            $lastFailure=''
        } catch {
            $lastFailure=$pending
            $retryAt=(Get-Date).AddSeconds(60)
            Write-AfqWatchLog $_.Exception.Message
        }
    }
} finally {
    Write-AfqWatchLog 'Stopped'
    $handle.Dispose()
}
