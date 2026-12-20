# The installed app and the source checkout place the updater in different locations.
param([switch]$CheckOnly)
$root = [IO.Path]::GetFullPath("$PSScriptRoot/../..")
if ([IO.File]::Exists("$root/.arctree-install.json")) {
    $scriptPath = "$root/bin/Update-ArcTree.ps1"
} elseif ([IO.File]::Exists("$root/pyproject.toml")) {
    $scriptPath = "$root/Update-ArcTree.ps1"
} else {
    $scriptPath = "$PSScriptRoot/../Update-ArcTree.ps1"
}
if (![IO.File]::Exists($scriptPath)) { throw "ArcTree updater not found: $scriptPath" }
& $scriptPath -Edition PowerShell -CheckOnly:$CheckOnly
