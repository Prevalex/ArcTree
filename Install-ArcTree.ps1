#requires -Version 5.1
<#
.SYNOPSIS
Install, update or remove the per-user Windows commands from this checkout or bundle.
.EXAMPLE
.\Install-ArcTree.ps1 Install -Edition PowerShell
.EXAMPLE
.\Install-ArcTree.ps1 Update
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('Install','Update','Uninstall','Status')] [string]$Action,
    [ValidateSet('Both','Python','PowerShell')] [string]$Edition = 'Both',
    [string]$Root = "$env:LOCALAPPDATA\Programs\ArcTree",
    [string]$PythonExe,
    [switch]$TarZst,
    [switch]$NoPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'This installer requires Windows.' }
. "$PSScriptRoot\scripts\windows\UserPath.ps1"

$Root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Root)
# DirectoryInfo expands 8.3 aliases such as RUNNER~1. Use the same spelling
# for PATH, inventory offsets and cleanup checks, even before the root exists.
$Root = [IO.DirectoryInfo]::new($Root).FullName
if ($Root -match '[;%]') { throw 'Choose an installation path without ; or %.' }
$commands = 'arctree','arcrepack','arctree-rename-slash'
$marker = '.arctree-install.json'

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

function Install-PythonApp($App, $Previous, $State) {
    $runtime = if ($PythonExe) { $PythonExe } elseif ($Previous) { $Previous.Runtime } else { 'python.exe' }
    $State.Runtime = (Get-Command $runtime -CommandType Application | Select-Object -First 1).Source
    Invoke-Checked $State.Runtime @('-I','-c',"import sys; sys.exit(0 if sys.version_info >= (3,12,10) else 'ArcRePack requires Python 3.12.10+')")
    $State.TarZst = [bool]($TarZst -or ($Previous -and $Previous.TarZst))
    $project = $PSScriptRoot
    if ([IO.Directory]::Exists("$PSScriptRoot\wheel")) {
        $wheels = [IO.Directory]::GetFiles("$PSScriptRoot\wheel", 'arctree-*.whl')
        if ($wheels.Length -ne 1) { throw 'Expected one ArcTree wheel in wheel\.' }
        $project = $wheels[0]
    }
    $fromSource = $project -eq $PSScriptRoot
    if ($State.TarZst) { $project += '[tar-zst]' }
    Invoke-Checked $State.Runtime @('-I','-m','pip','--isolated','--disable-pip-version-check',
        'install','--no-compile','--target',$App,$project)
    $info = [IO.Directory]::GetDirectories($App, 'arctree-*.dist-info')
    if ($info.Length -ne 1) { throw 'Cannot identify installed Python version.' }
    $State.Version = [IO.Path]::GetFileName($info[0]) -replace '^arctree-|\.dist-info$', ''
    if ($fromSource) { $State.SourceVersion = $State.Version }
    # pip's generic launchers use the global interpreter without our private target.
    foreach ($command in $commands) { [IO.File]::Delete("$App\bin\$command.exe") }
    # Both Windows editions expose the bundle's updater from the outer bin.
    [IO.File]::Delete("$App\bin\Update-ArcTree.ps1")
    [IO.File]::Copy("$PSScriptRoot\scripts\windows\entry.py", "$App\entry.py")
}

function Install-PowerShellApp($App, $State) {
    $State.Runtime = (Get-Command pwsh.exe -CommandType Application | Select-Object -First 1).Source
    if ([IO.Directory]::Exists("$PSScriptRoot\wheel")) {
        $wheels = [IO.Directory]::GetFiles("$PSScriptRoot\wheel", 'arctree-*.whl')
        if ($wheels.Length -ne 1 -or [IO.Path]::GetFileName($wheels[0]) -notmatch '^arctree-([^-]+)-py3-none-any\.whl$') {
            throw 'Cannot identify the Windows bundle version.'
        }
        $State.Version = $Matches[1]
    } else {
        # Keep Version='source' for the updater even on a clean Git tag.
        . "$PSScriptRoot\ArcTree-PS\modules\Version.ps1"
        $State.SourceVersion = Get-ArcTreeSourceVersion
    }
    $source = "$PSScriptRoot\ArcTree-PS"
    foreach ($scriptName in 'ArcTree','ArcRePack','RenameArchiveSlash','Build') {
        [IO.File]::Copy("$source\$scriptName.ps1", "$App\$scriptName.ps1")
    }
    [void][IO.Directory]::CreateDirectory("$App\modules")
    foreach ($file in [IO.Directory]::GetFiles("$source\modules")) {
        if ([IO.Path]::GetExtension($file) -in '.ps1','.psm1','.cs' -or [IO.Path]::GetFileName($file) -eq 'defaults.json') {
            [IO.File]::Copy($file, "$App\modules\$([IO.Path]::GetFileName($file))")
        }
    }
    Invoke-Checked $State.Runtime @('-NoProfile','-File',"$App\Build.ps1")
}

