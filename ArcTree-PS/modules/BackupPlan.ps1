using namespace System.IO
using namespace System.Collections.Generic
using namespace ArcTree

function Resolve-BackupDirectory($Path) {
    $full = Resolve-ArchivePath ($Path -replace '^~(?=[\\/]|$)', $HOME)
    if ([File]::Exists($full)) { Stop-ArchiveOperation "Not a folder: $full" 103 }
    if (![Directory]::Exists($full)) { Stop-ArchiveOperation "Folder not found: $full" 102 }
    return [BackupCodec]::Resolve($full)
}

function Get-BackupSources([string]$Spec) {
    if (!$Spec.StartsWith('@')) { return Resolve-BackupDirectory $Spec }
    if ($Spec.Length -eq 1) { Stop-ArchiveOperation 'A source list must be specified after @' }
    $path = Resolve-ArchivePath ($Spec.Substring(1) -replace '^~(?=[\\/]|$)', $HOME)
    if ([Directory]::Exists($path)) { Stop-ArchiveOperation 'Source list must be a file' }
    if (![File]::Exists($path)) { Stop-ArchiveOperation "Source list not found: $path" 102 }
    $seen = [HashSet[string]]::new($pathComparer)
    $errors = [List[string]]::new()
    $parent = [Path]::GetDirectoryName([BackupCodec]::Resolve($path))
    $number = 0
    foreach ($line in (Read-RuleLines $path)) {
        $number++
        $name = $line.Trim()
        if (!$name -or $name.StartsWith('#')) { continue }
        try {
            $full = [Path]::GetFullPath(($name -replace '^~(?=[\\/]|$)', $HOME), $parent)
            $source = Resolve-BackupDirectory $full
            if ($seen.Add($source)) { $source }
        } catch { $errors.Add("line $number - $($_.Exception.Message)") }
    }
    if ($errors.Count) { Stop-ArchiveOperation "Invalid paths in source list: $($errors -join ', ')" }
    if (!$seen.Count) { Stop-ArchiveOperation 'Source list contains no folder paths' }
}

function Read-RuleLines($Path) {
    try { ($utf8.GetString([File]::ReadAllBytes($Path)) -creplace '^\uFEFF','') -csplit '\r\n|\r|\n' }
    catch [FileNotFoundException], [DirectoryNotFoundException] { Stop-ArchiveOperation "File not found: $Path" 102 }
    catch { Stop-ArchiveOperation "Cannot read UTF-8 file: $Path" }
}

function Read-IgnoreRules($Path, [switch]$Optional) {
    if (!$Path -or ($Optional -and !(Test-BackupMarker $Path))) { return }
    foreach ($line in (Read-RuleLines $Path)) {
        $text = $line.Trim()
        if (!$text -or $text.StartsWith('#')) { continue }
        if ($text.StartsWith('!')) { Stop-ArchiveOperation "Ignore file $Path does not support ! re-inclusion" }
        $rule = $text -creplace '^/|/$',''
        if (!$rule) { continue }
        $prefix = ($text.StartsWith('/') -or $rule.Contains('/')) ? '' : '(?:.*/)?'
        $pattern = $rule -creplace '\*\*/|\*\*|\*|\?|.', {
            switch ($_.Value) {
                '**/' { '(?:.*/)?' }
                '**'  { '.*' }
                '*'   { '[^/]*' }
                '?'   { '[^/]' }
                default { [regex]::Escape($_) }
            }
        }
        [IgnoreRule]::new($text.EndsWith('/'), [regex]::new("\A$prefix$pattern\z", $regexFlags))
    }
}

function Get-SourceLabel([string]$Source) {
    $name = [Path]::GetFileName($Source)
    if ($name) { return $name }
    if ($Source -match '^([a-zA-Z]):') { return $Matches[1].ToUpperInvariant() + '$' }
    if ($Source -eq '/') { return 'ROOT$' }
    return ($Source.Trim('\/'.ToCharArray()) -replace '[\\/]','／') + '$'
}

