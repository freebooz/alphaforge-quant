. "$PSScriptRoot\autonomous-common.ps1"
foreach ($script in Get-ChildItem $PSScriptRoot -Filter '*.ps1') {
    $parseErrors=$null
    [void][System.Management.Automation.Language.Parser]::ParseFile($script.FullName,[ref]$null,[ref]$parseErrors)
    if ($parseErrors) { throw ($script.Name + ': ' + ($parseErrors -join ' ')) }
}
Invoke-AfqCompose config --quiet
Invoke-AfqCompose exec -T scheduler python -m automation.scheduler --health
Invoke-AfqIsolationTests 'autonomous'
(Invoke-AfqOperation).scheduler
