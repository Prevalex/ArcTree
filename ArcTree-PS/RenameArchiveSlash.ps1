#requires -Version 7.6
$ErrorActionPreference = 'Stop'
$usage = 'usage: RenameArchiveSlash.ps1 DESTINATION [--dry-run] [--force]'
$options = @{Command='rename-slash'}
foreach ($token in $args) {
    if ($token -cin '-h','--help') { [Console]::WriteLine($usage); exit 0 }
    if ($token -cin '--dry-run','--force') { $options[$token.Substring(2)] = $true }
    elseif (!$options.Destination -and !$token.StartsWith('-')) { $options.Destination = $token }
    else { [Console]::Error.WriteLine($usage); exit 2 }
}
if (!$options.Destination) { [Console]::Error.WriteLine($usage); exit 2 }
$code = 130
try {
    Import-Module (Join-Path $PSScriptRoot 'modules/ArchiveBackup.psm1') -Scope Local
    $code = Invoke-ArcTree $options
} catch {
    $code = $_.Exception.Data['ArcTreeExitCode'] ?? 108
    [Console]::Error.WriteLine("RenameArchiveSlash.ps1: Error: $($_.Exception.Message)")
} finally { if ($code -eq 130) { exit 130 } }
exit $code
