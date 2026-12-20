using namespace System.IO
using namespace System.Collections.Generic
using namespace ArcTree

function Get-ArchiveFamilyName([string]$Name, $Extensions) {
    if ($Name -match '^(.+)\.\d+\z') {
        $prefix = $Matches[1]
        foreach ($ext in $Extensions) {
            if ($prefix.EndsWith(".$ext", [StringComparison]::OrdinalIgnoreCase)) { return $prefix }
        }
    }
    if ($Extensions.Contains('rar') -and [regex]::IsMatch($Name,'^.+\.part\d+\.rar\z',$regexFlags)) {
        return $Name -replace '\.part\d+\.rar\z','.rar'
    }
    if ($Extensions.Contains('zip') -and [regex]::IsMatch($Name,'^.+\.z\d+\z',$regexFlags)) {
        return $Name -replace '\.z\d+\z','.zip'
    }
    foreach ($ext in $Extensions) {
        if ($Name.EndsWith(".$ext", [StringComparison]::OrdinalIgnoreCase)) { return $Name }
    }
}

function Get-BackupRecords($State) {
    foreach ($scope in $State.sources.GetEnumerator()) {
        foreach ($item in $scope.Value.GetEnumerator()) {
            @{ Scope=$scope.Key; Relative=$item.Key; Entry=$item.Value; Names=@(Get-RecordNames $item.Value) }
        }
    }
}

