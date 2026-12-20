#requires -Version 7.6
using namespace System.IO
using namespace System.Collections.Generic
using namespace ArcTree

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'ArchiveCommon.psm1') -Scope Local
Import-ArchiveHelper BackupCodec
$stateName = '.arctree-state.json'
$lockName = '.arctree-state.lock'
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$pathComparer = $IsWindows ? [StringComparer]::OrdinalIgnoreCase : [StringComparer]::Ordinal
$regexFlags = [Text.RegularExpressions.RegexOptions]::CultureInvariant
if ($IsWindows) { $regexFlags = $regexFlags -bor [Text.RegularExpressions.RegexOptions]::IgnoreCase }
. "$PSScriptRoot/BackupState.ps1"
. "$PSScriptRoot/BackupPlan.ps1"
. "$PSScriptRoot/BackupJobs.ps1"
. "$PSScriptRoot/BackupMaintenance.ps1"

function New-BackupDirectory([string]$Path) {
    if (Test-BackupMarker $Path) { throw "Working path already exists: $Path" }
    if ($IsWindows) { [void][Directory]::CreateDirectory($Path) }
    else { [void][Directory]::CreateDirectory($Path, [UnixFileMode]448) }
}

function Write-BackupLog($Context, [string]$Message) {
    [Console]::WriteLine($Message)
    if ($Context.Log) { $Context.Log.WriteLine($Message) }
}

function Write-Preview($Context, $Action, $Archive, $Source, $Detail) {
    $Context.Counts[$Action]++
    $from = $Source ? " <- `"$Source`"" : ''
    Write-BackupLog $Context "[$Action] `"$Archive`"$from; $Detail"
}

function Get-BackupScope($Source, $Context) {
    $key = $IsWindows ? $Source.ToLowerInvariant() : $Source
    return [BackupCodec]::Json(@($key, $Context.Profile.name, $Context.Slash), $true)
}

function Assert-EncryptionPolicy($Context, $Entries) {
    if ($Context.Secret -or $Context.AllowDecryption -or !$Entries) { return }
    foreach ($entry in $Entries.psbase.Values) {
        if ([string]$entry['settings'] -cmatch '^encrypted-v1:') {
            Stop-ArchiveOperation 'This source has encrypted archives: supply --password, --password-file or --no-encryption --rebuild'
        }
    }
}

function Get-RecordNames($Entry) {
    $Entry.archive
    if ($Entry['work_directories']) {
        foreach ($op in $Entry.work_directories.psbase.Values) { $op.archive }
    }
}

function Assert-BackupOwnership($State, $Scope, $Jobs) {
    # Get-BackupPlan already rejects collisions within this scope.
    if ($State.sources.get_Count() -eq 1 -and $State.sources.ContainsKey($Scope)) { return }

    $names = [HashSet[string]]::new($pathComparer)
    foreach ($job in $Jobs) { [void]$names.Add($job.Name) }
    foreach ($entry in $State.sources[$Scope].psbase.Values) {
        foreach ($name in (Get-RecordNames $entry)) { [void]$names.Add($name) }
    }
    foreach ($pair in $State.sources.GetEnumerator()) {
        if ($Scope.Equals($pair.Key)) { continue }
        foreach ($entry in $pair.Value.psbase.Values) {
            foreach ($name in (Get-RecordNames $entry)) {
                if ($names.Contains($name)) { Stop-ArchiveOperation 'Archive names collide with another incremental source or mode' 108 }
            }
        }
    }
}

function Get-ArchiverError($Profile, [int]$Code) {
    $message = $Profile.exit_codes[$Code] ?? "ErrorCode $Code - Unknown error"
    return "$($Profile.executable): $message"
}

