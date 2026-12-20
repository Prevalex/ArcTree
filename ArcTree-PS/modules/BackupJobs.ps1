using namespace System.IO
using namespace System.Collections.Generic
using namespace ArcTree

function Get-CompatibleSettings($Settings, $Family) {
    $result = $Settings.Clone()
    if ($Settings['backend'] -eq 'tar.zst') {
        foreach ($field in 'compression_level','threads','executable_path','executable_mtime_ns') { $result.Remove($field) }
    }
    $pattern = switch ($Family) {
        'pkzipc' { 'level=[0-9]|max|deflate(?:64)?|silent=.+' }
        'rar' { 'm[0-5]|md\d+[kmg]?|mt\d+|ma5|ht[bc]|os|ts[mcap]?[+\-1]?|id[cdnpq]+|r-|scfl' }
        '7z' { 'mx=?[0-9]|m0=(?:lzma2?|copy|ppmd|bzip2)|md=?\d+[bkmg]?|mfb=?\d+|ms=(?:on|off|\d+[bkmg]?)|mqs=(?:on|off)|mmt=(?:on|off|\d+)|mt[ca]=(?:on|off)|snl|sccutf-8|bb[0-3]|bs[oep][0-2]|r-|scsutf-8' }
    }
    if ($pattern) { $result.arguments = [string[]]@($Settings.arguments -notmatch "\A-(?:$pattern)\z") }
    $result.settings_policy = 'compression-independent-v1'
    $result.recursive = $Settings['recursive'] ?? $false
    return $result
}

