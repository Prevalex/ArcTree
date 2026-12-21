#requires -Version 7.6
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$usage = @'
usage: ArcRePack.ps1 source result [-h] [--config FILE] [--fips] [--overwrite]
                     [--input-password-file FILE | --input-password [TEXT]]
                     [--password-file FILE | --password [TEXT] | --no-encryption]
       ArcRePack.ps1 -V | --version | --check-update | --update

Repack one ZIP, RAR or 7z volume family without changing the source or backup state.
Put password options after paths. Explicit text is visible in process arguments.

options:
  -h, --help                   show this help message and exit
  -V, --version                show version, implementation and installation method
  --check-update               check GitHub Releases for updates (Windows only)
  --update                     update this installation (Windows only)
  --config FILE                shared ArcTree JSON configuration
  --input-password-file FILE   UTF-8 passphrase for the source
  --input-password [TEXT]      source password (omit TEXT to prompt)
  --password-file FILE         encrypt the result with a new passphrase
  --password [TEXT]            new password (omit TEXT to prompt)
  --no-encryption              explicitly remove input encryption
  --fips                       enable SecureZIP FIPS mode for encrypted ZIP output
  --overwrite                  replace an existing result after verification

Use each version or update option on its own.
'@

function Stop-Usage([string]$Message) {
    [Console]::Error.WriteLine($usage)
    [Console]::Error.WriteLine("ArcRePack.ps1: error: $Message")
    exit 2
}

if ($args.Count -eq 1 -and $args[0] -cin '-V','--version') {
    . "$PSScriptRoot/modules/Version.ps1"
    Show-ArcTreeVersion 'ArcRePack'
    exit 0
}
if ($args.Count -eq 1 -and $args[0] -cin '--check-update','--update') {
    & "$PSScriptRoot/modules/InvokeUpdate.ps1" -CheckOnly:($args[0] -ceq '--check-update')
    exit 0
}

# Parse Python-style options without PowerShell's parameter abbreviation or wildcard expansion.
$paths = @()
$options = @{}
$files = @{ '--config' = 'Config'; '--input-password-file' = 'InputPasswordFile'; '--password-file' = 'PasswordFile' }
$passwords = @{ '--input-password' = 'InputPassword'; '--password' = 'Password' }
$flags = @{ '--no-encryption' = 'NoEncryption'; '--fips' = 'Fips'; '--overwrite' = 'Overwrite' }
$literal = $false
for ($i = 0; $i -lt $args.Count; $i++) {
    $token = [string]$args[$i]
    if ($literal -or !$token.StartsWith('-') -or $token -ceq '-') { $paths += $token; continue }
    if ($token -ceq '--') { $literal = $true; continue }
    if ($token -cin '-h','--help') { [Console]::WriteLine($usage); exit 0 }
    if ($token -cin $flags.Keys) { $options[$flags[$token]] = $true; continue }
    $key, $value = $token -csplit '=', 2
    if ($key -cin $passwords.Keys) {
        $name = $passwords[$key]
        if ($options.ContainsKey($name)) { Stop-Usage "specify $key only once" }
        if ($null -eq $value) {
            $value = $true
            if ($i + 1 -lt $args.Count -and !([string]$args[$i + 1]).StartsWith('-')) {
                $value = [string]$args[++$i]
            }
        }
        $options[$name] = $value
        continue
    }
    if ($key -cnotin $files.Keys) { Stop-Usage 'unknown option' }
    if ($null -eq $value) {
        $i++
        if ($i -ge $args.Count -or ([string]$args[$i]).StartsWith('-')) { Stop-Usage "$key requires a file" }
        $value = [string]$args[$i]
    }
    if (!$value) { Stop-Usage "$key requires a file" }
    $options[$files[$key]] = $value
}
if ($paths.Count -ne 2) { Stop-Usage 'expected source and result' }
foreach ($name in $passwords.Values) {
    if ($options.ContainsKey($name) -and $options.ContainsKey($name + 'File')) {
        Stop-Usage 'choose only one password source for each archive'
    }
}
if (($options['PasswordFile'] -or $options.ContainsKey('Password')) -and $options['NoEncryption']) {
    Stop-Usage '--no-encryption cannot be combined with --password or --password-file'
}

$code = 130
try {
    Import-Module (Join-Path $PSScriptRoot 'modules/ArchiveRePack.psm1') -Scope Local
    $published = @(Invoke-ArcRePack -Source $paths[0] -Result $paths[1] @options)
    [Console]::WriteLine("Published $($published.Count) archive file(s): $($paths[1])")
    $code = 0
} catch {
    # Native diagnostics, listings and decoder exceptions can contain confidential data.
    $knownCode = $_.Exception.Data['ArcTreeExitCode']
    $code = $knownCode ?? 105
    $message = $knownCode ? $_.Exception.Message : 'File or archiver operation failed; check paths, permissions and the result lock'
    [Console]::Error.WriteLine("ArcRePack.ps1: Error: $message")
} finally {
    if ($code -eq 130) { exit 130 }
}
exit $code
