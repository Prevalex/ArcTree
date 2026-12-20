#requires -Version 7.6
using namespace System.IO
using namespace System.Collections.Generic

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/ArchiveTypes.ps1"
Import-ArchiveHelper ArchiveIO
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$pathComparer = $IsWindows ? [StringComparer]::OrdinalIgnoreCase : [StringComparer]::Ordinal

function Stop-ArchiveOperation([string]$Message, [int]$Code = 101) {
    $exception = [Exception]::new($Message)
    $exception.Data['ArcTreeExitCode'] = $Code
    throw $exception
}

function Resolve-ArchivePath([string]$Path) {
    # Set-Location does not change the working directory used by System.IO.
    return [Path]::GetFullPath($Path, $PWD.ProviderPath)
}

function ConvertTo-ArchiveProfile($Name, $Values, $VolumeSize) {
    if (!$Name -or $Values -isnot [Collections.IDictionary]) { throw 'Invalid profile' }
    $backend = $Values.Contains('backend') ? $Values['backend'] : 'command'
    if ($backend -isnot [string] -or $backend -cnotin 'command','tar.zst') { throw 'Invalid backend' }
    $profile = @{
        name = $Name; backend = $backend; threads = -1L; compression_level = 12L
        nothing_to_do_code = $null; store_only = $null; recursive_arguments = $null
    }
    if ($backend -eq 'tar.zst') {
        $profile.executable = 'TAR+Zstandard'
        $profile.file_mask = '*'
        $profile.arguments = @()
        $profile.recursive_arguments = @()
        $profile.exit_codes = @{}
    }
    foreach ($key in $Values.psbase.Keys) {
        if ($key -cin 'arguments','recursive_arguments','file_mask','executable','extension','exit_codes',
                     'compression_level','threads','nothing_to_do_code','store_only') {
            $profile[$key] = $Values[$key]
        }
    }
    foreach ($key in 'executable','extension','file_mask') {
        if ($profile[$key] -isnot [string] -or !$profile[$key]) { throw 'Missing profile field' }
    }
    $profile.extension = $profile.extension -creplace '^\.',''
    if ($profile.compression_level -isnot [long] -or
        $profile.compression_level -lt 1 -or $profile.compression_level -gt 22 -or
        $profile.threads -isnot [long] -or $profile.threads -lt -1 -or
        ($null -ne $profile.nothing_to_do_code -and $profile.nothing_to_do_code -isnot [long]) -or
        ($null -ne $profile.store_only -and ($profile.store_only -isnot [string] -or !$profile.store_only.Trim()))) {
        throw 'Invalid profile settings'
    }
    foreach ($key in 'arguments','recursive_arguments') {
        $items = $profile[$key]
        if ($key -eq 'recursive_arguments' -and $backend -eq 'command') {
            if ($null -eq $items) { continue }
            if (!$items.Count) { throw 'Empty file list arguments' }
        }
        if ($items -isnot [array] -or ($backend -eq 'tar.zst' -and ($items.Count -or $profile.store_only))) {
            throw 'Invalid command arguments'
        }
        $profile[$key] = [string[]]@(
            foreach ($item in $items) {
                if ($item -isnot [string]) { throw 'Invalid argument' }
                $item -creplace '\{\{|\}\}|\{volume_size_bytes\}|[{}]', {
                    switch ($_.Value) {
                        '{{' { '{' }
                        '}}' { '}' }
                        '{volume_size_bytes}' { [string]$VolumeSize }
                        default { throw 'Invalid argument placeholder' }
                    }
                }
            }
        )
    }
    if ($profile['exit_codes'] -isnot [Collections.IDictionary]) { throw 'Missing exit codes' }
    $codes = @{}
    foreach ($key in $profile.exit_codes.psbase.Keys) {
        $codes[[int]::Parse($key)] = [string]$profile.exit_codes[$key]
    }
    $profile.exit_codes = $codes
    return $profile
}

