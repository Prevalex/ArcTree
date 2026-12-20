#requires -Version 5.1
<#
.SYNOPSIS
Check or update installed ArcTree and ArcRePack editions from the latest stable Windows release.
.EXAMPLE
.\Update-ArcTree.ps1 -CheckOnly
.EXAMPLE
.\Update-ArcTree.ps1 -Edition Pipx
#>
[CmdletBinding()]
param(
    [ValidateSet('All','Both','Python','PowerShell','Pipx')] [string]$Edition = 'All',
    [string]$Root = "$env:LOCALAPPDATA\Programs\ArcTree",
    [switch]$CheckOnly
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'This updater requires Windows.' }
if ($PSBoundParameters.ContainsKey('Root')) {
    if (!$PSBoundParameters.ContainsKey('Edition')) { $Edition = 'Both' }
} elseif ([IO.File]::Exists("$PSScriptRoot\..\.arctree-install.json")) {
    $Root = [IO.Path]::GetFullPath("$PSScriptRoot\..\..")
}
$Root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Root)
$repo = 'Prevalex/ArcTree'
$stable = '^[0-9]+\.[0-9]+\.[0-9]+(?:\.post[0-9]+)?$'

function Get-WindowsVersion($Name) {
    $folder = Join-Path $Root $Name
    $marker = "$folder\.arctree-install.json"
    if (![IO.File]::Exists($marker)) { return }
    $state = [IO.File]::ReadAllText($marker) | ConvertFrom-Json
    if ($state.Format -ne 'ArcTree-Windows-1' -or $state.Edition -ne $Name) {
        throw "Invalid installation record: $marker"
    }
    if ($state.PSObject.Properties['Version']) { return $state.Version }

    # 0.1.1 had no version field. Recognize its PS payload by the concatenated
    # sources in ordinal path order, excluding the locally compiled DLLs.
    $app = "$folder\app"
    if ($Name -eq 'Python') {
        $info = [IO.Directory]::GetDirectories($app, 'arctree-*.dist-info')
        if ($info.Length -eq 1) { return [IO.Path]::GetFileName($info[0]) -replace '^arctree-|\.dist-info$', '' }
    } else {
        $files = [IO.Directory]::GetFiles($app) + [IO.Directory]::GetFiles("$app\modules")
        [Array]::Sort($files, [StringComparer]::Ordinal)
        $bytes = [IO.MemoryStream]::new()
        try {
            foreach ($file in $files) {
                if ($bytes.Length + [IO.FileInfo]::new($file).Length -gt 4MB) { return 'unknown' }
                $data = [IO.File]::ReadAllBytes($file)
                $bytes.Write($data, 0, $data.Length)
            }
            $bytes.Position = 0
            if ((Get-FileHash -InputStream $bytes).Hash -eq '7e63900f1c3ac55d6a6551e45e132e6418fa7b1df0efb4575f5946ee1c9342fa') {
                return '0.1.1'
            }
        } finally { $bytes.Dispose() }
    }
    return 'unknown'
}

function Invoke-Pipx {
    $output = & $pipx @args
    if ($LASTEXITCODE) { throw "pipx $($args[0]) failed with exit code $LASTEXITCODE" }
    $output
}

function Get-PipxPackage {
    $list = (Invoke-Pipx list --json | Out-String) | ConvertFrom-Json
    if (!$list.venvs.PSObject.Properties['arctree']) { return }
    $metadata = $list.venvs.arctree.metadata
    $package = $metadata.main_package
    if ($package.package -ne 'arctree' -or $package.package_or_url -notmatch '^arctree(?:\[tar-zst\])?(?:==[0-9a-z.+]+)?$' -or
        ($package.PSObject.Properties['pinned'] -and $package.pinned) -or
        ($metadata.PSObject.Properties['backend'] -and $metadata.backend -ne 'pip')) {
        Write-Warning 'Skipping pinned, custom or non-pip ArcTree environment in pipx.'
        return
    }
    return $package
}

function Update-PipxPackage($Package, $Wheel, $Version, $Temp) {
    $extra = if ($Package.package_or_url -match '\[tar-zst\]') { '[tar-zst]' } else { '' }
    $hash = (Get-FileHash -LiteralPath $Wheel).Hash.ToLowerInvariant()
    $constraint = "$Temp\constraint.txt"
    $url = [Uri]::new($Wheel).AbsoluteUri
    [IO.File]::WriteAllText($constraint, "arctree @ $url#sha256=$hash")
    # Keep the temporary path out of pipx's permanent install spec. Only
    # arctree is constrained, so pip can still resolve the optional zstandard.
    $before = $env:PIP_CONSTRAINT
    $backend = $env:PIPX_DEFAULT_BACKEND
    try {
        $env:PIP_CONSTRAINT = [Uri]::new($constraint).AbsoluteUri
        $env:PIPX_DEFAULT_BACKEND = 'pip'
        Invoke-Pipx install --force "arctree$extra==$Version" | Out-Host
    } finally {
        $env:PIP_CONSTRAINT = $before
        $env:PIPX_DEFAULT_BACKEND = $backend
    }
    $installed = Get-PipxPackage
    $venvs = Invoke-Pipx environment --value PIPX_LOCAL_VENVS
    $info = "$venvs\arctree\Lib\site-packages\arctree-$Version.dist-info\direct_url.json"
    $origin = [IO.File]::ReadAllText($info) | ConvertFrom-Json
    if ($installed.package_version -ne $Version -or $origin.archive_info.hashes.sha256 -ne $hash) {
        throw 'pipx did not install the verified wheel.'
    }
    $bin = Invoke-Pipx environment --value PIPX_BIN_DIR
    foreach ($name in 'arctree','arcrepack','arctree-rename-slash') {
        & "$bin\$name.exe" -h > $null
        if ($LASTEXITCODE) { throw "pipx check failed: $name" }
    }
    Write-Output "Pipx updated to $Version$extra"
}

