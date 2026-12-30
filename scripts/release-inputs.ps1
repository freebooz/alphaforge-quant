# Fingerprint the files used by the Docker build and the Compose deployment.
function Get-AfqReleaseFingerprint {
    param([hashtable]$Cache)
    $root = Split-Path -Parent $PSScriptRoot
    $names = @('Dockerfile','.dockerignore','compose.yaml','compose.override.yaml','.env','.env.example',
        'Cargo.toml','Cargo.lock','requirements.txt','requirements-ai.txt','scripts/start.ps1','scripts/release-inputs.ps1',
        'scripts/watch.ps1','deploy.cmd','compose.gpu.yaml')
    $files = @(
        foreach ($name in $names) {
            $path = Join-Path $root $name
            if ([IO.File]::Exists($path)) {Get-Item -Force -LiteralPath $path}
        }
        Get-ChildItem -LiteralPath (Join-Path $root 'web') -File -Force
        foreach ($name in 'web/src','web/public','afq','automation','crates','tests','migrations') {
            $path = Join-Path $root $name
            if ([IO.Directory]::Exists($path)) {
                Get-ChildItem -LiteralPath $path -File -Recurse -Force |
                    Where-Object { $_.FullName -notmatch '[\\/](?:__pycache__|node_modules|\.pytest_cache|target)[\\/]|\.pyc$' }
            }
        }
    )
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $parts = foreach ($file in ($files | Sort-Object FullName)) {
            $key = $file.FullName
            $stamp = "$($file.LastWriteTimeUtc.Ticks):$($file.Length)"
            if ($null -ne $Cache -and $Cache[$key].Stamp -eq $stamp) {
                $Cache[$key].Part
                continue
            }
            $stream = [IO.File]::OpenRead($file.FullName)
            try {
                $part = $file.FullName.Substring($root.Length) + '=' + [BitConverter]::ToString($sha.ComputeHash($stream))
            } finally { $stream.Dispose() }
            if ($null -ne $Cache) { $Cache[$key] = @{Stamp=$stamp; Part=$part} }
            $part
        }
        return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(($parts -join "|")))).Replace('-','')
    } finally { $sha.Dispose() }
}