function Invoke-NormalBackup($Context, $Jobs) {
    $highest = 0
    $nothing = $false
    foreach ($job in $Jobs) {
        if ($Context.DryRun) {
            $action = @(Get-ArchiveVolumes $job.Archive).Count ? 'UPDATE' : 'CREATE'
            Write-Preview $Context $action $job.Archive $job.Directory (Invoke-BackupJob $Context $job $job.Archive)
            continue
        }
        Write-BackupLog $Context "[:->] $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') `"$($job.Directory)`""
        $watch = [Diagnostics.Stopwatch]::StartNew()
        try { $code = Invoke-BackupJob $Context $job $job.Archive }
        catch {
            $code = $_.Exception.Data['ArcTreeExitCode'] ?? 107
            Write-BackupLog $Context "[:!$code] Failed to launch archiver: $($_.Exception.Message)"
            $highest = [Math]::Max($highest, $code)
            continue
        }
        $parts = @(Get-ArchiveVolumes $job.Archive)
        $detail = $parts.Count ? "`"$($parts[0])`"" : "Not Created: `"$($job.Archive)`""
        if ($parts.Count -gt 1) { $detail += " ($($parts.Count) archive parts)" }
        $marker = "[:=$code]"
        if (!$code -and !$parts.Count) { $code = 106 }
        if ($code) {
            if ($code -eq $Context.Profile.nothing_to_do_code) { $nothing = $true }
            else { $marker = "[:!$code]"; $highest = [Math]::Max($highest, [Math]::Abs($code)) }
            $detail = (Get-ArchiverError $Context.Profile $code) + ', ' + $detail
        }
        Write-BackupLog $Context "$marker $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') <$($watch.Elapsed.ToString('h\:mm\:ss\.fff'))> $detail"
    }
    if (!$Jobs.Count -and !$Context.DryRun) { Write-BackupLog $Context 'The archiver has never been launched.'; return 105 }
    if ($nothing) { Write-BackupLog $Context '[!<<] Finished with "Nothing to do" warnings' }
    return $highest
}