# One destination inventory covers every source, naming style and profile, even after sources disappear.
function Invoke-BackupStatus($Destination, $Options) {
    $profiles = Get-ArchiveProfiles $Options['config']
    $extensions = [HashSet[string]]::new([string[]]@('zip','rar','7z','tar.zst'), [StringComparer]::OrdinalIgnoreCase)
    foreach ($profile in $profiles.psbase.Values) { [void]$extensions.Add($profile.extension) }
    $lock = [Path]::Combine($Destination,$lockName)
    $locked = Test-BackupMarker $lock
    $snapshot = Read-BackupState $Destination
    $records = [hashtable]::new($pathComparer)
    $owners = [hashtable]::new($pathComparer)
    $groups = [hashtable]::new($pathComparer)
    $conflicts = [HashSet[string]]::new($pathComparer)
    foreach ($record in (Get-BackupRecords $snapshot.State)) {
        $entry = $record.Entry
        $name = $entry.archive
        [void]$extensions.Add([Path]::GetExtension($name).TrimStart('.'))
        $records[$name] ??= [List[object]]::new()
        $records[$name].Add($entry)
        foreach ($part in (@($name) + @(($entry['artifacts'] ?? @{}).psbase.Keys))) {
            $owners[$part] ??= [HashSet[string]]::new($pathComparer)
            [void]$owners[$part].Add($name)
        }
        $groups[$name] ??= [hashtable]::new($pathComparer)
    }
    $paths = [Directory]::GetFileSystemEntries($Destination)
    [array]::Sort($paths, $pathComparer)
    foreach ($path in $paths) {
        $leaf = [Path]::GetFileName($path)
        if ($leaf -in $stateName,"$stateName.bak",$lockName -or [Directory]::Exists($path)) { continue }
        if (!$owners.Contains($leaf)) {
            $family = Get-ArchiveFamilyName $leaf $extensions
            if (!$family) { continue }
            $families = @($family)
        } else { $families = @($owners[$leaf]) }
        try { $meta = Get-FileMetadata $path $false; if ($null -eq $meta) { continue } }
        catch { $meta = $null }
        foreach ($family in $families) {
            if ($families.Count -gt 1) { [void]$conflicts.Add($family) }
            $groups[$family] ??= [hashtable]::new($pathComparer)
            $groups[$family][$leaf] = $meta
        }
    }
    $lines = [List[string]]::new()
    $lines.Add("ArcTree status: `"$Destination`"")
    $locked = $locked -or (Test-BackupMarker $lock)
    if ($locked) { $lines.Add('[LOCK_PRESENT] Backup may be running or interrupted; report can change') }
    foreach ($issue in $snapshot.Issues) { $lines.Add($issue) }
    $count = 0
    $names = [string[]]@($groups.psbase.Keys)
    [array]::Sort($names,$pathComparer)
    foreach ($name in $names) {
        $files = $groups[$name]
        $entries = $records[$name] ?? @()
        $issues = [ordered]@{}
        if (!$entries.Count) { $issues.UNTRACKED = 'No saved state record; ownership and contents are unverified' }
        if ($entries.Count -gt 1 -or $conflicts.Contains($name)) { $issues.CONFLICT = 'Archive files are claimed by more than one saved record' }
        $parts = [string[]]@($files.psbase.Keys)
        [array]::Sort($parts,$pathComparer)
        foreach ($part in $parts) {
            if ($null -eq $files[$part]) { $issues.UNREADABLE = "Cannot read archive metadata: $part" }
        }
        foreach ($entry in $entries) {
            if ($entry['pending']) { $issues.PENDING = 'The last update did not finish successfully' }
        }
        if ($entries.Count -and !$parts.Count) { $issues.MISSING = 'No archive files found' }
        elseif ($entries.Count -eq 1) {
            $expected = [hashtable]::new(($entries[0]['artifacts'] ?? @{}),$pathComparer)
            if (!$expected.psbase.Count) { $issues.UNVERIFIED = 'No saved archive metadata to compare' }
            else {
                $missing = @($expected.psbase.Keys | Where-Object { !$files.Contains($_) } | Sort-Object)
                $extra = @($parts | Where-Object { !$expected.Contains($_) })
                $changed = @($parts | Where-Object {
                    $expected.Contains($_) -and $null -ne $files[$_] -and !(Test-Metadata $expected[$_] $files[$_] ([bool]$Options['fft']))
                })
                if ($missing.Count) { $issues.MISSING = 'Missing recorded files: ' + ($missing -join ', ') }
                if ($extra.Count) { $issues.EXTRA = 'Unrecorded archive files: ' + ($extra -join ', ') }
                if ($changed.Count) { $issues.CHANGED = 'Size or modification time differs: ' + ($changed -join ', ') }
            }
        }
        if (!$issues.Count) { continue }
        $count++
        $lines.Add("[$($issues.Keys -join ', ')] `"$([Path]::Combine($Destination,$name))`"")
        foreach ($message in $issues.Values) { $lines.Add("  $message") }
        if ($parts.Count) { $lines.Add('  Files: ' + ($parts -join ', ')) }
    }
    $lines.Add("Problem archives: $count")
    if ($Options['report']) {
        $report = Resolve-ArchivePath ($Options['report'] -replace '^~(?=[\\/]|$)', $HOME)
        $leaf = [Path]::GetFileName($report)
        if ($leaf -in $stateName,"$stateName.bak",$lockName -or $owners.Contains($leaf) -or
            (Get-ArchiveFamilyName $leaf $extensions) -or
            ((Test-BackupMarker $report) -and ([File]::GetAttributes($report) -band [FileAttributes]::ReparsePoint))) {
            Stop-ArchiveOperation 'Report must not overwrite an archive or backup state'
        }
        # Atomic replacement also protects the contents behind a hard-linked report path.
        Write-StateCopy $report $utf8.GetBytes(($lines -join [Environment]::NewLine) + [Environment]::NewLine)
    }
    foreach ($line in $lines) { [Console]::WriteLine($line) }
    return [int]($count -or $locked -or $snapshot.Issues.Count)
}

function Assert-CleanupPath($Path, [bool]$Directory) {
    $attrs = [File]::GetAttributes($Path)
    if (($attrs -band [FileAttributes]::ReparsePoint) -or [bool]($attrs -band [FileAttributes]::Directory) -ne $Directory) {
        Stop-ArchiveOperation "Cleanup refuses a linked or unexpected path: $Path" 108
    }
}