# Unlike PowerShell wildcards, fnmatch treats [!abc] as negation and a backtick as literal.
function New-FileMask([string]$Mask) {
    $expression = $Mask -creplace '\[!?]?[^\]]*\]|\*|\?|.', {
        $token = $_.Value
        if ($token -eq '*') { '.*' }
        elseif ($token -eq '?') { '.' }
        elseif ($token.Length -gt 2 -and $token.StartsWith('[')) {
            $set = $token.Substring(1,$token.Length - 2)
            $negative = $set.StartsWith('!')
            if ($negative) { $set = $set.Substring(1) }
            $class = $set.Replace('\','\\').Replace(']','\]').Replace('^','\^').Replace('[','\[')
            if (!$class) { [regex]::Escape($token) }
            else { '[' + ($negative ? '^' : '') + $class + ']' }
        } else { [regex]::Escape($token) }
    }
    return [regex]::new("\A$expression\z", $regexFlags -bor [Text.RegularExpressions.RegexOptions]::Singleline)
}

function Get-FileMetadata([string]$Path, [bool]$Hashes) {
    return [BackupCodec]::Metadata($Path, $Hashes)
}

function Update-ArchiveIndex($Index, [string]$Path, [switch]$Remove) {
    # x.z01 shares the stem of x.zip. x.part1.rar and x.7z.001 need a second
    # suffix removed. A shared stem alone does not establish volume membership.
    $stem = [Path]::GetFileNameWithoutExtension($Path)
    $keys = @($stem)
    if ($stem.Contains('.')) { $keys += [Path]::GetFileNameWithoutExtension($stem) }
    foreach ($key in $keys) {
        if ($Remove) { [void]$Index[$key].Remove($Path) }
        else {
            $Index[$key] ??= [HashSet[string]]::new([StringComparer]::Ordinal)
            [void]$Index[$key].Add($Path)
        }
    }
}

function New-ArchiveIndex([string]$Destination) {
    # One source session owns this inventory. Metadata is always read from disk.
    $index = [hashtable]::new($pathComparer)
    foreach ($path in [Directory]::EnumerateFileSystemEntries($Destination)) {
        Update-ArchiveIndex $index $path
    }
    return $index
}

function Get-ArchiveSnapshot([string]$Archive, $Index) {
    $snapshot = [hashtable]::new([StringComparer]::Ordinal)
    foreach ($path in (Get-ArchiveVolumes $Archive -Index $Index)) {
        $snapshot[[Path]::GetFileName($path)] = Get-FileMetadata $path $false
    }
    return $snapshot
}

function Test-Metadata($Old, $New, [bool]$Fft) {
    return [BackupCodec]::MetadataMatches($Old, $New, $Fft)
}

function Test-Snapshot($Old, $New, [bool]$Fft = $false) {
    return [BackupCodec]::SnapshotsMatch($Old, $New, $Fft)
}

function Read-SourceTree($Context, [string]$Root, [bool]$Recurse, [switch]$LogSkips) {
    $log = $null
    if ($LogSkips) { $log = [Action[string]]{ param($line) Write-BackupLog $Context $line } }
    return [SourceDirectory]::Scan($Context.Source, $Root, $Recurse, $Context.Incremental,
        ($null -ne $Context.Profile.recursive_arguments), $Context.Hashes, $Context.Mask, $Context.Rules, $log)
}

function Join-SubtreeFiles($Node) {
    $files = [hashtable]::new([StringComparer]::Ordinal)
    $stack = [Stack[object]]::new()
    $stack.Push($Node)
    while ($stack.Count) {
        $child = $stack.Pop()
        $relative = [Path]::GetRelativePath($Node.Directory, $child.Directory).Replace([Path]::DirectorySeparatorChar, [char]'/')
        foreach ($name in $child.Files.get_Keys()) {
            $key = $relative -ceq '.' ? $name : "$relative/$name"
            $files[$key] = $child.Files[$name]
        }
        foreach ($item in $child.Children) { $stack.Push($item) }
    }
    return $files
}

# Accumulate sizes bottom-up, then emit only the highest eligible disjoint subtrees.
function Get-BackupPlan($Context, [switch]$LogSkips) {
    $nodes = @(Read-SourceTree $Context $Context.Source $true -LogSkips:$LogSkips)
    if ($Context.GroupSize) {
        for ($i = $nodes.Count - 1; $i -gt 0; $i--) {
            $node = $nodes[$i]
            if ($node.HasFiles) {
                $node.Parent.HasFiles = $true
                $node.Parent.Total += $node.Total
            }
        }
    }
    $names = [HashSet[string]]::new($pathComparer)
    $separator = $Context.Slash ? '／' : ']['
    $extension = '.' + $Context.Profile.extension
    foreach ($node in $nodes) {
        if ($node.Parent -and $node.Parent.Grouped) { $node.Grouped = $true; continue }
        $node.Grouped = $node.HasFiles -and $node.Depth -gt $Context.GroupDepth -and $node.Total -lt $Context.GroupSize
        if (!$node.Grouped -and !$node.Selected) { continue }
        $name = $Context.Label
        if ($node.Relative -cne '.') { $name += $separator + $node.Relative.Replace('/', $separator) }
        if (!$Context.Slash) { $name = "[$name]" }
        $name += $extension
        Assert-ArchiveLeaf $name
        if (!$names.Add($name)) { Stop-ArchiveOperation "Colliding archive names: $name" 108 }
        $files = $node.Grouped ? (Join-SubtreeFiles $node) : $node.Files
        @{
            Directory=$node.Directory; Relative=$node.Relative; Files=$files; Recursive=$node.Grouped
            Explicit=$node.Explicit; Name=$name; Archive=[Path]::Combine($Context.Destination,$name)
        }
    }
}

function Get-JobSnapshot($Context, $Job) {
    $nodes = @(Read-SourceTree $Context $Job.Directory $Job.Recursive)
    if ($Job.Recursive) { return Join-SubtreeFiles $nodes[0] }
    return $nodes[0].Files
}