# Use the checkout config only in a source tree. An absent explicit file selects packaged defaults.
function Get-ArchiveProfiles([string]$Config) {
    $checkout = [Path]::GetFullPath("$PSScriptRoot/../..")
    $path = "$PSScriptRoot/../ArcTree.json"
    if ($Config) {
        $path = Resolve-ArchivePath $Config
    } elseif ([File]::Exists("$checkout/pyproject.toml") -and [File]::Exists("$checkout/src/arctree/archive_common.py")) {
        $path = "$checkout/ArcTree.json"
    }
    try {
        try {
            $bytes = [File]::ReadAllBytes($path)
        } catch [FileNotFoundException], [DirectoryNotFoundException] {
            $bytes = [File]::ReadAllBytes("$PSScriptRoot/defaults.json")
        }
        $json = $utf8.GetString($bytes)
        [Text.Json.JsonDocument]::Parse($json).Dispose()
        $raw = ConvertFrom-Json -InputObject $json -AsHashtable -DateKind String -NoEnumerate
        $size = $raw['volume_size_bytes']
        $profiles = $raw['archivers']
        if ($size -isnot [long] -or $size -le 0 -or $profiles -isnot [Collections.IDictionary] -or !$profiles.psbase.Count) {
            throw 'Invalid configuration'
        }
        $result = [hashtable]::new([StringComparer]::Ordinal)
        foreach ($name in $profiles.psbase.Keys) {
            $result[$name] = ConvertTo-ArchiveProfile $name $profiles[$name] $size
        }
        return $result
    } catch {
        Stop-ArchiveOperation 'Cannot read ArcTree configuration or invalid archiver profile'
    }
}