# A dedicated tree is replaceable only while its inventory still matches.
# Never follow junctions, even when checking an apparently valid installation.
function Get-Inventory([string]$Folder) {
    $pending = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $pending.Push([IO.DirectoryInfo]::new($Folder))
    while ($pending.Count) {
        $dir = $pending.Pop()
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link: $dir" }
        foreach ($item in $dir.GetFileSystemInfos()) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link: $item" }
            $relative = $item.FullName.Substring($Folder.Length + 1)
            if ($item -is [IO.DirectoryInfo]) {
                $pending.Push($item)
                "$relative\"
            } elseif ($relative -ne $marker) {
                $hash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash
                "$hash $relative"
            }
        }
    }
}

function Read-Installation($Folder, $Name) {
    if (![IO.Directory]::Exists($Folder)) { return }
    if (![IO.File]::Exists("$Folder\$marker")) { throw "Unmanaged directory: $Folder" }
    $state = [IO.File]::ReadAllText("$Folder\$marker") | ConvertFrom-Json
    if ($state.Format -ne 'ArcTree-Windows-1' -or $state.Edition -ne $Name -or !$state.Inventory) {
        throw "Invalid installation record in $Folder"
    }
    $changes = Compare-Object $state.Inventory @(Get-Inventory $Folder) -CaseSensitive
    if ($changes) { throw "Unexpected or modified files in $Folder. Check before retrying: $(@($changes)[0].InputObject)" }
    return $state
}

function New-Installation($Folder, $Name, $Previous, $OwnPath) {
    $state = [ordered]@{
        Format = 'ArcTree-Windows-1'
        Edition = $Name
        Version = 'source'
        OwnPath = $OwnPath
        Runtime = ''
        TarZst = $false
        Inventory = @()
    }
    $app = [IO.Directory]::CreateDirectory("$Folder\app").FullName
    $bin = [IO.Directory]::CreateDirectory("$Folder\bin").FullName
    if ($Name -eq 'Python') {
        $suffix = 'py'
        Install-PythonApp $app $Previous $state
    } else {
        $suffix = 'ps'
        Install-PowerShellApp $app $state
    }
    [IO.File]::Copy("$PSScriptRoot\LICENSE", "$Folder\LICENSE")
    [IO.File]::Copy("$PSScriptRoot\Update-ArcTree.ps1", "$bin\Update-ArcTree.ps1")
    [IO.File]::WriteAllText("$Folder\runtime.txt", $state.Runtime)
    $launcher = "$bin\arctree-$suffix.exe"
    Invoke-Checked "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe" @(
        '/nologo','/optimize+',"/out:$launcher","$PSScriptRoot\scripts\windows\Launcher.cs")
    foreach ($command in $commands) {
        $target = "$bin\$command-$suffix.exe"
        if ($target -ne $launcher) { [IO.File]::Copy($launcher, $target) }
        & $target -h > $null
        if ($LASTEXITCODE -ne 0) { throw "Check failed: $target -h" }
    }
    $state.Inventory = @(Get-Inventory $Folder)
    [IO.File]::WriteAllText("$Folder\$marker", ($state | ConvertTo-Json))
}

function Retire-RunningLauncher($Item) {
    # The caller must stay alive to return the update's exit code to cmd.exe.
    # Only its old image is locked. All other files can be removed immediately.
    if (!$Item.Launcher) { return }
    $retired = Join-Path $Root ".retired-$([guid]::NewGuid().ToString('N')).exe"
    [IO.File]::Move("$($Item.Old)\bin\$($Item.Launcher)", $retired)
    $hostExe = if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' }
    $start = [Diagnostics.ProcessStartInfo]::new("$PSHOME\$hostExe")
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.EnvironmentVariables['ARCTREE_RETIRED_EXE'] = $retired
    $start.Arguments = '-NoProfile -NonInteractive -Command "Wait-Process -Id $env:ARCTREE_UPDATE_LAUNCHER_PID -ErrorAction SilentlyContinue; [IO.File]::Delete($env:ARCTREE_RETIRED_EXE)"'
    [Diagnostics.Process]::Start($start).Dispose()
}

function Remove-InstallerTree($Folder) {
    $dir = [IO.DirectoryInfo]::new($Folder)
    if ($dir.Parent.FullName -ne [IO.DirectoryInfo]::new($Root).FullName -or
        $dir.Name -notmatch '^\.(new|old)-[a-f0-9]{32}$') { throw "Unsafe cleanup path: $Folder" }
    if ($dir.Exists) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link: $Folder" }
        $dir.Delete($true)
    }
}

