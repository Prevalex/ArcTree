using namespace System.IO
using namespace System.Security.Cryptography

$archiveHelpers = 'ArchiveIO', 'BackupCodec', 'TarZstd'

# Bind a local build to its inputs and runtime, without recording installation paths.
function Get-ArchiveHelperStamp([string]$Source, [byte[]]$Bytes) {
    $sourceHash = [Convert]::ToHexString([SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($Source)))
    $dllHash = [Convert]::ToHexString([SHA256]::HashData($Bytes))
    $ps = $PSVersionTable.PSVersion
    return "pwsh-$($ps.Major).$($ps.Minor) net-$([Environment]::Version.Major) $sourceHash $dllHash"
}

function Import-ArchiveHelper([string]$Name) {
    if ($Name -cnotin $archiveHelpers) { throw "Unknown ArcTree helper: $Name" }
    if ("ArcTree.$Name" -as [type]) { return }
    $source = [Path]::Combine($PSScriptRoot, "$Name.cs")
    $dll = [Path]::Combine($PSScriptRoot, '..', 'bin', "$Name.dll")
    if ($env:ARCTREE_PS_SOURCE -ne '1' -and [File]::Exists($dll) -and [File]::Exists("$dll.sha256")) {
        try {
            $bytes = [File]::ReadAllBytes($dll)
            $stamp = Get-ArchiveHelperStamp ([File]::ReadAllText($source)) $bytes
            if ($stamp.Equals([File]::ReadAllText("$dll.sha256"))) {
                # Load the checked bytes even if a concurrent build replaces the file.
                $stream = [MemoryStream]::new($bytes, $false)
                try { $assembly = [Runtime.Loader.AssemblyLoadContext]::Default.LoadFromStream($stream) }
                finally { $stream.Dispose() }
                $null = $assembly.GetType("ArcTree.$Name", $true)
                Write-Verbose "Loaded $Name from $dll"
                return
            }
        } catch {
            Write-Verbose "Cannot load $dll. $($_.Exception.Message)"
        }
    }
    Write-Verbose "Compiling $Name from $source"
    Add-Type -LiteralPath $source
}
