#requires -Version 7.6
using namespace System.IO

# Standalone checks, including failures that would be hard to reproduce with an external archiver.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$module = Import-Module (Join-Path $PSScriptRoot '../modules/ArchiveRePack.psm1') -PassThru
& $module {
    function Assert-True([bool]$Condition, [string]$Rule) {
        if (!$Condition) { throw "Failed: $Rule" }
    }
    function Assert-Rejected([scriptblock]$Action, [int]$Code = 101) {
        try { & $Action | Out-Null }
        catch {
            if ($_.Exception.Data['ArcTreeExitCode'] -ne $Code) { throw }
            return
        }
        throw "Expected rejection ($Code) for $Action"
    }

    $root = [Directory]::CreateTempSubdirectory('ArcTree-PS tests ').FullName
    try {
        $config = [Path]::Combine($root, 'custom.json')
        $profiles = Get-ArchiveProfiles $config
        $profile = $profiles['7z']
        Assert-True ($profile.recursive_arguments -ccontains '-v4294963200b') 'expand volume size in exact file lists'
        $secure = Get-EncryptedProfile $profile
        Assert-True ($secure.arguments -contains '-mhe=on' -and $profile.arguments -notcontains '-p') 'immutable encryption settings'
        Assert-True ((Get-WindowsCommandLength @('tool','a b','a"b','😀')) -eq 19) 'quotes, UTF-16 surrogate pairs and NUL count toward command limit'
        if ($IsWindows) {
            Assert-Rejected { Invoke-ArchiveProcess ('x' * 32767) @() $root } 107
        }
        Assert-Rejected { Get-EncryptedProfile $profile -Fips }
        Assert-Rejected { Assert-ArchiveOptions $secure }
        $fips = Get-EncryptedProfile $profiles['zip'] -Fips
        Assert-True ($fips.recursive_arguments -contains '-FIPSMode=enabled') 'SecureZIP FIPS mode'
        foreach ($invalid in '{bad', '{"volume_size_bytes":2,"archivers":{}}',
            '{"volume_size_bytes":1,"archivers":{"rar":{"backend":"tar.zst","extension":"rar","threads":-2}}}') {
            [File]::WriteAllText($config, $invalid)
            Assert-Rejected { Get-ArchiveProfiles $config }
        }

        $pass = [Path]::Combine($root, 'test.pass')
        [File]::WriteAllText($pass, "`u{FEFF}test value 1`r`n")
        Assert-True ($utf8.GetString((Read-ArchivePassword $pass)) -ceq "test value 1`n") 'normalize a single UTF-8 password line'
        Assert-True ($utf8.GetString((Resolve-ArchivePassword $null ' direct value ' 'result')) -ceq " direct value `n") 'literal spaces are significant'
        Assert-Rejected { Resolve-ArchivePassword $pass 'second value' 'source' }
        Assert-Rejected { Resolve-ArchivePassword $null '' 'result' }
        Assert-Rejected { Resolve-ArchivePassword $null "test value 1`n" 'result' }
        Assert-Rejected { Read-ArchivePassword $pass @($root) }
        foreach ($bad in 'short', "two`nlines", ("x" * 128), ("y" * 4097)) {
            [File]::WriteAllText($pass, $bad)
            Assert-Rejected { Read-ArchivePassword $pass }
        }
        [File]::WriteAllBytes($pass, [byte[]]@(255,254,255))
        Assert-Rejected { Read-ArchivePassword $pass }

        foreach ($bad in '../x','/x','.\../x','C:x','\\server\share','a//b','x:ads','NUL.txt','x/COM¹',
            'x.','x ','-option','@file','*','?',"x`ny","x`0y","a`u{2028}b") {
            Assert-Rejected { ConvertTo-ArchiveRelativePath $bad }
        }
        $file = @{ Name = './папка\file'; Size = 1L; Directory = $false }
        $parent = @{ Name = 'папка/'; Size = 0L; Directory = $true }
        $tree = Get-ArchiveTree @($file, $parent)
        Assert-True ($tree.Count -eq 2 -and $tree['папка/file'] -eq 1 -and $null -eq $tree['папка']) 'implicit parents and explicit directories'
        Assert-Rejected { Get-ArchiveTree @($file, $file) }
        Assert-Rejected { Get-ArchiveTree @($file, @{ Name = 'папка'; Size = 0; Directory = $false }) }
        Assert-Rejected { Assert-SameArchiveTree $tree (Get-ArchiveTree @($parent)) }
        if ($IsWindows) {
            Assert-Rejected { Get-ArchiveTree @($file, @{ Name = 'ПАПКА/other'; Size = 1; Directory = $false }) }
        }
        $prefix = "Type = 7z`n----------`nPath = file`nSize = 0`nEncrypted = -`n"
        foreach ($tail in 'Hard Link = outside','Symbolic Link = ../target','Alternate Stream = +',
            'Attributes =  lrwxrwxrwx','Path = forged','malformed') {
            Assert-Rejected { ConvertFrom-ArchiveListing ($prefix + $tail) '7z' }
        }
        Assert-Rejected { ConvertFrom-ArchiveListing $prefix 'rar' }
        Assert-Rejected { ConvertFrom-ArchiveListing "       Total Files: 1`n" 'zip' }

        $data = [byte[]](0..255)
        $entry = @{ Size = $data.Length; Crc = [uint32]0x29058c73 }
        $masked = [MemoryStream]::new([byte[]]($utf8.GetBytes("Passphrase? ****`r`n") + $data))
        $result = [MemoryStream]::new()
        $hash = Copy-ArchivePayload $masked $result $entry 'zip'
        Assert-True ($hash -ceq [Convert]::ToHexStringLower([Security.Cryptography.SHA256]::HashData($data)) -and
            $result.Length -eq $data.Length) 'strip only a recognized masked SecureZIP prompt'
        Assert-Rejected { Copy-ArchivePayload $masked $result $entry '7z' }
        $unexpected = [MemoryStream]::new([byte[]](@(1) + $data))
        Assert-Rejected { Copy-ArchivePayload $unexpected $result $entry 'zip' }
        $entry.Crc = 0
        Assert-Rejected { Copy-ArchivePayload $masked $result $entry 'zip' }

        foreach ($names in @('a.7z.001','a.7z.003'), @('a.rar','a.part1.rar'), @('a.7z.01','a.7z.001'),
            @('a.part1.rar','a.r00'), @('a.z01','a.z02')) {
            Assert-Rejected { Get-FirstArchiveVolume (Get-NominalArchive $names[0]) $names }
        }
        Assert-True ((Get-FirstArchiveVolume 'a.rar' @('a.rar','a.r00')) -ceq 'a.rar') 'old RAR sequence'
        Assert-True ((Get-FirstArchiveVolume 'a.zip' @('a.z01','a.zip')) -ceq 'a.zip') 'ZIP entry point'
        Assert-True ((Get-FirstArchiveVolume 'a.7z' @('a.7z.002','a.7z.001')) -ceq 'a.7z.001') 'numeric first volume'

        $work = New-RepackWorkspace $root
        if ($IsWindows) {
            $acl = [FileSystemAclExtensions]::GetAccessControl([DirectoryInfo]::new($work))
            Assert-True $acl.AreAccessRulesProtected 'workspace does not inherit public ACLs'
        }
        $transaction = @{ Rollback = [Directory]::CreateDirectory("$work/rollback").FullName; Retain = $false }
        $staged = [Path]::Combine($work, 'a.7z')
        $target = [Path]::Combine($root, 'a.7z')
        foreach ($part in '001','002') {
            [File]::WriteAllText("$staged.$part", "new $part")
            [File]::WriteAllText("$target.$part", "old $part")
        }
        Assert-Rejected { Publish-ArchiveVolumes $staged $target $transaction }
        [ArcTree.ArchiveIO]::PublishLink("$target.001", "$root/alias.rar")
        Assert-Rejected { Assert-DistinctVolumes @("$target.001") @("$root/alias.rar") @() }
        Assert-Rejected { Assert-DistinctVolumes @("$target.001") @() @("$root/alias.rar") }

        # Inject failures at the link boundary after the previous family has been saved.
        $collision = $false
        function New-VolumeLink($Source, $Destination) {
            if ($Source.EndsWith('.002')) {
                if (!$collision) { throw [IOException]::new('Second volume failed') }
                [File]::WriteAllText($Destination, 'other writer')
            }
            [ArcTree.ArchiveIO]::PublishLink($Source, $Destination)
        }
        try { Publish-ArchiveVolumes $staged $target $transaction -Overwrite; throw 'Expected link failure' }
        catch [IOException] {}
        foreach ($part in '001','002') {
            Assert-True ([File]::ReadAllText("$target.$part") -ceq "old $part") 'rollback restores every previous volume'
        }
        Assert-True (!$transaction.Retain -and ![Directory]::GetFiles($transaction.Rollback).Count) 'successful rollback clears staging'
        $collision = $true
        Assert-Rejected { Publish-ArchiveVolumes $staged $target $transaction -Overwrite } 106
        Assert-True ($transaction.Retain -and [File]::ReadAllText("$target.002") -ceq 'other writer') 'never overwrite another writer on rollback'
        Assert-True ([File]::ReadAllText("$($transaction.Rollback)/a.7z.002") -ceq 'old 002') 'failed rollback retains the original volume for recovery'
    } finally {
        if ($root.StartsWith([Path]::Combine([Path]::GetTempPath(), 'ArcTree-PS tests '))) {
            [Directory]::Delete($root, $true)
        }
    }
}
'ArcTree-PS checks passed'