function Invoke-StagedJob($Context, $State, $Entries, $Job, $Previous, $Decision, $Fingerprint) {
    $identifier = '.arctree-work-' + [guid]::NewGuid().ToString('N')
    $staging = [Path]::Combine($Context.Destination, $identifier)
    New-BackupDirectory $staging
    $work = ($Previous['work_directories'] ?? @{}).Clone()
    $work[$identifier] = @{archive=$Job.Name}
    $pending = $Previous.Clone()
    $pending.archive = $Previous['archive'] ?? $Job.Name
    $pending.pending = $true
    $pending.work_directories = $work
    if ($Context.Secret) { $pending.settings = $Fingerprint }
    $Entries[$Job.Relative] = $pending
    # No child starts until both durable copies identify this operation.
    Save-BackupState $Context.Destination $State
    $update = $Decision.Action -eq 'UPDATE'
    $verb = $update ? 'Update' : 'Rebuild'
    $detail = $Job.Recursive ? "; whole subtree ($($Job.Files.psbase.Count) files)" : ''
    Write-BackupLog $Context "[:->] $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $($verb): `"$($Job.Directory)`"$detail"
    $rollback = [Path]::Combine($staging, 'previous')
    $staged = [Path]::Combine($staging, $Job.Name)
    $published = $false
    try {
        New-BackupDirectory $rollback
        if ($update) { [File]::Copy($Job.Archive, $staged) }
        $code = Invoke-BackupJob $Context $Job $staged
        if ($code) {
            Write-BackupLog $Context "[:!$code] $(Get-ArchiverError $Context.Profile $code); previous archive retained"
        } elseif (!@(Get-ArchiveVolumes $staged).Count) {
            $code = 106
            Write-BackupLog $Context "[:!106] No archive created: $staged"
        } else {
            if ($Context.Secret) {
                Write-BackupLog $Context 'Checking encrypted archive with the supplied password'
                Assert-EncryptedBackup $Context $staged
            }
            $after = Get-JobSnapshot $Context $Job
            if (!(Test-Snapshot $Job.Files $after)) {
                $code = 109
                Write-BackupLog $Context "[:!109] Source changed during archiving: $($Job.Directory); previous archive retained"
            } else {
                Publish-BackupJob $staged $Job.Archive $rollback $Context.Index
                $published = $true
                if (!$pathComparer.Equals($Job.Name, $pending.archive)) {
                    $old = [Path]::Combine($Context.Destination, $pending.archive)
                    foreach ($part in (Get-ArchiveVolumes $old -Index $Context.Index)) {
                        [File]::Delete($part)
                        Update-ArchiveIndex $Context.Index $part -Remove
                    }
                }
                $Entries[$Job.Relative] = @{
                    archive=$Job.Name; files=$after; settings=$Fingerprint
                    artifacts=[BackupCodec]::Single7zSnapshot($Job.Archive, $Context.Index) ??
                        (Get-ArchiveSnapshot $Job.Archive $Context.Index)
                    work_directories=$work
                }
                Save-BackupState $Context.Destination $State
            }
        }
        [Directory]::Delete($staging, $true)
        if ($published) {
            $work.Remove($identifier)
            Write-BackupLog $Context "[:=0] $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') `"$($Job.Archive)`""
        }
        return [Math]::Abs($code)
    } catch {
        $code = $_.Exception.Data['ArcTreeExitCode'] ?? 108
        Write-BackupLog $Context "[:!$code] $($_.Exception.Message); recovery files: `"$staging`""
        if ($published) { throw }
        return $code
    }
}

function Invoke-IncrementalBackup($Context, $Jobs, $State, $Scope) {
    $entries = $State.sources[$Scope]
    Assert-BackupOwnership $State $Scope $Jobs
    $active = [HashSet[string]]::new([StringComparer]::Ordinal)
    $activeNames = [HashSet[string]]::new($pathComparer)
    $fingerprints = @{}
    $highest = 0
    foreach ($job in $Jobs) {
        [void]$active.Add($job.Relative)
        [void]$activeNames.Add($job.Name)
        $previous = $entries[$job.Relative] ?? @{}
        $artifacts = [BackupCodec]::Single7zSnapshot($job.Archive, $Context.Index) ??
            (Get-ArchiveSnapshot $job.Archive $Context.Index)
        $fingerprints[$job.Recursive] ??= Get-JobFingerprints $Context $job.Recursive
        $fp = $fingerprints[$job.Recursive]
        $sameSettings = $fp.Accepted.Contains([string]$previous['settings'])
        $sameArchive = $artifacts.get_Count() -gt 0 -and
            [BackupCodec]::SnapshotsMatch($previous['artifacts'], $artifacts, $Context.Fft)
        if (!$Context.Rebuild -and !$previous['pending'] -and $sameSettings -and $sameArchive -and
            [BackupCodec]::SnapshotsMatch($previous['files'], $job.Files, $Context.Fft)) {
            if ($Context.DryRun) { Write-Preview $Context SKIP $job.Archive $job.Directory 'unchanged' }
            else {
                if ($previous.settings -cne $fp.Value) {
                    $previous.settings = $fp.Value
                    Save-BackupState $Context.Destination $State
                }
                Write-BackupLog $Context "[:==] $([DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss')) Unchanged: `"$($job.Directory)`""
            }
            continue
        }
        $decision = Get-ChangedJobDecision $Context $job $previous $artifacts -SameSettings $sameSettings -SameArchive $sameArchive
        if ($Context.DryRun) {
            $placeholder = [Path]::Combine($Context.Destination,'.arctree-work-' + '0' * 32,$job.Name)
            $command = Invoke-BackupJob $Context $job $placeholder
            $count = $job.Files.psbase.Count
            $detail = "$count file" + ($count -eq 1 ? '' : 's')
            if ($job.Recursive) { $detail = "whole subtree ($detail)" }
            Write-Preview $Context $decision.Action $job.Archive $job.Directory "$detail; $($decision.Reason); $command"
            if ($previous['archive'] -and !$job.Name.Equals($previous.archive)) {
                $old = [Path]::Combine($Context.Destination, $previous.archive)
                if (@(Get-ArchiveVolumes $old -Index $Context.Index).Count) { Write-Preview $Context REMOVE $old $null 'after successful replacement' }
            }
        } else {
            $code = Invoke-StagedJob $Context $State $entries $job $previous $decision $fp.Value
            $highest = [Math]::Max($highest, $code)
        }
    }
    if ($highest) { return $highest }
    # Only a complete, strictly identical second scan can authorize removal, even with --fft.
    $final = @(Get-BackupPlan $Context)
    $same = $final.Count -eq $Jobs.Count
    for ($i = 0; $same -and $i -lt $Jobs.Count; $i++) {
        $same = $final[$i].Directory.Equals($Jobs[$i].Directory) -and
            [BackupCodec]::SnapshotsMatch($Jobs[$i].Files, $final[$i].Files, $false)
    }
    if (!$same) { Write-BackupLog $Context '[:!109] Source tree changed during backup; obsolete archives retained'; return 109 }
    foreach ($relative in @($entries.psbase.Keys)) {
        if ($active.Contains($relative)) { continue }
        $entry = $entries[$relative]
        $old = [Path]::Combine($Context.Destination, $entry.archive)
        # A case-only rename can retire the old relative key while reusing the same Windows file.
        $parts = @()
        if (!$activeNames.Contains($entry.archive)) { $parts = @(Get-ArchiveVolumes $old -Index $Context.Index) }
        $remaining = @{}
        foreach ($pair in ($entry['work_directories'] ?? @{}).GetEnumerator()) {
            if (Test-BackupMarker ([Path]::Combine($Context.Destination, $pair.Key))) { $remaining[$pair.Key] = $pair.Value }
        }
        if ($Context.DryRun) {
            $detail = $parts.Count ? 'obsolete archive; after successful backup' : 'obsolete state record; no archive files'
            if ($remaining.Count) { $detail += '; retain PENDING state until associated working directories are cleaned' }
            Write-Preview $Context REMOVE $old $null $detail
            continue
        }
        foreach ($part in $parts) {
            [File]::Delete($part)
            Update-ArchiveIndex $Context.Index $part -Remove
        }
        if ($remaining.Count) { $entry.pending=$true; $entry.work_directories=$remaining }
        else { $entries.Remove($relative) }
        Save-BackupState $Context.Destination $State
        Write-BackupLog $Context "[:--] Removed obsolete archive: `"$old`""
    }
    return 0
}

function Invoke-SourceBackup($Context) {
    $destination = $Context.Destination
    $mode = $Context.Incremental ? 'incremental' : 'normal'
    $profile = $Context.Profile
    if ($Context.Incremental) {
        $snapshot = Read-BackupState $destination $Context.CheckedCopy
        # The working state is mutable. A later source must never recover an
        # edited object by matching bytes from before this session.
        $Context.CheckedCopy.Clear()
        $state = $snapshot.State
        $scope = Get-BackupScope $Context.Source $Context
        $state.sources[$scope] ??= [hashtable]::new([StringComparer]::Ordinal)
        $entries = $state.sources[$scope]
        Assert-EncryptionPolicy $Context $entries
        $Context.Index = New-ArchiveIndex $destination
        if ($Context.Secret -and !$Context.Rebuild -and !$Context.DryRun) {
            foreach ($entry in $entries.psbase.Values) {
                if ([string]$entry['settings'] -cmatch '^encrypted-v1:') {
                    Assert-EncryptedBackup $Context ([Path]::Combine($destination, $entry.archive)) -HeadersOnly -Index $Context.Index
                }
            }
        }
        foreach ($issue in $snapshot.Issues) { [Console]::Error.WriteLine("Warning $issue") }
        if ($snapshot.Issues.Count -and !$Context.DryRun) { Save-BackupState $destination $state }
    }
    $Context.Counts = [ordered]@{CREATE=0;UPDATE=0;REBUILD=0;SKIP=0;REMOVE=0}
    $Context.Log = $null
    if (!$Context.DryRun) {
        $tag = $Context.Incremental ? 'Incremental' : ($profile.extension.Substring(0,1).ToUpperInvariant() + $profile.extension.Substring(1).ToLowerInvariant())
        $logPath = [Path]::Combine($destination, "$($Context.Label)_$(Get-Date -Format yyyy-MM-dd_HH-mm-ss)_$($tag)Tree.Log")
        $Context.Log = [StreamWriter]::new($logPath, $false, $utf8)
        $Context.Log.AutoFlush = $true
    }
    try {
        if ($Context.DryRun) {
            Write-BackupLog $Context "ArcTree backup dry run ($mode): `"$($Context.Source)`" -> `"$destination`""
            if ($Context.Incremental) { Write-BackupLog $Context 'REMOVE actions depend on successful backup and a final source-tree check.' }
        } elseif (!$Context.Incremental) {
            Write-BackupLog $Context "Top Source folder: $($Context.Source)`nArc Store folder: $destination`nLog File name: $logPath"
        }
        if ($Context.Secret) { Write-BackupLog $Context 'Encryption: contents and internal names' }
        Write-BackupLog $Context "[:>>] $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ArcTree.ps1 $($Context.Invocation)"
        if ($Context.GroupSize) { Write-BackupLog $Context "Grouping: subtree size < $($Context.GroupSize) bytes, depth > $($Context.GroupDepth) (root = 0)" }
        $jobs = @(Get-BackupPlan $Context -LogSkips)
        if ($Context.Incremental) { $code = Invoke-IncrementalBackup $Context $jobs $state $scope }
        else { $code = Invoke-NormalBackup $Context $jobs }
        if ($Context.DryRun) {
            $summary = ($Context.Counts.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ', '
            Write-BackupLog $Context "Dry run: $summary; RC=$code"
        } else {
            $marker = $code ? '[!<<]' : '[:<<]'
            Write-BackupLog $Context "$marker $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') Finished [RC=$code]"
        }
        return $code
    } finally { if ($Context.Log) { $Context.Log.Dispose() } }
}

