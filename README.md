# ArcTree

ArcTree backs up a directory tree as a set of standard archives. By default,
each folder gets an archive containing its own files. A change in one folder
can leave the rest of the backup untouched. Extract the archives into the same
directory to reconstruct the tree.

**ArcRePack** converts ZIP, RAR and 7z archives, including split volumes.
It can change a password or remove encryption without modifying the original.

Both tools are available in **Python** and **PowerShell 7.6**. You can alternate
between the two implementations on the same machine. They share archive
profiles and incremental state. Run one writer at a time.

## Install

For Python 3.12+ (3.12.10+ on Windows for ArcRePack), use
[pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html).

```text
pipx install "arctree[tar-zst]"
arctree --version
arcrepack --version
```

From 0.1.9, both tools accept `-V` as a shortcut for `--version` in Python and PowerShell.

The optional `tar-zst` extra lets you make backups without a separate
archiver. Use `pipx install arctree` if you only need the native formats.

On Windows, download `ArcTree-<version>-Windows.zip` from
[GitHub Releases](https://github.com/Prevalex/ArcTree/releases/latest),
verify its SHA-256 and extract it. To add PowerShell alongside pipx, run
the following in PowerShell from the extracted directory.

```powershell
.\Install-ArcTree.ps1 Install -Edition PowerShell
arctree-ps --version
arcrepack-ps --version
```

Omit `-Edition PowerShell` to install both Windows editions. The ZIP commands
end in `-ps` and `-py`. pipx keeps the unsuffixed names.
See [Windows installation, updates and removal](https://github.com/Prevalex/ArcTree/blob/main/docs/windows.md).

## Make your first backup

Choose an existing source directory and create an empty destination outside
it. In this example, the source is `Data` and the destination is `Backup`.

```text
mkdir Backup
arctree backup Data Backup -a tar.zst --incremental --dry-run
arctree backup Data Backup -a tar.zst --incremental
arctree status Backup
```

Repeat the backup command after changing a file. ArcTree compares two scans
of the source tree and skips unchanged archives. Use `--verify-content` to
compare SHA-256 hashes as well as sizes and timestamps. Keep both
`.arctree-state.json` and `.arctree-state.json.bak` with the archives.

**Incremental backups track the current tree.** ArcTree can replace or remove
managed archives when files change or disappear. Preview changes with
`--dry-run` and keep separate copies if you need older versions.

| Format | Backup option | Requirements |
| --- | --- | --- |
| RAR (default) | `-a rar` | RAR on PATH. ArcRePack also needs 7-Zip to read RAR |
| 7z | `-a 7z` | 7-Zip on PATH |
| ZIP | `-a zip` | PKZIP Command Line on Windows. Encrypted names require SecureZIP |
| TAR + Zstandard | `-a tar.zst` | Python `tar-zst` extra or PowerShell with `libzstd.dll`. Backup only |

## Encrypt or repack

With a supported native archiver, put `--password` after the paths for a
hidden prompt. ArcTree asks once per run. For unattended use, keep a UTF-8
password file outside both trees and pass `--password-file FILE`.

```text
arctree backup Data Backup -a 7z --password
arcrepack source.zip result.7z
arcrepack source.rar result.7z --input-password --password
```

ArcTree also accepts `--password "Example password"` from version 0.1.7.
It redacts the value in its own logs. The shell and operating system may
still record command-line arguments. Prefer the prompt or a password file.

ArcRePack verifies the new archive before publishing it. An encrypted input
keeps its password unless you request a new one or specify `--no-encryption`.

## Documentation

- [ArcTree user guide](https://github.com/Prevalex/ArcTree/blob/main/docs/arctree.md) covers grouping, exclusions, configuration, encryption, status and recovery.
- [ArcRePack user guide](https://github.com/Prevalex/ArcTree/blob/main/docs/arcrepack.md) covers conversions, volumes and metadata limits.
- [PowerShell guide](https://github.com/Prevalex/ArcTree/blob/main/ArcTree-PS/README.md) covers standalone use, interoperability and optional compilation.
- [Windows guide](https://github.com/Prevalex/ArcTree/blob/main/docs/windows.md) covers side-by-side installation and updates from GitHub Releases.
- The [development backlog](https://github.com/Prevalex/ArcTree/blob/main/TODO.md) lists proposed improvements to local checks, benchmarks and releases.
- [Документация на русском языке](https://github.com/Prevalex/ArcTree/tree/143f05ef82e5829aa07d77012af4bc30a9581fa6#readme) — снимок руководств для версии 0.1.7.

For command syntax, run `arctree backup -h`, `arctree status -h`,
`arctree archive cleanup -h` or `arcrepack -h`.

[MIT license](https://github.com/Prevalex/ArcTree/blob/main/LICENSE)
