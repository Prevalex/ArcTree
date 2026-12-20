using namespace System.IO
using namespace System.Collections.Generic
using namespace ArcTree

function Test-BackupMarker([string]$Path) {
    try { $null = [File]::GetAttributes($Path); return $true }
    catch [FileNotFoundException], [DirectoryNotFoundException] { return $false }
}

function Assert-ArchiveLeaf($Name) {
    if ($Name -isnot [string] -or !$Name -or $Name -match '[\\/:\x00]|^\.{1,2}\z' -or
        $Name -in $stateName,"$stateName.bak",$lockName -or
        ($IsWindows -and $Name -match '[ .]\z|[<>*?"|]')) {
        Stop-ArchiveOperation 'Unsafe archive filename' 108
    }
}

function Test-VolumeName([string]$Archive, [string]$Name) {
    $pattern = [regex]::Escape($Archive) + '(?:\.\d+)?'
    $stem = [regex]::Escape([Path]::GetFileNameWithoutExtension($Archive))
    $ext = [Path]::GetExtension($Archive)
    if ($ext -eq '.rar') { $pattern += "|$stem\.part\d+" + [regex]::Escape($ext) }
    if ($ext -eq '.zip') { $pattern += "|$stem\.z\d+" }
    return [regex]::IsMatch($Name, "\A(?:$pattern)\z", $regexFlags)
}

function Assert-BackupState($State) {
    if ($State['version'] -isnot [long] -or $State.version -notin 1,2 -or $State['sources'] -isnot [hashtable]) {
        throw 'Unsupported or invalid backup state'
    }
    if ($State.version -eq 1 -and ($State.Contains('generation') -or $State.Contains('sha256'))) { throw 'Invalid legacy state' }
    if ($State.version -eq 2 -and ($State['generation'] -isnot [long] -or $State.generation -lt 1)) { throw 'Invalid generation' }
    foreach ($scope in $State.sources.psbase.Values) {
        if ($scope -isnot [hashtable]) { throw 'Invalid scope' }
        foreach ($entry in $scope.psbase.Values) {
            if ($entry -isnot [hashtable] -or ($entry.Contains('pending') -and $entry.pending -isnot [bool])) {
                throw 'Invalid archive record'
            }
            Assert-ArchiveLeaf $entry['archive']
            foreach ($field in 'files','artifacts','work_directories') {
                if (!$entry.Contains($field)) { continue }
                $items = $entry[$field]
                if ($items -isnot [hashtable]) { throw 'Invalid state record' }
                foreach ($pair in $items.GetEnumerator()) {
                    $meta = $pair.Value
                    if ($meta -isnot [hashtable]) { throw 'Invalid metadata' }
                    if ($field -eq 'work_directories') {
                        if ($pair.Key -cnotmatch '\A\.arctree-work-[A-Za-z0-9_-]+\z') { throw 'Invalid work directory' }
                        Assert-ArchiveLeaf $meta['archive']
                    } elseif ($meta['size'] -isnot [long] -or $meta.size -lt 0 -or $meta['mtime_ns'] -isnot [long] -or
                        ($field -eq 'artifacts' -and !(Test-VolumeName $entry.archive $pair.Key))) {
                        throw 'Invalid file or archive metadata'
                    }
                }
            }
        }
    }
}

function Read-CheckedStateCopy([string]$Path, [hashtable]$CheckedCopy) {
    if ([File]::GetAttributes($Path) -band [FileAttributes]::ReparsePoint) { throw 'Linked state file' }
    $bytes = [File]::ReadAllBytes($Path)
    if ($CheckedCopy.ContainsKey('Bytes') -and [BackupCodec]::SameBytes($bytes, $CheckedCopy.Bytes)) {
        return $CheckedCopy.State
    }
    $data = [BackupCodec]::ParseState($bytes)
    Assert-BackupState $data
    if ($data.version -eq 2) {
        $payload = $data.Clone()
        $payload.Remove('sha256')
        if ($data['sha256'] -isnot [string] -or !$data.sha256.Equals([BackupCodec]::Digest($payload))) { throw 'State SHA-256 mismatch' }
    }
    # Bind only fully validated data to the exact bytes that were parsed.
    $CheckedCopy.Bytes = $bytes
    $CheckedCopy.State = $data
    return $data
}