function Get-CleanupSnapshot($Destination, $Names) {
    $result = [hashtable]::new($pathComparer)
    foreach ($path in [Directory]::EnumerateFileSystemEntries($Destination)) {
        $name = [Path]::GetFileName($path)
        foreach ($archive in $Names) {
            if (Test-VolumeName $archive $name) {
                Assert-CleanupPath $path $false
                $meta = Get-FileMetadata $path $false
                if ($null -eq $meta) { Stop-ArchiveOperation "Non-file archive: $path" 108 }
                $result[$name] = $meta
                break
            }
        }
    }
    return $result
}

function Get-WorkFiles($Root) {
    $stack = [Stack[string]]::new()
    $stack.Push($Root)
    while ($stack.Count) {
        foreach ($path in [Directory]::EnumerateFileSystemEntries($stack.Pop())) {
            $attrs = [File]::GetAttributes($path)
            if (($attrs -band [FileAttributes]::Directory) -and !($attrs -band [FileAttributes]::ReparsePoint)) { $stack.Push($path) }
            else { $path }
        }
    }
}

function Get-CleanupPlan($Destination, $State, $Quarantine) {
    $records = @(Get-BackupRecords $State)
    $owners = [hashtable]::new($pathComparer)
    $workOwners = [hashtable]::new($pathComparer)
    $actions = [List[object]]::new()
    $warnings = [List[string]]::new()
    foreach ($record in $records) {
        foreach ($name in $record.Names) {
            $owners[$name] ??= [HashSet[object]]::new()
            [void]$owners[$name].Add($record)
        }
        foreach ($name in ($record.Entry['work_directories'] ?? @{}).psbase.Keys) { $workOwners[$name]++ }
    }
    foreach ($record in $records) {
        $entry = $record.Entry
        $work = $entry['work_directories'] ?? @{}
        if (!$entry['pending'] -and !$work.psbase.Count) { continue }
        $conflict = $false
        foreach ($other in $owners.GetEnumerator()) {
            if ($other.Value.Count -eq 1 -and $other.Value.Contains($record)) { continue }
            foreach ($name in $record.Names) {
                if ((Test-VolumeName $name $other.Key) -or (Test-VolumeName $other.Key $name)) { $conflict = $true; break }
            }
            if ($conflict) { break }
        }
        foreach ($name in $work.psbase.Keys) { if ($workOwners[$name] -ne 1) { $conflict = $true } }
        if ($conflict) { $warnings.Add("Conflicting ownership; archive and state left unchanged: $($entry.archive)"); continue }
        $observed = Get-CleanupSnapshot $Destination $record.Names
        $expected = [hashtable]::new(($entry['artifacts'] ?? @{}), $pathComparer)
        $verified = $expected.psbase.Count -gt 0
        foreach ($pair in $expected.GetEnumerator()) {
            if (!(Test-Metadata $pair.Value $observed[$pair.Key] $false)) { $verified = $false; break }
        }
        $kind = if (!$entry['pending']) { 'WORK' } elseif ($verified) { 'KEEP' }
                elseif ($observed.psbase.Count) { 'QUARANTINE' } else { 'FORGET' }
        $moves = [List[object]]::new()
        $keep = [List[string]]::new()
        foreach ($name in $observed.psbase.Keys) {
            $path = [Path]::Combine($Destination,$name)
            if (!$entry['pending'] -or ($verified -and $expected.Contains($name))) { $keep.Add($path) }
            else { $moves.Add(@{from=$path; to=[Path]::Combine($Quarantine,'archives',$name)}) }
        }
        foreach ($name in $work.psbase.Keys) {
            $path = [Path]::Combine($Destination,$name)
            if (!(Test-BackupMarker $path)) { continue }
            Assert-CleanupPath $path $true
            $moves.Add(@{from=$path; to=[Path]::Combine($Quarantine,'work',$name)})
        }
        $actions.Add(@{ Record=$record; Keep=$keep; Data=@{
            scope=$record.Scope; relative=$record.Relative; archive=$entry.archive
            kind=$kind; observed=$observed; moves=$moves.ToArray()
        }})
    }
    foreach ($path in [Directory]::EnumerateFileSystemEntries($Destination)) {
        $name = [Path]::GetFileName($path)
        if ($name -like '.arctree-work-*' -and !$workOwners.Contains($name) -and ![File]::Exists($path)) {
            $warnings.Add("Working path has no saved operation association; left unchanged: $path")
        }
    }
    return @{ Actions=$actions; Warnings=$warnings }
}