# Stage all selected editions first. If publication fails, restore old directories
# before cleaning the staging area. Never delete a failed rollback's old copy.
$items = @()
$key = $null
$mutex = [Threading.Mutex]::new($false, 'Local\ArcTree-Windows-Install')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw 'Another ArcTree installation is running.' }
    $processPath = $env:Path
    $userPath = ''
    if (!$NoPath -and $Action -ne 'Status') {
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
        $raw = [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
        $original = $key.GetValue('Path', $null, $raw)
        $userPath = [string]$original
        $kind = if ($null -eq $original) { 'ExpandString' } else { $key.GetValueKind('Path') }
        if ($kind -notin 'String','ExpandString') { throw 'Unexpected registry type for user PATH.' }
    }
    foreach ($name in 'Python','PowerShell') {
        if ($Edition -notin 'Both',$name) { continue }
        $folder = Join-Path $Root $name
        $bin = "$folder\bin"
        $previous = Read-Installation $folder $name
        if ($Action -eq 'Status') {
            if (!$previous) { Write-Output "$name absent" }
            else {
                $version = if ($previous.PSObject.Properties['Version']) { $previous.Version } else { 'legacy' }
                Write-Output "$name installed in $bin (version $version, runtime $($previous.Runtime), managed PATH $($previous.OwnPath))"
            }
            continue
        }
        if (!$previous -and $Action -ne 'Install') {
            if ($Action -eq 'Update' -and $Edition -ne 'Both') { throw "$name is not installed." }
            continue
        }
        $remove = $Action -eq 'Uninstall'
        $own = [bool]($previous -and $previous.OwnPath)
        if ($NoPath -and $remove -and $own) { throw "Omit -NoPath to remove the managed PATH entry for $name." }
        if (!$NoPath -and (!$remove -or $own)) {
            $next = Edit-ArcTreePath $userPath $bin $remove
            $own = $own -or ($next -cne $userPath)
            $userPath = $next
            $processPath = Edit-ArcTreePath $processPath $bin $remove
        }
        $id = [guid]::NewGuid().ToString('N')
        $item = [pscustomobject]@{
            Name = $name
            Folder = $folder
            New = Join-Path $Root ".new-$id"
            Old = Join-Path $Root ".old-$id"
            Previous = $previous
            Published = $false
            Launcher = $null
        }
        # The caller can have a short (8.3) path even when the install root is
        # canonical. Accept only known basenames within the verified old bin.
        $suffix = if ($name -eq 'Python') { 'py' } else { 'ps' }
        if ($Action -eq 'Update' -and $env:ARCTREE_UPDATE_LAUNCHER_PID -match '^[1-9][0-9]*$' -and
            $env:ARCTREE_UPDATE_LAUNCHER -in "arctree-$suffix","arcrepack-$suffix") {
            $item.Launcher = "$env:ARCTREE_UPDATE_LAUNCHER.exe"
        }
        $items += $item
        if (!$remove) { New-Installation $item.New $name $previous $own }
    }
    if ($Action -eq 'Update' -and !$items) { throw 'No installation found. Use Install first.' }
    try {
        foreach ($item in $items) {
            if ($item.Previous) {
                $null = Read-Installation $item.Folder $item.Name
                [IO.Directory]::Move($item.Folder, $item.Old)
            }
            if ($Action -ne 'Uninstall') {
                [IO.Directory]::Move($item.New, $item.Folder)
                $item.Published = $true
            }
        }
        if ($key -and $userPath -cne [string]$original) {
            if ($key.GetValue('Path', $null, $raw) -cne $original) { throw 'User PATH changed. Retry.' }
            $key.SetValue('Path', $userPath, $kind)
        }
    } catch {
        foreach ($item in $items) {
            if ($item.Published) { [IO.Directory]::Move($item.Folder, $item.New) }
            if ([IO.Directory]::Exists($item.Old)) { [IO.Directory]::Move($item.Old, $item.Folder) }
        }
        throw
    }
    if ($key) {
        $env:Path = $processPath
        if ($userPath -cne [string]$original) {
            Send-ArcTreeEnvironmentChange
            Write-Output 'Reopen other terminals to refresh PATH.'
        }
    }
    foreach ($item in $items) {
        Write-Output "$Action $($item.Name) OK - $($item.Folder)\bin"
        if ($item.Previous) {
            $null = Read-Installation $item.Old $item.Name
            Retire-RunningLauncher $item
            Remove-InstallerTree $item.Old
        }
    }
} finally {
    if ($key) { $key.Dispose() }
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    foreach ($item in $items) { Remove-InstallerTree $item.New }
}
