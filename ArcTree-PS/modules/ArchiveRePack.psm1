#requires -Version 7.6
using namespace System.Collections.Generic
using namespace System.IO
using namespace System.Security.AccessControl
using namespace System.Security.Principal

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ArchiveCommon.psm1') -Scope Local
. (Join-Path $PSScriptRoot 'ArchiveManifest.ps1')
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$pathComparer = $IsWindows ? [StringComparer]::OrdinalIgnoreCase : [StringComparer]::Ordinal

function Get-NominalArchive([string]$Path) {
    $name = [Path]::GetFileName($Path) -replace '(\.7z)\.\d+\z','$1' -replace '\.part\d+(\.rar)\z','$1'
    $name = $name -replace '\.z\d+\z','.zip' -replace '\.r\d+\z','.rar'
    return [Path]::Combine([Path]::GetDirectoryName($Path), $name)
}

function Get-FirstArchiveVolume([string]$Nominal, [string[]]$Volumes) {
    $baseLength = [Path]::GetFileNameWithoutExtension($Nominal).Length
    $group = ''
    $main = $false
    $numbers = [Dictionary[long,string]]::new()
    foreach ($path in $Volumes) {
        if ($pathComparer.Equals($path, $Nominal)) { $main = $true; continue }
        $suffix = [Path]::GetFileName($path).Substring($baseLength)
        if ($suffix -notmatch '^(\.part|\.7z\.|\.z|\.r)(\d+)(?:\.rar)?\z' -or ($group -and $group -ne $Matches[1])) {
            Stop-ArchiveOperation 'Mixed or unsupported archive volume families'
        }
        $group = $Matches[1].ToLowerInvariant()
        $number = ConvertFrom-ArchiveNumber $Matches[2]
        if (!$numbers.TryAdd($number, $path)) { Stop-ArchiveOperation 'Duplicate archive volume' }
    }
    if (!$group -and !$main) { Stop-ArchiveOperation 'Archive not found or unsupported volume names' }
    $needsMain = $group -notin '.part','.7z.'
    if ($needsMain -ne $main) { Stop-ArchiveOperation 'Mixed archive volume families or missing main volume' }
    $first = $group -eq '.r' ? 0L : 1L
    for ($i = $first; $i -lt $first + $numbers.Count; $i++) {
        if (!$numbers.ContainsKey($i)) { Stop-ArchiveOperation 'Missing or non-contiguous archive volumes' }
    }
    return $main ? $Nominal : $numbers[$first]
}

function Get-VolumeId([string]$Path) {
    if ($IsWindows) { return [ArcTree.ArchiveIO]::WindowsFileId($Path) }
    $stat = & /usr/bin/stat -Lc '%d:%i' -- $Path 2>$null
    if ($LASTEXITCODE) { throw [IOException]::new() }
    return $stat
}

function Assert-DistinctVolumes([string[]]$SourceFiles, [string[]]$OldFiles, [string[]]$Secrets) {
    $ids = [HashSet[string]]::new()
    foreach ($file in $SourceFiles) { [void]$ids.Add((Get-VolumeId $file)) }
    $oldIds = [HashSet[string]]::new()
    foreach ($file in $OldFiles) {
        $id = Get-VolumeId $file
        if ($ids.Contains($id)) { Stop-ArchiveOperation 'Source and result must be different archive families' }
        [void]$oldIds.Add($id)
    }
    foreach ($path in $Secrets) {
        if (!$path) { continue }
        $id = Get-VolumeId (Resolve-ArchivePath $path)
        if ($ids.Contains($id) -or $oldIds.Contains($id)) {
            Stop-ArchiveOperation 'A password file cannot be an input or result archive volume'
        }
    }
}

function Get-RepackReader([string]$Family, $Profiles) {
    $key = $Family -eq 'zip' ? 'zip' : '7z'
    $profile = $Profiles[$key]
    if (!$profile -or (Get-ArchiveFamily $profile) -ne $key) {
        Stop-ArchiveOperation "Reading this archive requires the native $key profile in ArcTree configuration"
    }
    Assert-ArchiveOptions $profile
    return @{ Family = $Family; Executable = Resolve-ArchiveExecutable $profile.executable }
}