# The default is private to this read. Only read-only preflight may pass a checked
# copy to the next read. File presence, failures and generation selection stay live.
function Read-BackupState([string]$Destination, [hashtable]$CheckedCopy = @{}) {
    $valid = @()
    $issues = [List[string]]::new()
    $failures = @{}
    foreach ($name in $stateName,"$stateName.bak") {
        $path = [Path]::Combine($Destination, $name)
        try {
            if (!(Test-BackupMarker $path)) { continue }
            $data = Read-CheckedStateCopy $path $CheckedCopy
            $valid += @{ Name = $name; State = $data; Generation = $data['generation'] ?? 0L }
        } catch { $failures[$name] = $_.Exception.Message }
    }
    if (!$valid.Count) {
        if ($failures.Count) { Stop-ArchiveOperation "No valid backup state copy: $($failures.Values -join '; ')" 108 }
        return @{ Exists = $false; State = @{version=1L; sources=[hashtable]::new([StringComparer]::Ordinal)}; Issues=$issues }
    }
    $best = $valid[0]
    if ($valid.Count -eq 2) {
        $other = $valid[1]
        if ($other.Generation -gt $best.Generation) { $best, $other = $other, $best }
        if ($best.Generation -eq $other.Generation) {
            if (!$best.Generation -and ![BackupCodec]::Json($best.State).Equals([BackupCodec]::Json($other.State)) -or
                $best.Generation -and $best.State.sha256 -cne $other.State.sha256) {
                Stop-ArchiveOperation 'Conflicting backup state copies with the same generation' 108
            }
        } else { $issues.Add("[STATE_COPY_STALE] $($other.Name): Older state generation $($other.Generation)") }
    } else {
        $otherName = $best.Name -eq $stateName ? "$stateName.bak" : $stateName
        if ($failures.ContainsKey($otherName)) { $issues.Add("[STATE_COPY_INVALID] $otherName - $($failures[$otherName])") }
        else { $issues.Add("[STATE_COPY_MISSING] $otherName") }
    }
    if (!$best.Generation) { $issues.Add('[STATE_UNPROTECTED] Legacy state has no SHA-256') }
    if ($best.Name -ne $stateName) { $issues.Add("[STATE_RECOVERED] Using backup state $($best.Name)") }
    return @{ Exists = $true; State = $best.State; Issues = $issues }
}

function Move-BackupFile($From, $To) {
    $delays = 50,100,200,400,800,1000,1000
    for ($i = 0; ; $i++) {
        try { [File]::Move($From, $To, $true); return }
        catch [IOException] {
            if (!$IsWindows -or ($_.Exception.GetBaseException().HResult -band 0xffff) -notin 32,33 -or $i -ge $delays.Count) { throw }
            [Threading.Thread]::Sleep($delays[$i])
        }
    }
}

function Write-StateCopy($Path, [byte[]]$Bytes) {
    $temporary = [Path]::Combine([Path]::GetDirectoryName($Path), '.arctree-state-' + [guid]::NewGuid().ToString('N'))
    $stream = [File]::Open($temporary, 'CreateNew', 'Write', 'None')
    try {
        try { $stream.Write($Bytes, 0, $Bytes.Length); $stream.Flush($true) }
        finally { $stream.Dispose() }
        Move-BackupFile $temporary $Path
    } finally { [File]::Delete($temporary) }
}

# Publish the mirror first. A crash before the primary replacement must not lose pending.
function Save-BackupState($Destination, $State) {
    Assert-BackupState $State
    $next = @{version=2L; generation=($State['generation'] ?? 0L) + 1L; sources=$State.sources}
    $next.sha256 = [BackupCodec]::Digest($next)
    $bytes = $utf8.GetBytes([BackupCodec]::Json($next) + "`n")
    $path = [Path]::Combine($Destination, $stateName)
    Write-StateCopy "$path.bak" $bytes
    foreach ($key in $next.Keys) { $State[$key] = $next[$key] }
    Write-StateCopy $path $bytes
}