function Expand-VerifiedRelease($Release, $Version, $Temp) {
    $filename = "ArcTree-$Version-Windows.zip"
    $url = "https://github.com/$repo/releases/download/v$Version"
    foreach ($name in "$filename.sha256", $filename) {
        $assets = @($Release.assets | Where-Object { $_.name -ceq $name -and $_.state -eq 'uploaded' })
        if ($assets.Count -ne 1 -or $assets[0].digest -cnotmatch '^sha256:[a-f0-9]{64}$') {
            throw "Missing or ambiguous release asset or digest: $name"
        }
        $file = "$Temp\$name"
        Invoke-WebRequest -UseBasicParsing -Uri "$url/$name" -OutFile $file -TimeoutSec 90
        $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
        if ("sha256:$hash" -ne $assets[0].digest) { throw "SHA-256 mismatch: $name" }
    }
    $checksum = [IO.File]::ReadAllText("$Temp\$filename.sha256").TrimEnd([char[]]"`r`n")
    if ($checksum -cne "$($hash.ToLowerInvariant())  $filename") { throw "Invalid SHA-256 file for $filename" }
    Write-Output "Verified $filename SHA-256 $hash"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $bundle = "$Temp\bundle"
    [IO.Compression.ZipFile]::ExtractToDirectory("$Temp\$filename", $bundle)
    $wheels = [IO.Directory]::GetFiles("$bundle\wheel", '*.whl')
    if ($wheels.Length -ne 1 -or [IO.Path]::GetFileName($wheels[0]) -cne "arctree-$Version-py3-none-any.whl" -or
        ![IO.File]::Exists("$bundle\Install-ArcTree.ps1")) {
        throw "Unexpected installer or wheel for $Version"
    }
}

function Invoke-ArcTreeUpdate {
    $current = [ordered]@{}
    foreach ($name in 'Python','PowerShell') {
        if ($Edition -in 'All','Both',$name) {
            $version = Get-WindowsVersion $name
            if ($version) { $current[$name] = $version }
        }
    }
    if ($Edition -in 'All','Pipx') {
        $pipx = Get-Command pipx.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($pipx) {
            $package = Get-PipxPackage
            if ($package) { $current['Pipx'] = $package.package_version }
        } elseif ($Edition -eq 'Pipx') { throw 'pipx.exe was not found in PATH.' }
    }
    if (!$current.Count) { Write-Output 'No matching ArcTree installation.'; return }

    $release = Invoke-RestMethod -UseBasicParsing -Uri "https://api.github.com/repos/$repo/releases/latest" -TimeoutSec 30
    if ($release.draft -or $release.prerelease -or !$release.tag_name.StartsWith('v')) { throw 'Expected a stable release.' }
    $latest = $release.tag_name.Substring(1)
    if ($latest -cnotmatch $stable) { throw "Invalid release version: $latest" }
    $updates = @()
    foreach ($name in $current.Keys) {
        $version = $current[$name]
        if ($version -cnotmatch $stable) {
            Write-Warning "$name $version - skipping unrecognized or development build."
            continue
        }
        $comparison = ([version]($version -replace '\.post','.')).CompareTo([version]($latest -replace '\.post','.'))
        $status = if ($comparison -lt 0) { $updates += $name; 'update available' }
                  elseif ($comparison -eq 0) { 'up to date' } else { 'newer than release, skipping' }
        Write-Output "$name $version - $status (GitHub $latest)"
    }
    if ($CheckOnly -or !$updates.Count) { return }

    $parent = [IO.DirectoryInfo]::new([IO.Path]::GetTempPath())
    $work = $parent.CreateSubdirectory("ArcTree-update-$([guid]::NewGuid().ToString('N'))")
    try {
        $temp = $work.FullName
        Expand-VerifiedRelease $release $latest $temp
        $windows = @($updates | Where-Object { $_ -ne 'Pipx' })
        if ($windows.Count) {
            $selected = if ($windows.Count -eq 2) { 'Both' } else { $windows[0] }
            # Keep both pre-existing PATH ownership and a previous -NoPath choice.
            & "$temp\bundle\Install-ArcTree.ps1" Update -Root $Root -Edition $selected -NoPath
            foreach ($name in $windows) {
                if ((Get-WindowsVersion $name) -ne $latest) { throw "$name version check failed." }
            }
        }
        if ($updates -contains 'Pipx') {
            Update-PipxPackage $package "$temp\bundle\wheel\arctree-$latest-py3-none-any.whl" $latest $temp
        }
    } finally {
        $work.Refresh()
        if ($work.Exists -and $work.Parent.FullName.TrimEnd('\') -eq $parent.FullName.TrimEnd('\') -and
            $work.Name -match '^ArcTree-update-[0-9a-f]{32}$' -and !($work.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $work.Delete($true)
        }
    }
}

# The Windows installer re-enters this mutex on the same thread. Hold it
# across comparison and replacement so a parallel update cannot downgrade us.
$mutex = [Threading.Mutex]::new($false, 'Local\ArcTree-Windows-Install')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (!$locked) { throw 'Another ArcTree installation is running.' }
    Invoke-ArcTreeUpdate
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
