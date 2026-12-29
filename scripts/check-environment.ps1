. "$PSScriptRoot\autonomous-common.ps1"
Get-Location
git --version
git status --short --branch
Get-Command codex.exe, docker.exe, git.exe
codex --version
codex --help
codex exec --help
codex exec resume --help
codex login status
docker version
docker compose version
Invoke-AfqCompose config --quiet
Invoke-AfqCompose ps
Get-Service Schedule
Get-PSDrive -PSProvider FileSystem
[Security.Principal.WindowsIdentity]::GetCurrent().Name
& $AfqPython -m automation.executor --check
if ($LASTEXITCODE -ne 0) {throw 'Check the Python runtime and pydantic dependency'}