$backup = Import-Module (Join-Path $PSScriptRoot '../modules/ArchiveBackup.psm1') -PassThru
& $backup {
    function Assert-True([bool]$Condition, [string]$Rule) {
        if (!$Condition) { throw "Failed: $Rule" }
    }
    $root = [Directory]::CreateTempSubdirectory('ArcTree-PS state ').FullName
    try {
        $pair = [Directory]::CreateDirectory("$root/pair").FullName
        $primary = [Path]::Combine($pair, $stateName)
        $mirror = "$primary.bak"
        $writer = @{version=1L; sources=@{}}
        Save-BackupState $pair $writer
        $checked = @{}
        $firstRead = Read-BackupState $pair $checked
        $nextRead = Read-BackupState $pair $checked
        Assert-True ([object]::ReferenceEquals($firstRead.State, $nextRead.State)) 'equal copies share one validated state across preflight and reread'

        # Simulate a writer interrupted between publishing the mirror and the primary.
        $original = [File]::ReadAllBytes($primary)
        $stamp = [File]::GetLastWriteTimeUtc($mirror)
        Save-BackupState $pair $writer
        [File]::WriteAllBytes($primary, $original)
        [File]::SetLastWriteTimeUtc($mirror, $stamp)
        Assert-True (([FileInfo]::new($mirror)).Length -eq $original.Length) 'both generations have the same length'
        $fresh = Read-BackupState $pair $checked
        Assert-True ($fresh.State.generation -eq 2 -and ($fresh.Issues -match 'STATE_COPY_STALE').Count -eq 1) 'new mirror wins even at the previous size and timestamp'

        # Keep valid JSON and the old checksum while changing its payload.
        $bad = [File]::ReadAllText($mirror).Replace('"generation":2','"generation":3')
        [File]::WriteAllText($primary, $bad)
        $recovered = Read-BackupState $pair $checked
        Assert-True ($recovered.State.generation -eq 2 -and ($recovered.Issues -match 'SHA-256 mismatch').Count -eq 1) 'a changed primary must pass its own checksum'
        [File]::WriteAllText($mirror, $bad)
        try {
            $null = Read-BackupState $pair $checked
            throw 'Two identical corrupt copies must not reuse a previously valid state'
        } catch {
            if ($_.Exception.Data['ArcTreeExitCode'] -ne 108) { throw }
        }

        $saved = [hashtable]::new([StringComparer]::Ordinal)
        $saved['Count'] = @{size=4L; mtime_ns=1700000000000000000L; sha256='abc'}
        $observed = [hashtable]::new([StringComparer]::Ordinal)
        $observed['count'] = $saved['Count'].Clone()
        Assert-True (!(Test-Snapshot $saved $observed $true)) 'FFT must preserve exact source names even for hashtable property names'
        $observed.Clear()
        $observed['Count'] = $saved['Count'].Clone()
        $observed['Count'].mtime_ns += 1999999999L
        Assert-True (Test-Snapshot $saved $observed $true) 'FFT accepts a difference of two seconds minus one nanosecond'
        Assert-True (!(Test-Snapshot $saved $observed)) 'within-run comparisons are strict by default'
        $observed['Count'].mtime_ns++
        Assert-True (!(Test-Snapshot $observed $saved $true)) 'FFT rejects exactly two seconds in either direction'
        $observed['Count'].mtime_ns = $saved['Count'].mtime_ns
        $observed['Count'].sha256 = 'def'
        Assert-True (!(Test-Snapshot $saved $observed $true)) 'matching sizes and times cannot hide different content hashes'

        $source = [Directory]::CreateDirectory("$root/Source").FullName
        $dest = [Directory]::CreateDirectory("$root/Backup").FullName
        [void][Directory]::CreateDirectory("$source/group/child")
        [void][Directory]::CreateDirectory("$source/cache")
        [File]::WriteAllText("$source/cache/skip.txt", 'excluded')
        [File]::WriteAllText("$source/group/child/keep.txt", '1234')
        [File]::WriteAllText("$source/group/child/drop.tmp", 'excluded')
        [File]::WriteAllText("$source/.arctreeignore", ".arctreeignore`n/cache/`n**/*.tmp`n")
        $ctx = @{
            Source=$source; Parent=$root; Destination=$dest; Label='Source'; Slash=$true
            Mask=(New-FileMask '[!x]*.txt'); Profile=(Get-ArchiveProfiles)['rar']
            Hashes=$true; Incremental=$true; GroupDepth=0; GroupSize=4L
            Rules=@(Read-IgnoreRules "$source/.arctreeignore")
        }
        $ctx.Log = [StringWriter]::new()
        $jobs = @(Get-BackupPlan $ctx -LogSkips)
        Assert-True ($ctx.Log.ToString().Contains('(excluded directory)')) 'the first scan logs excluded directories'
        $ctx.Log.Dispose()
        try {
            $null = Read-SourceTree $ctx "$source/missing" $true
            throw 'A failed enumeration must not return an empty plan'
        } catch {
            if ($_.Exception.GetBaseException() -isnot [DirectoryNotFoundException]) { throw }
        }
        Assert-True ($jobs.Count -eq 1 -and $jobs[0].Name -ceq 'Source／group／child.rar' -and !$jobs[0].Recursive) 'size threshold is strict'
        $ctx.Hashes = $false
        $selected = "$source/group/child/keep.txt"
        $first = @(Get-BackupPlan $ctx -LogSkips:$false)
        $stamp = [File]::GetLastWriteTimeUtc($selected).AddSeconds(-5).AddTicks(1234)
        [File]::SetLastWriteTimeUtc($selected, $stamp)
        $second = @(Get-BackupPlan $ctx)
        $current = $second[0].Files['keep.txt']
        Assert-True (Test-Metadata $current ([BackupCodec]::Metadata($selected)) $false) 'listed metadata preserves exact size and timestamp'
        Assert-True (!(Test-Snapshot $first[0].Files $second[0].Files)) 'the second scan observes timestamp-only changes'
        if ($IsWindows) {
            $aliasPath = [Path]::Combine($root, 'other-link.txt')
            [void](New-Item -ItemType HardLink -Path $aliasPath -Target $selected)
            [File]::WriteAllText($aliasPath, 'changed')
            $updated = @(Get-BackupPlan $ctx)
            Assert-True ($updated[0].Files['keep.txt'].size -eq 7) 'writes through another hard link must invalidate a skip'
            [File]::WriteAllText($selected, '1234')
        }
        $ctx.Hashes = $true
        $ctx.GroupSize++
        $jobs = @(Get-BackupPlan $ctx)
        Assert-True ($jobs.Count -eq 1 -and $jobs[0].Files.Contains('child/keep.txt') -and $jobs[0].Relative -ceq 'group') 'highest eligible subtree owns only selected paths'
        $ctx.GroupDepth = 1
        $jobs = @(Get-BackupPlan $ctx)
        Assert-True ($jobs[0].Relative -ceq 'group/child') 'protected depth excludes parents from grouping'

        $ctx.Slash = $false
        $ctx.Mask = $null
        [File]::WriteAllText("$source/Count", '')
        [File]::WriteAllText("$source/group/child/Keys", '')
        $jobs = @(Get-BackupPlan $ctx)
        Assert-True ($jobs.Count -eq 2 -and $jobs[0].Name -ceq '[Source].rar' -and $jobs[0].Files.Contains('Count')) 'an empty file named Count selects the root'
        Assert-True ($jobs[1].Name -ceq '[Source][group][child].rar' -and $jobs[1].Recursive -and
            $jobs[1].Files.Contains('Keys') -and $jobs[1].Files.Contains('keep.txt')) 'grouped square names and file keys survive nested paths'

        [void][Directory]::CreateDirectory("$source/group][child")
        [File]::WriteAllText("$source/group][child/other", 'collision')
        try {
            $null = Get-BackupPlan $ctx
            throw 'A literal ][ must not claim the same archive as two nested folders'
        } catch {
            if ($_.Exception.Data['ArcTreeExitCode'] -ne 108 -or $_.Exception.Message -notmatch 'Colliding archive names') { throw }
        }

        $store = [Directory]::CreateDirectory("$root/volumes").FullName
        $one = [Path]::Combine($store, 'single.[a].7z')
        [File]::WriteAllText("$one.001", 'first')
        $index = New-ArchiveIndex $store
        $fast = [BackupCodec]::Single7zSnapshot($one, $index)
        Assert-True (Test-Snapshot $fast (Get-ArchiveSnapshot $one $null)) 'a sole .7z.001 has the exact same name and metadata as a full scan'
        [File]::WriteAllText("$one.001", 'replacement')
        Assert-True (!(Test-Snapshot $fast (Get-ArchiveSnapshot $one $index))) 'the index must not cache volume metadata'
        [File]::WriteAllText("$one.002", 'second')
        Update-ArchiveIndex $index "$one.002"
        Assert-True ($null -eq [BackupCodec]::Single7zSnapshot($one, $index)) 'another candidate requires full volume discovery'
        Assert-True ((Get-ArchiveSnapshot $one $index).psbase.Count -eq 2) 'both volumes must reach the snapshot comparison'

        foreach ($suffix in '7z.001','7z.002','7z.tmp','part1.rar','part2.rar','part1.rar.001','zip','z02','Z01','tar.zst') {
            [File]::WriteAllText("$store/[a.b].$suffix", 'old')
        }
        [void][Directory]::CreateDirectory("$store/[a.b].7z.003")
        $index = New-ArchiveIndex $store
        foreach ($extension in '7z','rar','part1.rar','zip','tar.zst','missing') {
            $nominal = "$store/[a.b].$extension"
            $live = @(Get-ArchiveVolumes $nominal)
            $indexed = @(Get-ArchiveVolumes $nominal -Index $index)
            Assert-True (($live -join '|') -ceq ($indexed -join '|')) "index preserves volume matching for $extension"
        }
        $stage = [Directory]::CreateDirectory("$root/stage").FullName
        $rollback = [Directory]::CreateDirectory("$stage/previous").FullName
        [File]::WriteAllText("$stage/[a.b].7z", 'replacement')
        Publish-BackupJob "$stage/[a.b].7z" "$store/[a.b].7z" $rollback $index
        $parts = Get-ArchiveSnapshot "$store/[a.b].7z" $index
        Assert-True ($parts.psbase.Count -eq 1 -and $parts['[a.b].7z'].size -eq 11) 'published names and metadata replace old volumes'

        $old = 'Source∕group.rar'
        $new = $old.Replace('∕','／')
        $file = [Path]::Combine($dest,$old)
        [File]::WriteAllText($file,'previous')
        $meta = Get-FileMetadata $file $false
        $entry = @{archive=$old; pending=$true; artifacts=@{$old=$meta}}
        $state = @{version=1L; sources=@{scope=@{group=$entry}}}
        Save-BackupState $dest $state
        $options = @{Command='rename-slash';Destination=$dest;'dry-run'=$true}
        $null = Invoke-ArcTree $options
        Assert-True ([File]::Exists($file)) 'rename preview must not touch old volumes'
        $options['dry-run'] = $false
        $null = Invoke-ArcTree $options
        $saved = Read-BackupState $dest
        $record = $saved.State.sources.scope.group
        Assert-True ($record.pending -and $record.archive -ceq $new -and $record.artifacts.Contains($new) -and
            !$saved.Issues.Count -and [File]::Exists("$dest/$new")) 'slash migration preserves pending, metadata and both checksums'
        $null = Invoke-ArcTree @{Command='cleanup'; Destination=$dest}
        $saved = Read-BackupState $dest
        Assert-True (!$saved.State.sources.scope.group.Contains('pending') -and [File]::Exists("$dest/$new")) 'cleanup keeps a verified old archive'
    } finally {
        if ($root.StartsWith([Path]::Combine([Path]::GetTempPath(),'ArcTree-PS state '))) { [Directory]::Delete($root,$true) }
    }
}
'ArcTree backup checks passed'