# Persist the exact recovery manifest before the first move. Record completion one owner at a time.
function Invoke-ArchiveCleanup($Destination, [bool]$DryRun) {
    $snapshot = Read-BackupState $Destination
    $state = $snapshot.State
    $root = [Path]::Combine($Destination,'.arctree-quarantine-' + [guid]::NewGuid().ToString('N'))
    $plan = Get-CleanupPlan $Destination $state $root
    $moving = $false
    [Console]::WriteLine("ArcTree archive cleanup$(if ($DryRun) { ' dry run' }): `"$Destination`"")
    foreach ($issue in $snapshot.Issues) { [Console]::WriteLine($issue) }
    if ($snapshot.Issues.Count) { [Console]::WriteLine("[REPAIR_STATE] $stateName and $stateName.bak") }
    foreach ($action in $plan.Actions) {
        $data = $action.Data
        [Console]::WriteLine("[$($data.kind)] `"$([Path]::Combine($Destination,$data.archive))`"")
        [Console]::WriteLine("  State: sources[$($data.scope)][$($data.relative)]")
        foreach ($path in $action.Keep) { [Console]::WriteLine("  KEEP_FILE `"$path`"") }
        foreach ($move in $data.moves) {
            $moving = $true
            [Console]::WriteLine("  MOVE `"$($move.from)`" -> `"$($move.to)`"")
            if ([Directory]::Exists($move.from)) {
                foreach ($path in (Get-WorkFiles $move.from)) {
                    $to = [Path]::Combine($move.to,[Path]::GetRelativePath($move.from,$path))
                    [Console]::WriteLine("    FILE `"$path`" -> `"$to`"")
                }
            }
        }
    }
    foreach ($warning in $plan.Warnings) { [Console]::WriteLine("[LEAVE] $warning") }
    $manifestPath = [Path]::Combine($root,'manifest.json')
    if ($moving) { [Console]::WriteLine("[MANIFEST] `"$manifestPath`"") }
    if (!$DryRun) {
        if ($snapshot.Issues.Count) { Save-BackupState $Destination $state }
        if ($moving) {
            New-BackupDirectory $root
            foreach ($folder in 'archives','work') { New-BackupDirectory ([Path]::Combine($root,$folder)) }
            $manifest = @{version=1L; destination=$Destination; state=$state; actions=@($plan.Actions | ForEach-Object { $_.Data })}
            $manifest.sha256 = [BackupCodec]::Digest($manifest)
            Write-StateCopy $manifestPath $utf8.GetBytes([BackupCodec]::Json($manifest) + "`n")
        }
        foreach ($action in $plan.Actions) {
            $data = $action.Data
            if (!(Test-Snapshot $data.observed (Get-CleanupSnapshot $Destination $action.Record.Names))) {
                Stop-ArchiveOperation 'Archive files changed after cleanup planning' 108
            }
            foreach ($move in $data.moves) {
                $directory = [Path]::GetFileName([Path]::GetDirectoryName($move.to)) -ceq 'work'
                Assert-CleanupPath $move.from $directory
                if ($directory) { [Directory]::Move($move.from, $move.to) }
                else { [File]::Move($move.from, $move.to) }
            }
            $entries = $state.sources[$data.scope]
            if ($data.kind -in 'FORGET','QUARANTINE') { $entries.Remove($data.relative) }
            else {
                $entries[$data.relative].Remove('pending')
                $entries[$data.relative].Remove('work_directories')
            }
            Save-BackupState $Destination $state
        }
    }
    [Console]::WriteLine("Cleanup $($DryRun ? 'planned' : 'finished'): records=$($plan.Actions.Count), left=$($plan.Warnings.Count)")
    return [int]($plan.Warnings.Count -gt 0)
}

# Migration changes only published leaf names. Source keys and staging associations stay intact.
function Invoke-SlashMigration($Destination, [bool]$DryRun) {
    $snapshot = Read-BackupState $Destination
    $state = $snapshot.State
    $moves = [List[object]]::new()
    $targets = [HashSet[string]]::new($pathComparer)
    foreach ($path in [Directory]::EnumerateFileSystemEntries($Destination)) {
        $name = [Path]::GetFileName($path)
        if (!$name.Contains('∕')) { continue }
        if ([File]::GetAttributes($path) -band [FileAttributes]::ReparsePoint) { Stop-ArchiveOperation "Linked path: $path" 108 }
        if (![File]::Exists($path)) { continue }
        $target = [Path]::Combine($Destination,$name.Replace('∕','／'))
        if (!$targets.Add($target) -or (Test-BackupMarker $target)) {
            Stop-ArchiveOperation "Rename target already exists or is ambiguous: $target" 108
        }
        $moves.Add(@{Path=$path; Target=$target; Meta=Get-FileMetadata $path $false})
    }
    $owners = [hashtable]::new($pathComparer)
    $changed = 0
    foreach ($record in (Get-BackupRecords $state)) {
        $entry = $record.Entry
        $converted = $entry.archive.Replace('∕','／')
        foreach ($name in $record.Names) {
            $new = $name.Equals($entry.archive) ? $converted : $name
            if ($owners.Contains($new) -and !$pathComparer.Equals($owners[$new],$name)) {
                Stop-ArchiveOperation "Archive names collide after conversion: $new" 108
            }
            $owners[$new] = $name
        }
        $renamed = [hashtable]::new($pathComparer)
        $update = !$entry.archive.Equals($converted)
        foreach ($pair in ($entry['artifacts'] ?? @{}).GetEnumerator()) {
            $name = $pair.Key.Replace('∕','／')
            if ($renamed.Contains($name)) { Stop-ArchiveOperation "Archive volumes collide: $name" 108 }
            if (!$name.Equals($pair.Key)) { $update = $true }
            $renamed[$name] = $pair.Value
        }
        if ($update) {
            $changed++
            $entry.archive = $converted
            $entry.artifacts = $renamed
        }
    }
    Assert-BackupState $state
    foreach ($issue in $snapshot.Issues) { [Console]::Error.WriteLine("Warning $issue") }
    foreach ($move in $moves) { [Console]::WriteLine("RENAME `"$($move.Path)`" -> `"$($move.Target)`"") }
    $save = $snapshot.Exists -and ($changed -or $snapshot.Issues.Count)
    if ($save) { [Console]::WriteLine("STATE: update $changed records and publish both copies with SHA-256") }
    if (!$DryRun) {
        foreach ($move in $moves) {
            Assert-CleanupPath $move.Path $false
            if (!(Test-Metadata $move.Meta (Get-FileMetadata $move.Path $false) $false)) {
                Stop-ArchiveOperation "File changed during conversion: $($move.Path)" 108
            }
            [File]::Move($move.Path, $move.Target)
        }
        if ($save) { Save-BackupState $Destination $state }
    }
    [Console]::WriteLine("$($DryRun ? 'Planned' : 'Finished'): files=$($moves.Count), state records=$changed")
    return 0
}
