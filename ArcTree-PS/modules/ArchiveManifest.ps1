using namespace System.IO
using namespace System.Collections.Generic

function ConvertTo-ArchiveRelativePath([string]$Name) {
    $value = $Name.Replace('\','/') -creplace '^\./','' -creplace '/\z',''
    if (!$value -or $value -cmatch '^[/@-]|[\x00-\x1f\x7f<>:"|?*\u2028\u2029]') {
        Stop-ArchiveOperation 'Unsafe or unrepresentable archive path'
    }
    foreach ($part in $value.Split('/')) {
        if (!$part -or $part -match '[. ]\z|^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|\z)') {
            Stop-ArchiveOperation 'Unsafe or unrepresentable archive path'
        }
    }
    return $value
}

# A null size denotes a directory, including parents omitted from the native listing.
function Get-ArchiveTree([object[]]$Entries) {
    $tree = [Dictionary[string,object]]::new([StringComparer]::Ordinal)
    $explicit = [HashSet[string]]::new([StringComparer]::Ordinal)
    $names = [Dictionary[string,string]]::new($pathComparer)
    foreach ($entry in $Entries) {
        $path = ConvertTo-ArchiveRelativePath $entry.Name
        if (!$explicit.Add($path)) { Stop-ArchiveOperation 'Duplicate archive entry' }
        if ($entry.Size -lt 0 -or ($entry.Directory -and $entry.Size)) {
            Stop-ArchiveOperation 'Invalid archive entry size'
        }
        $entry.Relative = $path
        $prefix = ''
        foreach ($part in $path.Split('/')) {
            $prefix = $prefix ? "$prefix/$part" : $part
            if (!$names.TryAdd($prefix, $prefix) -and !$names[$prefix].Equals($prefix)) {
                Stop-ArchiveOperation 'Colliding archive paths'
            }
            $size = ($prefix.Equals($path) -and !$entry.Directory) ? $entry.Size : $null
            if (!$tree.TryAdd($prefix, $size) -and ($null -ne $tree[$prefix] -or $null -ne $size)) {
                Stop-ArchiveOperation 'File/directory collision'
            }
        }
    }
    return $tree
}

function Assert-SameArchiveTree($Before, $After) {
    if ($Before.psbase.Count -ne $After.psbase.Count) { Stop-ArchiveOperation 'Archive paths differ' }
    foreach ($key in $Before.psbase.Keys) {
        if (!$After.ContainsKey($key) -or ![object]::Equals($Before[$key], $After[$key])) {
            Stop-ArchiveOperation 'Archive paths or sizes differ'
        }
    }
}

function ConvertFrom-ListingFields([string]$Block, [string]$Separator, [string[]]$Required) {
    $fields = [hashtable]::new([StringComparer]::Ordinal)
    foreach ($line in $Block.Split("`n")) {
        if (!$line) { continue }
        $index = $line.IndexOf($Separator, [StringComparison]::Ordinal)
        if ($index -lt 0) { Stop-ArchiveOperation 'Malformed archive listing' }
        $key = $line.Substring(0, $index).Trim()
        $value = $line.Substring($index + $Separator.Length)
        if ($fields.ContainsKey($key)) { Stop-ArchiveOperation 'Ambiguous archive listing' }
        if ($value -and $key -match 'link') { Stop-ArchiveOperation 'Archive links are not supported' }
        $fields[$key] = $value
    }
    foreach ($key in $Required) {
        if (!$fields.ContainsKey($key)) { Stop-ArchiveOperation 'Incomplete archive listing' }
    }
    return $fields
}

function ConvertFrom-ArchiveNumber([string]$Text) {
    $number = 0L
    if ($Text -cnotmatch '^(?:\d+|\d{1,3}(?:,\d{3})+)\z' -or ![long]::TryParse($Text.Replace(',',''), [ref]$number)) {
        Stop-ArchiveOperation 'Unsupported archive number format'
    }
    return $number
}

function ConvertFrom-ArchiveCrc([string]$Text) {
    if ($Text -notmatch '^[0-9a-f]{1,8}\z') { Stop-ArchiveOperation 'Malformed archive CRC' }
    return [Convert]::ToUInt32($Text, 16)
}

# Reject unsupported native output before creating paths or passing any name back as a selector.
function ConvertFrom-ArchiveListing([string]$Text, [string]$Family) {
    $Text = $Text.Replace("`r`n", "`n")
    if ($Family -eq 'zip') {
        if ($Text -cnotmatch '(?m)^       Total Files: ([\d,]+)\s*$') { Stop-ArchiveOperation 'Unsupported SecureZIP listing' }
        $count = ConvertFrom-ArchiveNumber $Matches[1]
        $records = ($Text -csplit "-------------------`n", 2)[0] -csplit '         File Name: '
        if ($records.Count - 1 -ne $count) { Stop-ArchiveOperation 'Incomplete SecureZIP listing' }
        for ($i = 1; $i -lt $records.Count; $i++) {
            $name, $rest = $records[$i] -csplit "`n", 2
            $fields = ConvertFrom-ListingFields $rest ': ' @('Attributes','File Type','Uncompressed Size','32 bit CRC value')
            @{
                Name = $name
                Directory = $fields.Attributes.Contains('D') -or $name -cmatch '[/\\]\z'
                Size = ConvertFrom-ArchiveNumber $fields['Uncompressed Size']
                Crc = ConvertFrom-ArchiveCrc $fields['32 bit CRC value']
                Encrypted = $fields['File Type'] -match 'encrypted'
            }
        }
        return
    }
    $header, $body = $Text -csplit "(?m)^----------`n", 2
    $format = $Family -eq 'rar' ? 'Rar5?' : '7z'
    if ($null -eq $body -or $header -cnotmatch "(?m)^Type = $format$") {
        Stop-ArchiveOperation 'Unsupported 7-Zip listing or archive format does not match its extension'
    }
    foreach ($block in ($body.Trim("`n") -csplit "`n`n")) {
        if (!$block) { continue }
        $fields = ConvertFrom-ListingFields $block ' = ' @('Path','Size','Encrypted')
        $attributes = [string]$fields['Attributes']
        if ($fields['Alternate Stream'] -eq '+' -or $attributes -cmatch '(?:^| )[bclps][rwxstST-]{9}(?: |$)') {
            Stop-ArchiveOperation 'Links, alternate streams and special files are not supported'
        }
        if ($fields.Encrypted -notin '+','-') { Stop-ArchiveOperation 'Unknown encryption status' }
        @{
            Name = $fields.Path
            Directory = $fields['Folder'] -eq '+' -or $attributes.StartsWith('D')
            Size = ConvertFrom-ArchiveNumber $fields.Size
            Crc = $fields['CRC'] ? (ConvertFrom-ArchiveCrc $fields.CRC) : $null
            Encrypted = $fields.Encrypted -eq '+'
        }
    }
}

# Check exposed central-directory names before SecureZIP normalizes them. Encrypted or
# split central directories unsupported by ZipArchive are inspected by SecureZIP itself.
function Get-ZipDirectoryTree([string]$Archive) {
    $zip = $null
    try {
        try {
            $zip = [Compression.ZipFile]::Open($Archive, 'Read', [Text.Encoding]::GetEncoding(437))
            $items = $zip.Entries
        } catch [InvalidDataException] { return }
        $cp437 = [Text.Encoding]::GetEncoding(437, [Text.EncoderFallback]::ExceptionFallback, [Text.DecoderFallback]::ExceptionFallback)
        $entries = foreach ($item in $items) {
            $type = ($item.ExternalAttributes -shr 16) -band 0xf000
            if ($type -notin 0,0x8000,0x4000) { Stop-ArchiveOperation 'ZIP links and special files are not supported' }
            $name = $item.FullName
            # PKZIP -UTF8 may omit the UTF-8 bit. Only recover byte sequences valid as UTF-8.
            try { $name = $utf8.GetString($cp437.GetBytes($name)) }
            catch [Text.EncoderFallbackException], [Text.DecoderFallbackException] {}
            @{ Name = $name; Directory = $name.EndsWith('/'); Size = $item.Length }
        }
        return Get-ArchiveTree $entries
    } finally { if ($zip) { $zip.Dispose() } }
}

function New-ArchiveScratchFile([string]$Parent) {
    $path = [Path]::Combine($Parent, [Path]::GetRandomFileName())
    return [FileStream]::new($path, 'CreateNew', 'ReadWrite', 'None', 65536, [FileOptions]::DeleteOnClose)
}

function Read-ArchiveManifest($Reader, [string]$Archive, [byte[]]$Password) {
    $parent = [Path]::GetDirectoryName($Archive)
    $rawTree = $null
    if ($Reader.Family -eq 'zip') {
        $rawTree = Get-ZipDirectoryTree $Archive
        $options = @('-view=detail','-UTF8',$Archive)
    } else {
        $options = @('l','-slt','-sccUTF-8',$Archive)
    }
    $stream = New-ArchiveScratchFile $parent
    try {
        $code = Invoke-ArchiveProcess $Reader.Executable $options $parent $null $stream
        $encrypted = $code -ne 0
        if ($encrypted -and $Password) {
            $stream.SetLength(0)
            $stream.Position = 0
            $code = Invoke-ArchiveProcess $Reader.Executable $options $parent $Password $stream
        }
        if ($code) { Stop-ArchiveOperation 'Cannot read archive: check --input-password or --input-password-file, format and all volumes' }
        if ($stream.Length -gt 64MB) { Stop-ArchiveOperation 'Archive listing exceeds 64 MiB' }
        $bytes = [byte[]]::new($stream.Length)
        $stream.Position = 0
        $stream.ReadExactly($bytes, 0, $bytes.Length)
        try { $text = $utf8.GetString($bytes) }
        catch [Text.DecoderFallbackException] { Stop-ArchiveOperation 'The archiver must return a UTF-8 listing' }
    } finally { $stream.Dispose() }
    $entries = @(ConvertFrom-ArchiveListing $text $Reader.Family)
    foreach ($entry in $entries) { if ($entry.Encrypted) { $encrypted = $true; break } }
    if ($encrypted -and !$Password) { Stop-ArchiveOperation 'Encrypted input requires --input-password or --input-password-file' }
    $tree = Get-ArchiveTree $entries
    if ($null -ne $rawTree) { Assert-SameArchiveTree $rawTree $tree }
    return @{ Entries = $entries; Tree = $tree; Encrypted = $encrypted }
}

function Copy-ArchivePayload([Stream]$Stream, [Stream]$Destination, $Entry, [string]$Family) {
    $extra = $Stream.Length - $Entry.Size
    $Stream.Position = 0
    # SecureZIP writes masked passphrase prompts on the same stream as file contents.
    if ($Family -eq 'zip' -and $extra -gt 0 -and $extra -le 4096) {
        $prefix = [byte[]]::new($extra)
        $Stream.ReadExactly($prefix, 0, $extra)
        if ([Text.Encoding]::Latin1.GetString($prefix) -cnotmatch '\A(?:Passphrase\? \*+\r?\n)+\z') {
            Stop-ArchiveOperation 'Unsupported SecureZIP console prompt'
        }
    } elseif ($extra) { Stop-ArchiveOperation 'Extracted size differs from the archive listing' }
    try { return [ArcTree.ArchiveIO]::CopyAndHash($Stream, $Destination, $Entry.Crc) }
    catch [InvalidDataException] { Stop-ArchiveOperation 'Extracted CRC differs from the archive listing' }
}

function Read-ArchiveEntry($Reader, $Archive, $Entry, [byte[]]$Password, $Scratch, [Stream]$Destination = [Stream]::Null) {
    $options = $Reader.Family -eq 'zip' ? @('-console','-silent=normal','-UTF8') : @('x','-so','-spd','-sccUTF-8')
    $stream = New-ArchiveScratchFile $Scratch
    try {
        $code = Invoke-ArchiveProcess $Reader.Executable ($options + @($Archive, $Entry.Name)) $Scratch $Password $stream
        if ($code) { Stop-ArchiveOperation 'File extraction failed; check the password and archive integrity' }
        return Copy-ArchivePayload $stream $Destination $Entry $Reader.Family
    } finally { $stream.Dispose() }
}