# Only accept historical command hashes whose known path and selection policy still matches.
function Get-JobFingerprints($Context, [bool]$Recursive) {
    $profile = $Context.Profile
    $settings = $profile.Clone()
    foreach ($field in 'store_only','recursive_arguments') { $settings.Remove($field) }
    if ($profile.backend -eq 'command') {
        foreach ($field in 'backend','compression_level','threads') { $settings.Remove($field) }
        $settings.executable_path = $Context.Executable
        $settings.executable_mtime_ns = $Context.ExecutableTime
    }
    $settings.hashes = $Context.Hashes
    $effective = $settings.Clone()
    if ($null -ne $profile.recursive_arguments) {
        $effective.recursive = $Recursive
        if ($profile.backend -eq 'command') { $effective.arguments = $profile.recursive_arguments }
    }
    $family = [Path]::GetFileNameWithoutExtension($profile.executable.Replace('\','/')).ToLowerInvariant()
    $normalized = Get-CompatibleSettings $effective $family
    $prefix = $Context.Secret ? 'encrypted-v1:' : ''
    $hash = $prefix + [BackupCodec]::Digest($normalized, $true)
    $accepted = [HashSet[string]]::new([StringComparer]::Ordinal)
    [void]$accepted.Add($hash)
    [void]$accepted.Add($prefix + [BackupCodec]::Digest($effective, $true))
    $candidates = @($settings)
    $old = $null
    switch ($family) {
        'pkzipc' {
            $old = @('-add=update','-span=4294963200','-max','-deflate64','-silent=progress,banner','-UTF8','-path=current')
            $listed = $old
        }
        'rar' {
            $old = @('u','-m5','-v4294963200b')
            $listed = $old + @('-r-','-scfl')
            if ($profile.store_only -eq '-ms') {
                $suffix = @($effective.arguments -cmatch '^-ms')
                $old += $suffix
                $listed += $suffix
            }
        }
        '7z' {
            $old = @('u','-v4294963200b','-t7z','-r-','-mx9','-x!*\','-scsUTF-8')
            $listed = @('u','-v4294963200b','-t7z','-r-','-mx9','-scsUTF-8','-spf')
        }
    }
    if ($old) {
        $ordinary = $settings.Clone()
        $ordinary.arguments = $old
        $legacy = $settings.Clone()
        $legacy.arguments = $listed
        $legacy.recursive = $Recursive
        $candidates += $ordinary, $legacy
    }
    foreach ($candidate in $candidates) {
        if ([BackupCodec]::Digest((Get-CompatibleSettings $candidate $family), $true) -ceq $hash.Substring($prefix.Length)) {
            [void]$accepted.Add($prefix + [BackupCodec]::Digest($candidate, $true))
        }
    }
    return @{ Value=$hash; Accepted=$accepted }
}

# Only jobs that cannot be skipped need a file-by-file change summary.
function Get-ChangedJobDecision($Context, $Job, $Previous, $Artifacts, [bool]$SameSettings, [bool]$SameArchive) {
    $old = $Previous['files'] ?? @{}
    $added = $changed = $removed = 0
    $unsafeUpdate = $false
    foreach ($key in $old.psbase.Keys) { if (!$Job.Files.Contains($key)) { $removed++ } }
    foreach ($pair in $Job.Files.GetEnumerator()) {
        $before = $old[$pair.Key]
        if ($null -eq $before) { $added++ }
        elseif (!(Test-Metadata $before $pair.Value $Context.Fft)) {
            $changed++
            if ($pair.Value.mtime_ns -le $before.mtime_ns -or $before.size -eq $pair.Value.size) { $unsafeUpdate = $true }
        }
    }
    $reason = if ($Context.Rebuild) { 'forced rebuild' }
        elseif ($Previous['pending']) { 'unfinished previous update' }
        elseif (!$Artifacts.psbase.Count) { 'no archive files' }
        elseif (!$Previous.psbase.Count) { 'no saved state' }
        elseif (!$SameSettings) { 'settings changed' }
        elseif (!$SameArchive) { 'archive metadata changed' }
        elseif ($removed) { 'source files removed' }
        elseif ($Artifacts.psbase.Count -ne 1 -or !$Artifacts.Contains($Job.Name)) { 'split archive must be rebuilt' }
        elseif (!$Job.Name.Equals($Previous['archive'])) { 'archive name changed' }
        elseif ($Context.Secret) { 'encrypted archives are rebuilt when files change' }
        elseif ($Context.Profile.backend -eq 'tar.zst') { 'tar.zst archives cannot be updated' }
        elseif ($unsafeUpdate) { 'source files changed' }
    $action = !$Artifacts.psbase.Count ? 'CREATE' : ($reason ? 'REBUILD' : 'UPDATE')
    if (!$reason) { $reason = 'source files changed' }
    return @{ Action=$action; Reason="$reason; added=$added, changed=$changed, removed=$removed" }
}

function Get-FileSpecs($Context, $Job) {
    $separator = [Path]::DirectorySeparatorChar
    $prefix = [Path]::GetRelativePath($Context.Parent, $Job.Directory)
    if ($prefix -ne '.') { $prefix = ".$separator$prefix" }
    if (!$Job.Explicit) { return "$prefix$separator$($Context.Profile.file_mask)" }
    $names = [string[]]@($Job.Files.psbase.Keys)
    [array]::Sort($names, $pathComparer)
    foreach ($name in $names) { "$prefix$separator" + $name.Replace([char]'/', $separator) }
}

# Preview and execution use identical arguments. Placeholders match the actual staging path length.
function Invoke-BackupJob($Context, $Job, [string]$Archive) {
    $profile = $Context.Profile
    $specs = [string[]]@(Get-FileSpecs $Context $Job)
    if ($profile.backend -eq 'tar.zst') {
        $detail = "input=files, files=$($specs.Length), level=$($profile.compression_level), threads=$($profile.threads)"
        if ($Context.DryRun) { return $detail }
        Write-BackupLog $Context "[:=>] TAR+Zstandard: $detail"
        [TarZstd]::Write($Archive, $Context.Parent, $specs, $profile.compression_level, $profile.threads)
        return 0
    }
    $list = $Job.Explicit -and $null -ne $profile.recursive_arguments
    $mode = $list ? 'list-file' : ($Job.Explicit ? 'arguments' : 'mask')
    $folder = $null
    if ($list) {
        if ($specs -match '[\r\n]') { Stop-ArchiveOperation 'An external @file list cannot represent line breaks; use tar.zst' }
        $token = $Context.DryRun ? ('0' * 32) : [guid]::NewGuid().ToString('N')
        $folder = [Path]::Combine([Path]::GetDirectoryName($Archive), ".arctree-list-$token")
        $fileList = [Path]::Combine($folder, 'files.lst')
        $arguments = @($profile.recursive_arguments) + @($Archive, "@$fileList")
    } else { $arguments = @($profile.arguments) + @($Archive) + $specs }
    $command = @($Context.Executable) + $arguments
    $length = Get-WindowsCommandLength $command
    if ($IsWindows -and $length -gt 32767) { Stop-ArchiveOperation "Windows command line is too long: $length UTF-16 units including NUL; limit is 32767" 107 }
    $count = $Job.Explicit -or $Context.Incremental ? ", files=$($Job.Files.psbase.Count)" : ''
    $limit = $IsWindows ? '/32767' : ''
    $detail = "input=$mode$count, command_length=$length$limit UTF-16 units including NUL"
    if ($Context.DryRun) { return $detail }
    Write-BackupLog $Context "Command input: $detail"
    Write-BackupLog $Context ('[:=>] ' + (($command | ForEach-Object { $_ -match '\s' ? ('"' + $_ + '"') : $_ }) -join ' '))
    $secret = $Context.Secret
    if ($secret -and $Context.Family -eq 'zip') { $secret = $secret * 2 }
    if ($list) { New-BackupDirectory $folder }
    try {
        if ($list) { [File]::WriteAllLines($fileList, $specs, $utf8) }
        return Invoke-ArchiveProcess $Context.Executable $arguments $Context.Parent $secret
    } finally { if ($list) { [Directory]::Delete($folder, $true) } }
}

function Assert-EncryptedBackup($Context, $Archive, [switch]$HeadersOnly, $Index) {
    $paths = @(Get-ArchiveVolumes $Archive -Index $Index)
    if (!$paths.Count -and $HeadersOnly) { return }
    $first = [File]::Exists($Archive) ? $Archive : $paths[0]
    try { Assert-ArchiveIntegrity $Context.Executable $Context.Family $first $Context.Secret -HeadersOnly:$HeadersOnly }
    catch { Stop-ArchiveOperation 'Encrypted archive check failed; verify password and archive, use --rebuild to rotate the password' 108 }
}

function Publish-BackupJob($Staged, $Archive, $Rollback, $Index) {
    $saved = [List[string]]::new()
    $published = [List[string]]::new()
    $success = $false
    try {
        foreach ($old in (Get-ArchiveVolumes $Archive -Index $Index)) {
            Move-BackupFile $old ([Path]::Combine($Rollback,[Path]::GetFileName($old)))
            $saved.Add($old)
        }
        foreach ($part in (Get-ArchiveVolumes $Staged)) {
            $final = [Path]::Combine([Path]::GetDirectoryName($Archive),[Path]::GetFileName($part))
            Move-BackupFile $part $final
            $published.Add($final)
        }
        $success = $true
    } finally {
        if (!$success) {
            foreach ($path in $published) { [File]::Delete($path) }
            foreach ($path in $saved) { Move-BackupFile ([Path]::Combine($Rollback,[Path]::GetFileName($path))) $path }
        }
    }
    foreach ($path in $saved) { Update-ArchiveIndex $Index $path -Remove }
    foreach ($path in $published) { Update-ArchiveIndex $Index $path }
}