function Invoke-TreeBackup($Options, $Destination) {
    if ($Options['no-encryption'] -and !$Options['rebuild']) { Stop-ArchiveOperation '--no-encryption requires --rebuild' }
    if ($Options.Contains('group-depth') -and ($Options['group-depth'] -lt 0 -or !$Options['group-size'])) {
        Stop-ArchiveOperation '--group-depth must be non-negative and requires --group-size'
    }
    $profile = (Get-ArchiveProfiles $Options['config'])[$Options['archiver'] ?? 'rar']
    if (!$profile) { Stop-ArchiveOperation 'Unknown archiver' }
    Assert-ArchiveLeaf ('source.' + $profile.extension)
    $sources = @(Get-BackupSources $Options.Source)
    $labels = [HashSet[string]]::new($pathComparer)
    foreach ($source in $sources) {
        $relative = [Path]::GetRelativePath($source, $Destination)
        if (![Path]::IsPathRooted($relative) -and $relative -notmatch '^\.\.(?:[\\/]|$)') {
            Stop-ArchiveOperation 'The destination folder must be outside the source tree'
        }
        if (!$labels.Add((Get-SourceLabel $source))) { Stop-ArchiveOperation 'Source folders would create colliding archive names' }
    }
    $incremental = $Options['incremental'] -or $Options['group-size'] -or $Options['fft'] -or $Options['verify-content'] -or
        $Options['rebuild'] -or $Options['password-file'] -or $Options.ContainsKey('password') -or $profile.backend -eq 'tar.zst'
    Assert-BackupDestination $Destination $incremental
    Assert-ArchiveOptions $profile
    $secret = $null
    if ($Options.ContainsKey('password')) {
        $profile = Get-EncryptedProfile $profile -Fips:([bool]$Options['fips'])
        $secret = Resolve-ArchivePassword $null $Options['password'] 'Backup'
    } elseif ($Options['password-file']) {
        $profile = Get-EncryptedProfile $profile -Fips:([bool]$Options['fips'])
        $pass = Resolve-ArchivePath $Options['password-file']
        $secret = Read-ArchivePassword $pass ($sources + @($Destination))
        $resolved = [BackupCodec]::Resolve($pass)
        foreach ($root in ($sources + @($Destination))) {
            $relative = [Path]::GetRelativePath($root, $resolved)
            if (![Path]::IsPathRooted($relative) -and $relative -notmatch '^\.\.(?:[\\/]|$)') {
                Stop-ArchiveOperation 'The password file must be outside the source and destination'
            }
        }
    } elseif ($Options['fips']) { Stop-ArchiveOperation '--fips requires a password and SecureZIP' }
    if ($Options['group-size'] -and $null -eq $profile.recursive_arguments) { Stop-ArchiveOperation '--group-size requires recursive_arguments' }
    if ($Options.Contains('store-only')) {
        if ([string]::IsNullOrWhiteSpace($Options['store-only'])) { Stop-ArchiveOperation '--store-only requires a non-empty list' }
        if (!$profile.store_only) { [Console]::Error.WriteLine('Warning: archiver does not support --store-only; option ignored.') }
        else {
            $option = $profile.store_only + $Options['store-only']
            $profile.arguments += $option
            if ($null -ne $profile.recursive_arguments) { $profile.recursive_arguments += $option }
        }
    }
    $context = @{
        Profile=$profile; Secret=$secret; Family=Get-ArchiveFamily $profile; Destination=$Destination
        Incremental=$incremental; Rebuild=[bool]$Options['rebuild']; Hashes=[bool]$Options['verify-content']
        AllowDecryption=[bool]$Options['no-encryption']; Fft=[bool]$Options['fft']; DryRun=[bool]$Options['dry-run']
        Slash=!$Options['square']; GroupSize=$Options['group-size'] ?? 0L; GroupDepth=$Options['group-depth'] ?? 0
        Invocation=$Options.Invocation; Mask=$null
    }
    if ($profile.file_mask -notin '*','*.*') {
        $context.Mask = New-FileMask $profile.file_mask
    }
    if ($incremental) {
        $context.CheckedCopy = @{}
        $saved = (Read-BackupState $Destination $context.CheckedCopy).State
    }
    $common = @(Read-IgnoreRules $Options['exclude-from'])
    $rules = [hashtable]::new($pathComparer)
    foreach ($source in $sources) {
        if ($incremental) { Assert-EncryptionPolicy $context $saved.sources[(Get-BackupScope $source $context)] }
        $rules[$source] = @(Read-IgnoreRules ([Path]::Combine($source, '.arctreeignore')) -Optional) + $common
    }
    if ($profile.backend -eq 'tar.zst') {
        try {
            Import-ArchiveHelper TarZstd
            [TarZstd]::Initialize()
        } catch { Stop-ArchiveOperation "TAR+Zstandard requires libzstd: $($_.Exception.GetBaseException().Message)" 104 }
    } else {
        $context.Executable = [BackupCodec]::Resolve((Resolve-ArchiveExecutable $profile.executable))
        $context.ExecutableTime = ([BackupCodec]::Metadata($context.Executable)).mtime_ns
    }
    $highest = 0
    $number = 0
    foreach ($source in $sources) {
        $number++
        if ($sources.Count -gt 1) { [Console]::WriteLine("=== Source $number/$($sources.Count): $source ===") }
        $context.Source = $source
        $context.Parent = [Path]::GetDirectoryName($source) ?? $source
        $context.Label = Get-SourceLabel $source
        $context.Rules = $rules[$source]
        $code = Invoke-BackupSession $Destination $incremental $context.DryRun $false { Invoke-SourceBackup $context }
        $highest = [Math]::Max($highest, $code)
    }
    return $highest
}