function New-RepackWorkspace([string]$Parent) {
    $path = [Path]::Combine($Parent, '.arcrepack-' + [guid]::NewGuid().ToString('N'))
    if ($IsWindows) {
        # Apply the protected, inheritable DACL at creation, before any plaintext is written.
        $acl = [DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $identity = [WindowsIdentity]::GetCurrent()
        try {
            foreach ($sid in $identity.User, [SecurityIdentifier]::new('S-1-5-32-544')) {
                $acl.AddAccessRule([FileSystemAccessRule]::new($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
            }
            [FileSystemAclExtensions]::Create([DirectoryInfo]::new($path), $acl)
        } finally { $identity.Dispose() }
    } else {
        [void][Directory]::CreateDirectory($path, [UnixFileMode]448)
    }
    return $path
}

function Copy-InputVolumes([string[]]$Volumes, [string]$Incoming) {
    $before = foreach ($path in $Volumes) {
        $info = [FileInfo]::new($path)
        @{ Path = $path; Length = $info.Length; Time = $info.LastWriteTimeUtc.Ticks }
    }
    foreach ($path in $Volumes) {
        # File.Copy would propagate the Windows read-only bit and prevent cleanup.
        $copy = [Path]::Combine($Incoming, [Path]::GetFileName($path))
        $sourceStream = [File]::OpenRead($path)
        try {
            $destination = [File]::Open($copy, 'CreateNew', 'Write', 'None')
            try { $sourceStream.CopyTo($destination) }
            finally { $destination.Dispose() }
        } finally { $sourceStream.Dispose() }
    }
    foreach ($item in $before) {
        $info = [FileInfo]::new($item.Path)
        if ($item.Length -ne $info.Length -or $item.Time -ne $info.LastWriteTimeUtc.Ticks) {
            Stop-ArchiveOperation 'Source volumes changed while copying'
        }
    }
}

function Expand-VerifiedTree($Reader, $Archive, $Manifest, [byte[]]$Password, [string]$Root) {
    $scratch = [Path]::GetDirectoryName($Root)
    $hashes = [Dictionary[string,string]]::new([StringComparer]::Ordinal)
    foreach ($pair in $Manifest.Tree.GetEnumerator()) {
        if ($null -eq $pair.Value) { [void][Directory]::CreateDirectory([Path]::Combine($Root, $pair.Key)) }
    }
    foreach ($entry in $Manifest.Entries) {
        if ($entry.Directory) { continue }
        $outputFile = [File]::Open([Path]::Combine($Root, $entry.Relative), 'CreateNew', 'Write', 'None')
        try {
            $hashes[$entry.Relative] = Read-ArchiveEntry $Reader $Archive $entry $Password $scratch $outputFile
        } finally { $outputFile.Dispose() }
    }
    return $hashes
}

function Write-RepackedArchive($Profile, $Executable, $Root, $Staged, [byte[]]$Password, $Tree) {
    $specs = [List[string]]::new()
    $separator = [Path]::DirectorySeparatorChar
    # Select only validated files and empty leaf directories, never a recursive parent.
    $parents = [HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($path in $Tree.psbase.Keys) {
        $index = $path.LastIndexOf('/')
        if ($index -gt 0) { [void]$parents.Add($path.Substring(0, $index)) }
    }
    foreach ($path in $Tree.psbase.Keys) {
        if (!$parents.Contains($path)) { $specs.Add(".$separator" + $path.Replace([char]'/', $separator)) }
    }
    if (!$specs.Count) { Stop-ArchiveOperation 'An archive with no entries cannot be repacked' }
    $specs.Sort([StringComparer]::Ordinal)
    $listing = [Path]::Combine([Path]::GetDirectoryName($Staged), 'files.lst')
    [File]::WriteAllLines($listing, $specs, $utf8)
    $options = $Profile.recursive_arguments
    if ((Get-ArchiveFamily $Profile) -eq 'zip') {
        $options += '-directories'
        if ($Password) { $Password = $Password * 2 }
    }
    $code = Invoke-ArchiveProcess $Executable ($options + @($Staged, "@$listing")) $Root $Password
    if ($code) { Stop-ArchiveOperation "Archive creation failed (code $code)" }
}

function New-VolumeLink([string]$Source, [string]$Destination) {
    [ArcTree.ArchiveIO]::PublishLink($Source, $Destination)
}

# Undo partial publication even on pipeline cancellation. A failed rollback must survive cleanup.
function Publish-ArchiveVolumes($Staged, $Target, $Transaction, [switch]$Overwrite) {
    $old = @(Get-ArchiveVolumes $Target -Repack)
    if ($old.Count -and !$Overwrite) { Stop-ArchiveOperation 'Result already exists; use --overwrite' }
    if ($IsWindows) {
        # Windows allows moving a read-only file but refuses to delete it after commit.
        foreach ($path in $old) {
            if ([File]::GetAttributes($path) -band [FileAttributes]::ReadOnly) {
                Stop-ArchiveOperation 'Cannot replace a read-only result volume' 105
            }
        }
    }
    $new = @(Get-ArchiveVolumes $Staged -Repack)
    if (!$new.Count) { Stop-ArchiveOperation 'No verified result volumes to publish' }
    $moved = [List[string]]::new()
    $published = [List[string]]::new()
    $committed = $false
    try {
        foreach ($path in $old) {
            $saved = [Path]::Combine($Transaction.Rollback, [Path]::GetFileName($path))
            [File]::Move($path, $saved)
            $moved.Add($path)
        }
        foreach ($path in $new) {
            $final = [Path]::Combine([Path]::GetDirectoryName($Target), [Path]::GetFileName($path))
            New-VolumeLink $path $final
            $published.Add($final)
        }
        $committed = $true
    } finally {
        if (!$committed) {
            $Transaction.Retain = $true
            try {
                foreach ($path in $published) { [File]::Delete($path) }
                $moved.Reverse()
                foreach ($path in $moved) {
                    [File]::Move([Path]::Combine($Transaction.Rollback, [Path]::GetFileName($path)), $path)
                }
                $Transaction.Retain = $false
            } catch {
                Stop-ArchiveOperation "Publication rollback failed; previous volumes are retained in `"$($Transaction.Rollback)`"" 106
            }
        }
    }
    return $published
}

function Resolve-RepackPassword($Path, $Value, [string]$Label) {
    if ($Path) {
        if ($null -ne $Value) { Stop-ArchiveOperation 'Choose only one password source for each archive' }
        return Read-ArchivePassword $Path
    }
    if ($null -eq $Value) { return }
    if ($Value -is [bool]) {
        if ([Console]::IsInputRedirected) {
            Stop-ArchiveOperation 'Hidden password input requires an interactive terminal. Use a password file instead'
        }
        try { $Value = Read-Host -Prompt "$Label password" -MaskInput }
        catch { Stop-ArchiveOperation 'Cannot read a hidden password. Use a password file instead' }
    }
    return ConvertTo-ArchivePassword $Value
}

# Stage a complete family, verify tree and content with independent reads, then publish.
# No backup state or source directories participate in this transaction.
function Invoke-ArcRePack(
    [string]$Source, [string]$Result, [string]$Config,
    [string]$InputPasswordFile, [string]$PasswordFile,
    [switch]$NoEncryption, [switch]$Overwrite, [switch]$Fips,
    $InputPassword, $Password
) {
    if ($NoEncryption -and ($PasswordFile -or $null -ne $Password -or $Fips)) {
        Stop-ArchiveOperation '--no-encryption cannot be combined with --password, --password-file or --fips'
    }
    $Source = Get-NominalArchive (Resolve-ArchivePath $Source)
    $target = Resolve-ArchivePath $Result
    $sourceFamily = [Path]::GetExtension($Source).TrimStart('.').ToLowerInvariant()
    $family = [Path]::GetExtension($target).TrimStart('.').ToLowerInvariant()
    if ($sourceFamily -notin 'zip','rar','7z' -or $family -notin 'zip','rar','7z' -or
        !$pathComparer.Equals((Get-NominalArchive $target), $target)) {
        Stop-ArchiveOperation 'Source and result must be ZIP, RAR or 7z; result must use the nominal extension'
    }
    $parent = [Path]::GetDirectoryName($target)
    $sourceFiles = @(Get-ArchiveVolumes $Source -Repack)
    $null = Get-FirstArchiveVolume $Source $sourceFiles
    $old = @(Get-ArchiveVolumes $target -Repack)
    if ($old.Count -and !$Overwrite) { Stop-ArchiveOperation 'Result already exists; use --overwrite' }
    Assert-DistinctVolumes $sourceFiles $old @($InputPasswordFile, $PasswordFile)
    $profiles = Get-ArchiveProfiles $Config
    $profile = $profiles[$family]
    if (!$profile -or (Get-ArchiveFamily $profile) -ne $family -or $profile.extension -ne $family) {
        Stop-ArchiveOperation 'Result requires a native profile with the corresponding extension in ArcTree configuration'
    }
    Assert-ArchiveOptions $profile
    if (!$profile.recursive_arguments) { Stop-ArchiveOperation 'ArcRePack requires recursive_arguments for an exact UTF-8 file list' }
    $executable = Resolve-ArchiveExecutable $profile.executable
    $reader = Get-RepackReader $sourceFamily $profiles
    $verifier = Get-RepackReader $family $profiles
    $inputSecret = Resolve-RepackPassword $InputPasswordFile $InputPassword 'Source archive'
    $outputSecret = Resolve-RepackPassword $PasswordFile $Password 'New result archive'
    $lockPath = [Path]::Combine($parent, '.' + [Path]::GetFileName($target) + '.arcrepack.lock')
    $lock = [File]::Open($lockPath, 'CreateNew', 'Write', 'None')
    try {
        $transaction = @{ Retain = $false }
        $work = New-RepackWorkspace $parent
        try {
            $incoming, $data, $outgoing, $transaction.Rollback = foreach ($name in 'input','data','output','rollback') {
                [Directory]::CreateDirectory([Path]::Combine($work, $name)).FullName
            }
            Copy-InputVolumes $sourceFiles $incoming
            $copy = [Path]::Combine($incoming, [Path]::GetFileName($Source))
            $first = Get-FirstArchiveVolume $copy @(Get-ArchiveVolumes $copy -Repack)
            $manifest = Read-ArchiveManifest $reader $first $inputSecret
            if (!$outputSecret -and $manifest.Encrypted -and !$NoEncryption) { $outputSecret = $inputSecret }
            if ($outputSecret) { $profile = Get-EncryptedProfile $profile -Fips:$Fips }
            elseif ($Fips) { Stop-ArchiveOperation '--fips requires encrypted SecureZIP output' }

            [Console]::WriteLine('Extracting and checking input')
            $hashes = Expand-VerifiedTree $reader $first $manifest $inputSecret $data
            $staged = [Path]::Combine($outgoing, [Path]::GetFileName($target))
            [Console]::WriteLine('Creating and verifying result')
            Write-RepackedArchive $profile $executable $data $staged $outputSecret $manifest.Tree
            $first = Get-FirstArchiveVolume $staged @(Get-ArchiveVolumes $staged -Repack)
            Assert-ArchiveIntegrity $executable $family $first $outputSecret
            $resultManifest = Read-ArchiveManifest $verifier $first $outputSecret
            if ($resultManifest.Encrypted -ne [bool]$outputSecret) {
                Stop-ArchiveOperation 'Result encryption does not match the requested policy'
            }
            Assert-SameArchiveTree $manifest.Tree $resultManifest.Tree
            foreach ($entry in $resultManifest.Entries) {
                if (!$entry.Directory -and
                    (Read-ArchiveEntry $verifier $first $entry $outputSecret $work) -cne $hashes[$entry.Relative]) {
                    Stop-ArchiveOperation 'Result content differs from the input archive'
                }
            }
            Publish-ArchiveVolumes $staged $target $transaction -Overwrite:$Overwrite
        } finally {
            if (!$transaction.Retain) { [Directory]::Delete($work, $true) }
        }
    } finally {
        $lock.Dispose()
        [File]::Delete($lockPath)
    }
}

Export-ModuleMember -Function Invoke-ArcRePack