function Get-ArchiveFamily($Profile) {
    if ($Profile.backend -ne 'command') { return }
    switch ([Path]::GetFileNameWithoutExtension($Profile.executable.Replace('\','/'))) {
        'rar'    { 'rar' }
        '7z'     { '7z' }
        '7zz'    { '7z' }
        'pkzipc' { 'zip' }
    }
}

function Assert-ArchiveOptions($Profile) {
    $pattern = switch (Get-ArchiveFamily $Profile) {
        'rar' { '^-(?:hp|p)' }
        '7z'  { '^-(?:p|mhe)' }
        'zip' { '^-(?:pass|crypt|cd(?:=|$)|fips|recipient|sfx)' }
    }
    if ($pattern -and (($Profile.arguments + $Profile.recursive_arguments) -match $pattern)) {
        Stop-ArchiveOperation 'Use --password or --password-file and optional --fips for encryption'
    }
}

# Return bytes separately so a profile can never serialize the secret or place it in argv.
function Read-ArchivePassword([string]$Path, [string[]]$ExcludedRoots = @()) {
    try {
        $absolute = Resolve-ArchivePath $Path
        $file = [File]::OpenRead($absolute)
        try {
            $bytes = [byte[]]::new(4097)
            $length = $file.ReadAtLeast($bytes, $bytes.Length, $false)
        } finally { $file.Dispose() }
        if ($length -gt 4096) { throw 'Length' }
        $secret = $utf8.GetString($bytes, 0, $length) -creplace '^\uFEFF','' -creplace '(?:\r\n|\n|\r)\z',''
    } catch {
        Stop-ArchiveOperation 'Cannot read password file: use UTF-8 with one passphrase of 8 to 127 characters, without control characters'
    }
    foreach ($root in $ExcludedRoots) {
        $relative = [Path]::GetRelativePath($root, $absolute)
        if (![Path]::IsPathRooted($relative) -and $relative -notmatch '^\.\.([\\/]|$)') {
            Stop-ArchiveOperation 'The password file must be outside every source and the archive destination'
        }
    }
    return ConvertTo-ArchivePassword $secret
}

function Resolve-ArchivePassword($Path, $Value, [string]$Label) {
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

function ConvertTo-ArchivePassword([string]$Secret) {
    $characters = $Secret -creplace '[\uD800-\uDBFF][\uDC00-\uDFFF]','x'
    if ($characters.Length -lt 8 -or $Secret.Length -gt 127 -or $characters -cmatch '[\x00-\x1f\x7f\uD800-\uDFFF]') {
        Stop-ArchiveOperation 'Use a passphrase of 8 to 127 characters without control characters'
    }
    if ($Secret -cmatch '[^\x00-\x7f]' -and ![ArcTree.ArchiveIO]::SupportsUtf8Input) {
        Stop-ArchiveOperation 'Non-ASCII passwords require UTF-8 Windows system code pages; use an ASCII passphrase'
    }
    return ,$utf8.GetBytes("$Secret`n")
}

function Get-EncryptedProfile($Profile, [switch]$Fips) {
    Assert-ArchiveOptions $Profile
    $family = Get-ArchiveFamily $Profile
    if (!$family -or $Profile.extension -ne $family) {
        Stop-ArchiveOperation 'Encrypted profiles must use the native .rar, .7z or .zip extension'
    }
    if ($Fips -and $family -ne 'zip') { Stop-ArchiveOperation '--fips requires encrypted SecureZIP output' }
    $remove = '(?!)'
    $options = switch ($family) {
        'rar' { $remove = '^-ma\d+$'; '-ma5','-hp' }
        '7z'  { $remove = '^-(t|scc)'; '-t7z','-p','-mhe=on','-sccUTF-8' }
        'zip' { '-passphrase','-cryptalgorithm=AES,256','-cd=encrypt'; if ($Fips) { '-FIPSMode=enabled' } }
    }
    $copy = $Profile.Clone()
    foreach ($key in 'arguments','recursive_arguments') {
        if ($null -ne $Profile[$key]) { $copy[$key] = [string[]](($Profile[$key] -notmatch $remove) + $options) }
    }
    return $copy
}

function Resolve-ArchiveExecutable([string]$Executable) {
    if ($Executable -match '^~[\\/]') { $Executable = [Path]::Combine($HOME, $Executable.Substring(2)) }
    $explicit = [Path]::GetFileName($Executable) -cne $Executable
    $names = @($Executable)
    if (!$IsWindows -and !$explicit) {
        if ($Executable -ceq 'Rar') { $names += 'rar' }
        if ($Executable -ceq '7z') { $names += '7zz' }
    }
    foreach ($name in $names) {
        $candidate = Resolve-ArchivePath $name
        if ([File]::Exists($candidate)) { return $candidate }
        if ($IsWindows -and !$name.EndsWith('.exe') -and [File]::Exists("$candidate.exe")) { return "$candidate.exe" }
    }
    if (!$explicit) {
        foreach ($name in $names) {
            $found = Get-Command -Name ([WildcardPattern]::Escape($name)) -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($found) { return $found.Source }
        }
    }
    Stop-ArchiveOperation 'Archiver executable not found in the working directory or PATH' 104
}

# Match subprocess.list2cmdline, including escaped quotes, final backslashes and the terminating NUL.
function Get-WindowsCommandLength([string[]]$Command) {
    $length = $Command.Count
    foreach ($item in $Command) {
        $length += $item.Length
        if (!$item -or $item -cmatch '[ \t]') {
            $length += 2 + [regex]::Match($item, '\\+\z').Length
        }
        foreach ($match in [regex]::Matches($item, '\\*"')) { $length += $match.Length }
    }
    return $length
}

# Drain both pipes concurrently. Never mix native diagnostics with binary stdout or log prompts.
function Invoke-ArchiveProcess(
    [string]$Executable, [string[]]$Arguments, [string]$Directory,
    [byte[]]$Password, [Stream]$Stdout = [Stream]::Null
) {
    if ($IsWindows) {
        $length = Get-WindowsCommandLength (@($Executable) + $Arguments)
        if ($length -gt 32767) {
            Stop-ArchiveOperation "Windows command line is too long: $length UTF-16 units including NUL; limit is 32767" 107
        }
    }
    $process = [Diagnostics.Process]::new()
    $info = $process.StartInfo
    $info.FileName = $Executable
    $info.WorkingDirectory = $Directory
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $info.StandardInputEncoding = $utf8
    foreach ($argument in $Arguments) { $info.ArgumentList.Add($argument) }
    $started = $false
    try {
        try { $started = $process.Start() }
        catch [ComponentModel.Win32Exception] {
            if ($IsWindows -and $_.Exception.NativeErrorCode -eq 206) {
                Stop-ArchiveOperation 'Windows command line is too long; use a UTF-8 file list or shorter paths' 107
            }
            throw
        }
        $outTask = $process.StandardOutput.BaseStream.CopyToAsync($Stdout)
        $errTask = $process.StandardError.BaseStream.CopyToAsync([Stream]::Null)
        try {
            if ($Password) { $process.StandardInput.BaseStream.Write($Password, 0, $Password.Length) }
        } catch [IOException] {
            # Some readers close stdin immediately for unencrypted inputs.
        } finally { $process.StandardInput.Close() }
        while (!$process.WaitForExit(100)) {
            if ($outTask.IsFaulted) { $outTask.GetAwaiter().GetResult() }
            if ($errTask.IsFaulted) { $errTask.GetAwaiter().GetResult() }
        }
        $outTask.Wait()
        $errTask.Wait()
        return $process.ExitCode
    } finally {
        try {
            if ($started -and !$process.HasExited) {
                $process.Kill()
                $process.WaitForExit()
            }
        } finally { $process.Dispose() }
    }
}

function Assert-ArchiveIntegrity([string]$Executable, [string]$Family, [string]$Archive, [byte[]]$Password, [switch]$HeadersOnly) {
    $arguments = switch ($Family) {
        'rar' { ($HeadersOnly ? 'lb' : 't'), ($Password ? '-p' : '-p-'), $Archive }
        '7z'  { ($HeadersOnly ? 'l' : 't'), '-sccUTF-8', $Archive }
        'zip' { ($HeadersOnly ? '-view' : '-test'); if ($Password) { '-passphrase' }; $Archive }
        default { Stop-ArchiveOperation 'Unsupported archive format' }
    }
    $code = Invoke-ArchiveProcess $Executable $arguments ([Path]::GetDirectoryName($Archive)) $Password
    if ($code) { Stop-ArchiveOperation 'Archive integrity test failed' 106 }
}

function Get-ArchiveVolumes([string]$Nominal, [switch]$Repack, $Index) {
    $stem = [Path]::GetFileNameWithoutExtension($Nominal)
    $base = [regex]::Escape($stem)
    $extension = [Path]::GetExtension($Nominal)
    $pattern = [regex]::Escape([Path]::GetFileName($Nominal)) + '(?:\.\d+)?'
    if ($extension -ieq '.rar') {
        $pattern += "|$base\.part\d+\.rar"
        if ($Repack) { $pattern += "|$base\.[rR]\d+" }
    } elseif ($extension -ieq '.zip') { $pattern += "|$base\.z\d+" }
    $options = [Text.RegularExpressions.RegexOptions]::CultureInvariant
    if ($IsWindows) { $options = $options -bor [Text.RegularExpressions.RegexOptions]::IgnoreCase }
    $match = [regex]::new("\A(?:$pattern)\z", $options)
    $paths = [List[string]]::new()
    if ($null -ne $Index) { $candidates = $Index[$stem] }
    else { $candidates = [Directory]::EnumerateFileSystemEntries([Path]::GetDirectoryName($Nominal)) }
    foreach ($path in $candidates) {
        if (!$match.IsMatch([Path]::GetFileName($path))) { continue }
        if ($Repack -and ([File]::GetAttributes($path) -band ([FileAttributes]::ReparsePoint -bor [FileAttributes]::Directory))) {
            Stop-ArchiveOperation 'Archive volumes must be regular files, without links or reparse points'
        }
        if ($Repack -and $IsLinux) {
            $mode = & /usr/bin/stat -c '%f' -- $path 2>$null
            if ($LASTEXITCODE -or ([Convert]::ToInt32($mode, 16) -band 0xf000) -ne 0x8000) {
                Stop-ArchiveOperation 'Archive volumes must be regular files'
            }
        }
        if ([File]::Exists($path)) { $paths.Add($path) }
    }
    $paths.Sort($pathComparer)
    return $paths
}

Export-ModuleMember -Function Stop-ArchiveOperation, Resolve-ArchivePath, Get-ArchiveProfiles, Get-ArchiveFamily,
    Assert-ArchiveOptions, Read-ArchivePassword, Resolve-ArchivePassword, ConvertTo-ArchivePassword, Get-EncryptedProfile, Resolve-ArchiveExecutable,
    Get-WindowsCommandLength, Invoke-ArchiveProcess, Assert-ArchiveIntegrity, Get-ArchiveVolumes, Import-ArchiveHelper