# Dispatch CLI operations without importing the repacker or resolving archivers for maintenance.
function Invoke-ArcTree([hashtable]$Options) {
    if ($Options['export-config']) {
        if ($Options['dry-run'] -or $Options['password-file'] -or $Options.ContainsKey('password') -or
            $Options['no-encryption'] -or $Options['fips']) {
            Stop-ArchiveOperation '--export-config cannot be combined with --dry-run or encryption options'
        }
        $target = Resolve-ArchivePath $Options['export-config']
        try { [File]::Copy("$PSScriptRoot/defaults.json", $target) }
        catch { Stop-ArchiveOperation "Cannot export configuration to $target" }
        [Console]::WriteLine("Configuration exported to `"$target`"")
        return 0
    }
    $destination = Resolve-BackupDirectory $Options.Destination
    switch ($Options.Command) {
        'backup' { return Invoke-TreeBackup $Options $destination }
        'status' { return Invoke-BackupStatus $destination $Options }
        'rename-slash' {
            return Invoke-BackupSession $destination $true ([bool]$Options['dry-run']) ([bool]$Options['force']) {
                Invoke-SlashMigration $destination ([bool]$Options['dry-run'])
            }
        }
        'cleanup' {
            return Invoke-BackupSession $destination $true ([bool]$Options['dry-run']) ([bool]$Options['force']) {
                Invoke-ArchiveCleanup $destination ([bool]$Options['dry-run'])
            }
        }
    }
}
Export-ModuleMember -Function Invoke-ArcTree