function Get-LockOwner([string]$Path, [FileStream]$Handle) {
    try {
        if ([File]::GetAttributes($Path) -band ([FileAttributes]::Directory -bor [FileAttributes]::ReparsePoint)) { throw 'Linked lock' }
        $stream = $Handle ?? [File]::Open($Path, 'Open','Read','ReadWrite')
        try {
            if ($stream.Length -gt 1024) { throw 'Invalid owner metadata' }
            $data = [byte[]]::new($stream.Length)
            $stream.Position = 0
            $stream.ReadExactly($data, 0, $data.Length)
        } finally { if (!$Handle) { $stream.Dispose() } }
        $fields = @{}
        foreach ($line in ($utf8.GetString($data) -creplace '\r?\n\z','' -csplit '\r?\n')) {
            if ($line -cnotmatch '^(pid|host)=(.+)\z' -or $fields.ContainsKey($Matches[1])) { throw 'Invalid owner metadata' }
            $fields[$Matches[1]] = $Matches[2]
        }
        if ($fields['pid'] -cnotmatch '^[1-9][0-9]{0,9}\z') { throw 'Invalid PID' }
        $owner = [int]$fields.pid
        if ($fields['host'] -and $fields.host -ne [Net.Dns]::GetHostName()) { throw "Foreign host $($fields.host)" }
        try {
            $process = [Diagnostics.Process]::GetProcessById($owner)
            $process.Dispose()
            return @{ Stale=$false; Detail="PID=$owner is running" }
        } catch [ArgumentException] { return @{ Stale=$true; Detail="PID=$owner is no longer running" } }
    } catch { return @{ Stale=$false; Detail="Cannot verify the lock owner: $($_.Exception.Message)" } }
}

function Assert-BackupDestination($Destination, [bool]$Incremental, [bool]$Force = $false, [switch]$Owned) {
    $path = [Path]::Combine($Destination, $lockName)
    if (!$Owned -and (Test-BackupMarker $path)) {
        $owner = Get-LockOwner $path
        if (!$Force -or !$owner.Stale) {
            Stop-ArchiveOperation "Backup destination is locked: $path. $($owner.Detail). For stale locks preview archive cleanup `"$Destination`" --unfinished --force --dry-run" 108
        }
    }
    if (!$Incremental -and ((Test-BackupMarker "$Destination/$stateName") -or (Test-BackupMarker "$Destination/$stateName.bak"))) {
        Stop-ArchiveOperation 'Destination contains backup state and requires --incremental'
    }
}

# Share the Python lock name, owner format and mandatory Windows byte range.
function Invoke-BackupSession($Destination, [bool]$Incremental, [bool]$DryRun, [bool]$Force, [scriptblock]$Action) {
    Assert-BackupDestination $Destination $Incremental $Force
    $path = [Path]::Combine($Destination, $lockName)
    $recover = $Force -and (Test-BackupMarker $path)
    if ($DryRun) {
        if ($recover) { [Console]::WriteLine("[UNLOCK] Would reclaim stale lock: $path") }
        $result = & $Action
        Assert-BackupDestination $Destination $Incremental $Force
        return $result
    }
    $stream = [File]::Open($path, ($recover ? 'Open' : 'CreateNew'), 'ReadWrite', 'Read')
    $owned = !$recover
    try {
        if ($IsWindows) { $stream.Lock(1MB, 1) }
        elseif (![BackupCodec]::LockFile($stream.SafeFileHandle)) { Stop-ArchiveOperation 'Lock is held by another operation' 108 }
        if ($recover) {
            $owner = Get-LockOwner $path $stream
            if (!$owner.Stale) { Stop-ArchiveOperation 'Lock owner changed' 108 }
            $owned = $true
            [Console]::WriteLine("[UNLOCK] Reclaimed stale lock: $path. $($owner.Detail)")
        }
        Assert-BackupDestination $Destination $Incremental -Owned
        $bytes = $utf8.GetBytes("pid=$PID`nhost=$([Net.Dns]::GetHostName())`n")
        $stream.Position = 0
        $stream.SetLength(0)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush()
        & $Action
    } finally {
        $stream.Dispose()
        if ($owned) { [File]::Delete($path) }
    }
}
