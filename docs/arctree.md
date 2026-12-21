# ArcTree user guide

[Quick start](../README.md) · [Windows setup](windows.md) · [PowerShell](../ArcTree-PS/README.md) · [ArcRePack](arcrepack.md)

ArcTree normally creates one archive per folder, containing only files directly
in that folder. It stores paths relative to the parent of the source root.
Extract all the archives to the same location to restore the layout.
ArcTree handles the main data stream of each file. NTFS alternate data
streams (ADS) are outside its scope.

Use [grouping](#group-small-subtrees) to reduce archive counts,
[incremental mode](#incremental-backups) to skip unchanged work,
[encryption](#encryption) to protect content and internal names, and
[status](#check-backup-status) or [cleanup](#clean-up-unfinished-operations)
to investigate interrupted runs. See also [exclusions](#exclusions),
[configuration](#archiver-configuration) and [logs](#logs).

## Install on Windows

Download the installer ZIP from [GitHub Releases](https://github.com/Prevalex/ArcTree/releases/latest).
Verify the checksum, extract it, open PowerShell in that directory and run

```powershell
.\Install-ArcTree.ps1 Install
arctree-py -h
arcrepack-ps -h
```

The installer adds commands ending in `-py` and `-ps` to your user PATH.
Select one installation with `-Edition Python` or `-Edition PowerShell`.
The PowerShell implementation requires PowerShell 7.6 and works independently
of Python. For portable use and optional precompilation, see the
[PowerShell guide](../ArcTree-PS/README.md).

Use `arctree --version` or `arcrepack --version` (0.1.5+) to identify the
local version, implementation and installation method without network access.
From 0.1.9, `-V` is equivalent to `--version`. Run `arctree -h` for the top-level options.
Starting with 0.1.4, run any of these standalone commands from cmd.exe
or PowerShell for a pipx installation.

```text
arctree --check-update
arctree --update
arcrepack --check-update
arcrepack --update
```

One update covers both tools in that installation. Append `-py` or `-ps` to
the command name for Windows ZIP installations. To check or update all
installations, use PowerShell (pipx 0.1.3+ or ZIP 0.1.2+).

```powershell
Update-ArcTree.ps1 -CheckOnly
Update-ArcTree.ps1
```

Use `-Edition Pipx` to restrict the operation. See [Windows setup](windows.md)
for legacy versions, prerequisites, installation from a local bundle
and removal.

## Install with pipx

Use [pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html) to install
the PyPI package in an isolated environment. Install Python 3.12 or later.
ArcRePack on Windows requires 3.12.10 or later in the 3.12 series, or 3.13+.
To set up pipx on Windows, run

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
```

On Ubuntu or Debian use `sudo apt install pipx`, or `brew install pipx`
on macOS, followed by `pipx ensurepath`. Open a new terminal.

```text
pipx install arctree
arctree -h
arcrepack -h
arctree-rename-slash -h
```

All three commands work from any directory without activating an environment.
ArcRePack is included. Choose an interpreter with e.g. `pipx install --python 3.13 arctree`.
For TAR + Zstandard support install the extra.

```text
pipx install "arctree[tar-zst]"
```

Add it to an existing installation with `pipx install --force "arctree[tar-zst]"`.
Use `pipx upgrade arctree` to upgrade from PyPI and `pipx uninstall arctree`
to remove the package and its commands. Installation and updates preserve
archive and state formats. The software uses the [MIT license](../LICENSE).

Install native archivers separately and put them on PATH. RAR (default)
uses `Rar.exe`, 7z uses `7z.exe` and Windows ZIP uses `PkZipC.exe`.
The wheel uses built-in profiles unless you pass `--config FILE`.
It ignores JSON in the caller's directory. Create the parent directory first.

```text
arctree backup --export-config D:\Config\ArcTree-work.json
arctree backup SOURCE DESTINATION --config D:\Config\ArcTree-work.json
arcrepack source.zip result.7z --config D:\Config\ArcTree-work.json
```

### Install from GitHub

With Git installed and repository access, install the current main branch.

```text
pipx install "git+https://github.com/Prevalex/ArcTree.git"
```

You can instead select a tag or include the extra.

```text
pipx install "git+https://github.com/Prevalex/ArcTree.git@v0.1.7"
pipx install "arctree[tar-zst] @ git+https://github.com/Prevalex/ArcTree.git"
```

Use `--force` to switch an existing installation to another source.
`pipx upgrade arctree` follows that source. A pinned tag stays pinned.

### Develop with pip

In the repository root, install the tools into your chosen Python environment.

```text
python -m pip install -e .
arctree -h
arcrepack -h
arctree-rename-slash -h
```

Activate the environment to find commands in `Scripts` (`bin` on POSIX).
You can also use full paths, as in this PowerShell example.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\arctree.exe backup SOURCE DESTINATION
.\.venv\Scripts\arcrepack.exe source.zip result.7z
```

An [editable install](https://pip.pypa.io/en/stable/topics/local-project-installs/#editable-installs)
picks up Python edits immediately. Keep the checkout in place and reinstall
after changing metadata, dependencies or entry points in [pyproject.toml](../pyproject.toml).
The source launchers `python ArcTree.py`, `python ArcRePack.py` and
`python RenameArchiveSlash.py` use the same modes, options and exit codes.
After installation, `python -m arctree` also works.

The base package has no third-party Python dependencies. For `tar.zst` use

```text
python -m pip install -e ".[tar-zst]"
arctree backup SOURCE DESTINATION --archiver tar.zst
```

`requirements-tar-zst.txt` defines the supported version of `zstandard`.
An editable installation looks for `ArcTree.json` in the checkout.
`--config FILE` selects a different file. Missing configuration falls
back to built-in profiles. You can export these for either tool.

```text
arctree backup --export-config D:\Config\ArcTree-work.json
arcrepack source.zip result.7z --config D:\Config\ArcTree-work.json
```

A regular `python -m pip install .` uses the same defaults as the wheel.
The wheel excludes the checkout's custom `ArcTree.json`.

### Source layout

Use `from arctree import backup, repack`. The package under `src/` contains

- [backup.py](../src/arctree/backup.py) for planning, state and the ArcTree CLI
- [repack.py](../src/arctree/repack.py) for archive conversion and its CLI
- [archive_common.py](../src/arctree/archive_common.py) for profiles and native processes
- [rename_slash.py](../src/arctree/rename_slash.py) for archive name migration

See [tests](../tests) and [design decisions](adr) (in Russian).
Root launchers are excluded from the installed modules. `2usr.cmd` performs
an editable installation in the selected Python environment. Older versions
copied files to `C:\USR\CMD\PYT`. A wrapper named `ArcTree.cmd` should call
`arctree.exe` explicitly to avoid calling itself. See [ADR 012](adr/012-src-package-layout.md).

## Repack with ArcRePack

[ArcRePack](../ArcRePack.py) converts ZIP, RAR and 7z archives and can rotate a
password while keeping the same format.

```text
arcrepack source.zip result.7z
arcrepack source.rar result.7z --input-password --password
arcrepack source.rar result.7z --input-password-file D:\Secrets\old.pass --password-file D:\Secrets\new.pass
```

It shares profiles, preserves the input and verifies the result before
publication. It never accesses backup state. With 0.1.6+ use bare password
options for hidden prompts. Explicit passwords are visible in process
arguments and may enter shell history. Files are suitable for automation.
Encrypted input keeps the old password unless you specify a new one or
`--no-encryption`. Replacing existing output requires `--overwrite`.
See [ArcRePack](arcrepack.md) and [ADR 011](adr/011-shared-archive-operations.md).

## Linux, macOS and WSL paths

Selected files use native paths such as `./Source/Docs/file` on POSIX and
`.\Source\Docs\file` on Windows. POSIX comparisons of names, masks and
exclusions are case-sensitive. `Docs` and `docs` remain distinct during lookup,
publication, status, cleanup and separator migration. Windows comparisons
ignore case. ArcTree rejects detected aliases on case-insensitive POSIX
storage before overwriting an archive. It does not probe each volume's case rules.

POSIX also tries `rar` for `Rar`, `pkzipc` for `PkZipC` and `7zz` for `7z`.
Only Windows adds `.exe`. Explicit paths are used as supplied.
External `@files.lst` lists cannot represent filenames containing line breaks.
ArcTree rejects these selections even in previews. Internal TAR supports them.

Tests on WSL2, Ubuntu 26.04 and Python 3.14 covered pip installation, CLI use,
RAR, 7z and `tar.zst` backups, reruns and encrypted RAR/7z repacking.
Use native Linux executables and Linux paths. macOS has not been tested
separately. State still restricts archive names, including `:` and `\` in
directory labels. Moving Windows state to another OS is unsupported.

ZIP/SecureZIP on WSL/Linux is unsupported. The project lacks a Linux license
for testing. Users with a licensed [PKWARE Linux build](https://pkware.my.site.com/s/article/PKZIP-SecureZIP---Installers-for-UNIX-LINUX)
can customize `archivers.zip.executable`, `arguments` and `recursive_arguments`,
pass the file with `--config` and test locally. ArcTree does not translate Linux
paths for Windows executables. Windows SecureZIP remains supported.

On NTFS under WSL (`/mnt/c`, `/mnt/d`), work directories inherit Windows ACLs
from the destination. Mode `0700` alone cannot guarantee privacy from other
Windows accounts, including for decrypted repacking data.
Check [DrvFS permissions](https://learn.microsoft.com/en-us/windows/wsl/file-permissions).

## Run ArcTree

The first argument selects `backup`, `status` or `archive`. When migrating old
scripts, insert `backup` before paths and options. There is no `restore` mode.
Each command has its own help.

```text
arctree -h
arctree backup -h
arctree status -h
arctree archive -h
arctree archive cleanup -h
```

```text
arctree backup SOURCE DESTINATION
arctree backup SOURCE DESTINATION --archiver 7z
arctree backup SOURCE DESTINATION --archiver zip --square
arctree backup SOURCE DESTINATION --archiver tar.zst
arctree backup @backup.lst DESTINATION
```

Both directories must already exist. Keep the destination outside every source
tree so the next scan excludes generated archives and logs.

By default `Source\One\Two` becomes `Source／One／Two.rar`. The separator
is FULLWIDTH SOLIDUS (`U+FF0F`). Use `-s` or `--slash` to request it explicitly.
`-b`, `--square`, `--square-brackets` and `--square_brackets` select the older
`[Source][One][Two].rar` style.

To migrate from DIVISION SLASH (`∕`, `U+2215`), stop ArcTree and run
[the migration command](../RenameArchiveSlash.py).

```text
arctree-rename-slash A:\Arc --dry-run
arctree-rename-slash A:\Arc
```

It checks all conflicts before renaming files directly under the destination.
When state exists it updates archive and volume names in both copies and
recalculates SHA-256. External renames leave stale references and trigger
rebuilds. The tool preserves contents, timestamps, source paths, `PENDING`
and settings. Work and quarantine directories retain their names and links
for recovery. Without state it only renames files. Rerun after partial failure.
Use `--force` for a stale lock from an interrupted migration. `--dry-run`
leaves files and state intact. See [ADR 007](adr/007-fullwidth-archive-separator.md).

Folders without direct files or containing only `desktop.ini` and/or `thumbs.db`
produce no separate archive. ArcTree skips `.tmp.drivedownload` and `.tmp.driveupload`.

### Source lists

Prefix a UTF-8 list file with `@`. Quote the argument in PowerShell.

```text
arctree backup @backup.lst D:\!
```

A sample `backup.lst` follows.

```text
# Main folders
C:\USR
D:\aMIR

   # Comments may be indented
D:\aLX
```

Blank lines and lines whose first non-space character is `#` are ignored.
Relative paths start at the list's directory. Normalized duplicates run once.
Before starting any archiver, ArcTree validates the list and every source,
checks destination placement and rejects archive name conflicts. A failure
prevents the entire run. Sources run in order with individual logs. The
process returns the highest exit code among the sources it processed.

## Group small subtrees

```text
arctree backup SOURCE DESTINATION --group-size 100MB --group-depth 3
arctree backup @backup.lst DESTINATION --group-size 100MiB --group-depth 3 --store-only "jpg;mp4;zip;rar;7z"
```

`--group-size SIZE` groups a directory with all descendants when their
selected files total **strictly less** than the threshold. Use a positive
whole number of bytes, decimal `KB`, `MB`, `GB` or binary `KiB`, `MiB`, `GiB`.
`100MB` means 100,000,000 bytes. This limit applies to input size only.

`--group-depth N` protects levels 0 through N inclusive. The default protects
only the root (0). With depth 3, grouping starts at level 4, such as
`aPub\MyDevices\LG_32LF650V\man` below `D:\aMIR`. This option requires
`--group-size`. Depth starts over for each root in a list.

ArcTree computes sizes bottom-up once after applying exclusions, service
directory rules, the desktop metadata rule and `file_mask`. It groups at the
highest eligible directory. For protected or larger folders, it archives
direct files separately and evaluates children independently. Empty files
are included. A tree without selected files produces no archive.

Grouping enables incremental mode. When boundaries change, ArcTree builds
and checks new groups before removing old child archives. Unchanged groups
are skipped. Only archives tracked for this source can be removed.
Untracked archives from earlier runs and previous archives after a failed
merge remain in place.

External profiles need `recursive_arguments`. Shipped settings cover RAR,
7z, PKZIP and the internal TAR backend. Omit `--group-size` for one archive
per folder. See [ADR 001](adr/001-small-subtree-archives.md).

## TAR + Zstandard

For new installations, use `pipx install "arctree[tar-zst]"`. To add support
to an existing pipx installation and try it, run

```text
pipx install --force "arctree[tar-zst]"
arctree backup SOURCE DESTINATION --archiver tar.zst
arctree backup SOURCE DESTINATION --archiver tar.zst --group-size 100MB
```

For development, use `python -m pip install -e ".[tar-zst]"`.
Python streams `tarfile` output through the native Zstandard library via
`zstandard` with no child process or intermediate TAR file. Only selected
files are stored, relative to the source's parent. A typical name is
`Source／Docs.tar.zst`.

Level **12** is the default. In the original measurements it compressed
better than 8 in similar time. Level 16 saved little more at a substantial
time cost. Streaming performance may differ from the intermediate TAR test.
Set `compression_level` (1–22) and `threads` under `archivers["tar.zst"]`
in `ArcTree.json`. Use `-1` for all detected logical CPUs, `0` for single-threaded
compression or a positive worker count. Use `--rebuild` to apply changes to
otherwise unchanged archives.

Incremental mode is automatic. A changed folder or group is rebuilt under
`.arctree-work-*`. ArcTree checks the source again before replacing the old
archive. On error or interruption the previous archive and a `pending` record
remain for the next run. Preview, exclusions, lists, status and cleanup work
as with other formats.

The output is PAX TAR in a Zstandard frame with a checksum. File links are
read as file contents. Empty directories, split volumes, encryption, NTFS
streams, Windows ACLs and creation/access times are not preserved.
`volume_size_bytes` has no effect. `--store-only` produces a warning and is ignored.
See [ADR 009](adr/009-internal-tar-zstd.md).

**Migrating older state.** The shared fingerprint no longer depends on the
Python library installation path or time. First run the new Python version
incrementally in the original environment. It recognizes and updates old
fingerprints even for skipped archives. Switching directly to PowerShell
may cause a one-time rebuild. A dry run previews the plan without migrating.
External archiver rules remain unchanged.

## Incremental backups

Use `--incremental` to skip folders whose files and archives are unchanged.

```text
arctree backup @C:\usr\cmd\ArcTree.lst D:\Backup --incremental
arctree backup SOURCE DESTINATION --rebuild
arctree backup SOURCE DESTINATION --incremental --verify-content
arctree backup @C:\usr\cmd\ArcTree.lst D:\Backup --incremental --fft
```

| Option | How ArcTree decides what changed |
| --- | --- |
| `--incremental` | Compares names, sizes and exact `mtime_ns` timestamps. Replacing content while preserving these values can go undetected. |
| `--verify-content` | Also compares SHA-256. Every selected file is read, including on the second scan. |
| `--fft` | Accepts modification time differences of **less than two seconds** against saved state for source and archive files, like Robocopy `/FFT`. |
| `--rebuild` | Recreates every selected archive from the source. |

All four options enable incremental mode. With `--fft`, two seconds exactly
counts as a change. Names, sizes and any enabled hashes must still match.
Skipped entries keep their old timestamps so rounding errors cannot accumulate.
Checks within the current run remain strict. Add `--verify-content` if a
same-size edit within the tolerance must be detected. Enabling `--fft` alone
does not force a rebuild or require a state migration.

### State and recovery

`.arctree-state.json` in the destination tracks the absolute source path,
archiver, naming style, command settings and archive metadata. Different
archivers and naming styles have separate records. ArcTree rejects conflicting
archive names across runs. Removing a source from an `@` list leaves its
archives in place.

Both implementations index destination names once per source and update
the in-memory index as volumes are replaced or removed. They still check
metadata on disk. Avoid adding or renaming volumes during a run.

Every checkpoint writes the **same latest generation** to
`.arctree-state.json` and `.arctree-state.json.bak`. Both include pending
operations, a generation number and SHA-256 over the state data. Each write
uses a temporary file, a flush to disk and atomic replacement. The mirror
provides no historical rollback.

ArcTree validates both copies and selects the newest valid generation.

- A missing, corrupt or stale copy triggers a warning. A writing incremental
  backup repairs the pair before starting the archiver. `status` and
  `--dry-run` only read it.
- If no existing copy is valid or the same generation has conflicting data,
  ArcTree exits with `108` before updating or deleting archives.
- Version 1 state gives a warning about missing SHA-256. The next incremental
  backup upgrades it to version 2 even if every job is skipped.

The checksum detects corruption. Back up the storage device separately.
See [ADR 004](adr/004-state-integrity-and-redundancy.md).

**Once either state file exists, the entire destination requires incremental
mode.** A normal backup, even a preview, exits with `101` before creating a log
or launching an archiver. This applies across sources, formats and naming
styles, even if a state file is empty or damaged. Repair state errors separately.
Grouping, encryption and the TAR backend also satisfy the mode requirement.

You can adopt an existing destination without state. On the first incremental
run ArcTree rebuilds existing archives for selected nonempty folders to
establish known contents. It cannot infer ownership of archives from folders
that disappeared before tracking began. Those files remain untouched.
See [ADR 003](adr/003-backup-mode-protection.md).

### What a repeat run does

| Observation | Action |
| --- | --- |
| Folder and archive both match | Skip (`[:==]`). Encrypted archives first require a header access check. |
| New or changed files suitable for update | Update a temporary copy of the archive. |
| Deleted, renamed or newly excluded files | Rebuild the archive. |
| Changed internal paths, incompatible options, missing or modified archive | Rebuild. |
| Changed file with unchanged size or an equal/earlier timestamp | Rebuild so the external archiver cannot miss it due to timestamp precision. |
| Changed inputs for split volumes, even a single `.7z.001`, encrypted archives or `tar.zst` | Rebuild the whole set. |
| Only known compression settings changed | Wait until the next necessary update or creation. |
| Tracked folder removed, empty or excluded | Remove its archive (`[:--]`) only after processing and rechecking the entire source successfully. A traversal error prevents removal. |

Updates and rebuilds run in `.arctree-work-*` on the same volume. Allow space
for a copy of the previous archive and the new output. Success replaces
the archive and its volumes. Archiver errors or concurrent source changes
retain the previous archive and leave the job unfinished. ArcTree checkpoints
each successful folder atomically. Rerunning skips completed, unchanged work.

### Compression settings and 7z

For standard RAR, PKZIPC and 7z profiles, changing compression level,
dictionary, threads or solid block size alone leaves unchanged archives
intact. Existing entries retain the decoding settings stored in the archive.
The same rule covers recognized output, time and link options. Use
`--rebuild` to apply a new profile to every entry. The legacy NTFS streams
switch is recognized only for state compatibility. Changes to `--store-only`
still force rebuilds. Unknown options are compared strictly because they
may affect paths, encryption or selection.

7z can update solid archives by repacking affected blocks. This can be slow
without requiring an ArcTree `REBUILD`. Volume sets cannot be updated in
place, even when only `.7z.001` exists. A profile-only change leaves them intact.

Legacy state contains only a full-command hash. ArcTree migrates recognized
standard commands without repacking when paths are compatible. Ordinary
7z archives created with the older mask and no `-spf` need one rebuild to
restore the source directory prefix. This is independent of compression level.
Older 7z groups created with explicit lists and `-spf` are retained.
Unrecognized hashes trigger a safe rebuild. Use `--rebuild` to repair paths
in archives without state. See [ADR 008](adr/008-compression-profile-compatibility.md).

### Interruptions and work directories

Before starting an archiver, ArcTree records the work directory and target
archive name in `work_directories`. Failed attempts stay associated with
their target. The last checkpoint may still reference an already removed
directory. Cleanup drops these references without requiring a dedicated
checkpoint during backup. Obsolete archives with surviving work directories
retain a pending record for `archive cleanup`.

On Windows, new work directories and archives inherit the destination ACL.
POSIX requests `0700` for work directories, subject to filesystem rules
including WSL ACL inheritance. Repair restrictive ACLs from older releases
separately. New inheritance settings apply only to new objects.

Exit code `108` indicates a state or file operation error. Code `109`
indicates source changes during the run. Two scans cannot guarantee a
point-in-time filesystem snapshot.

All writing backups and cleanup share `.arctree-state.lock`. A second writer
receives `108` with the lock path, owner PID and recovery guidance. A normal
backup in a destination without state keeps only this temporary lock.
For a lock left after a crash or reboot see [cleanup](#clean-up-unfinished-operations).

**Inspect `previous` in any surviving `.arctree-work-*` directory before
discarding it.** It may hold old volumes. ArcTree rolls back ordinary
replacement errors, but a multi-volume replacement cannot be atomic as a set.
Power loss can require manual recovery.

On Windows, Ctrl+C or Ctrl+Break requests cancellation with a brief message
and code `130`. ArcTree stops and waits for the archiver, closes logs and
releases its lock. Repeated interrupts are ignored during shutdown.
Incremental checkpoints survive. The interrupted job keeps `PENDING` and
its workspace for retry or cleanup. Inspect `previous` if publication
was interrupted. Normal mode writes directly to the destination, so check
the affected archive. Interrupted cleanup follows the same destination
and quarantine rules as a file error.

### Cloud storage

OneDrive, iCloud and similar providers may expose metadata for files whose
contents are still remote. RAR code `6` (`File open error`) with
`The cloud file provider is not running.` indicates a source access problem.
Start the client, make files available locally, wait for downloads and retry.
For OneDrive see [Always keep on this device](https://support.microsoft.com/en-us/onedrive/save-disk-space-with-onedrive-files-on-demand-for-windows).
An incremental failure retains the last successful archive and pending work.

An `@...\files.lst` argument is a normal temporary selection list. ArcTree
removes it after the archiver exits. Look for `[:=0]` or `[:!E]` on the next
result line. The console shows native diagnostics. The log records the
command and final code without copying the entire native output.

## Encryption

Choose one method after the source and destination paths. Each enables
incremental backup and encrypts both contents and internal names.
One password covers the whole run, including every root in an `@` list.

| Method | Option |
| --- | --- |
| Hidden terminal prompt | `--password` |
| Literal command-line argument | `--password "Example password"` |
| UTF-8 file | `--password-file D:\Secrets\backup.pass` |

```text
arctree backup SOURCE DESTINATION --password
arctree-ps backup SOURCE DESTINATION --password "Example password"
arctree backup SOURCE DESTINATION --password-file D:\Secrets\backup.pass
arctree backup SOURCE DESTINATION --archiver 7z --password-file D:\Secrets\backup.pass
arctree backup SOURCE DESTINATION --archiver zip --password-file D:\Secrets\backup.pass --fips
```

Use a prompt for interactive work. Redirected input cannot provide a hidden
prompt. Use a password file for automation. **A literal password may appear
in shell history and operating system process logs.** ArcTree replaces the
value with `[hidden]` before formatting its own console and log headers,
including previews. Use `--password=-example1` for a leading dash.
An empty `--password=` is invalid.

All methods require 8–127 characters without control characters, at most
127 UTF-16 code units. Some emoji use two units. Keep the password file
outside all source trees and the destination. ArcTree reads it once before
backup, accepts a UTF-8 BOM and strips one final line break. Leading and
trailing spaces are significant. On Windows both system ANSI and OEM code
pages must be UTF-8 for non-ASCII passwords. Otherwise use ASCII to avoid
changes during transfer to native tools.

| Archiver | Encryption options |
| --- | --- |
| RAR 5 | `-ma5 -hp`, AES-256 |
| 7z | `-t7z -p -mhe=on`, AES-256 |
| SecureZIP / PkZipC | `-passphrase -cryptalgorithm=AES,256 -cd=encrypt` |
| `tar.zst` | Unsupported. Fails before backup starts. |

ArcTree recognizes `Rar`, `7z`, `7zz` and `PkZipC`, including full paths
and `.exe`. Profiles must use their native `rar`, `7z` or `zip` extension.
Encrypted RAR and 7z output forces the corresponding native format.

ArcTree passes the secret to the archiver via stdin without a shell,
environment variable or temporary password file. It stores neither the
secret nor a password hash in the configuration, archiver command, log or
state. The invocation log includes the path of a supplied password file.
Known raw password and encryption switches in `arguments` or
`recursive_arguments` are rejected.

RAR interprets `-hp@password.txt` as the literal password `@password.txt`.
ArcTree reads the file itself and uses bare `-hp`. For 7z reads and tests
it omits `-p` because a bare switch there means an empty password.
Even though SecureZIP accepts `-passphrase=@FILE`, ArcTree uses stdin
and never sends the password file path to the archiver.

`--fips` requests `-FIPSMode=enabled` only for SecureZIP and requires a
password. It constrains the cryptographic module while retaining AES-256.
It does not certify the entire backup process. SecureZIP checks availability
and policy. A failure stops the operation without a weaker fallback.

Enabling encryption rebuilds selected archives. Changed encrypted archives
are rebuilt in staging. Each new result must pass a full `t` or `-test` with
the same password before publication. Failure retains the previous archive
and a pending record. A regular rerun checks access to stored encrypted
headers before processing each source. A wrong password stops that source
with `108`. This access check does not verify every byte of older archives.

### Change or remove a password

Supply the new password with `--rebuild`. Rebuilding from source does not
require the old password. The second example explicitly removes encryption.

```text
arctree backup SOURCE DESTINATION --password-file D:\Secrets\backup.pass --rebuild
arctree backup SOURCE DESTINATION --no-encryption --rebuild
```

Without a password, an attempt to replace or remove tracked encrypted
archives, even for newly empty folders, exits with `101`. If rotation only
partly succeeds, repeat with `--rebuild` until complete. Sources omitted from
an `@` list are left alone.

`--dry-run` validates password format and saved policy without launching the
archiver, checking old passwords or writing files. `status` and `archive cleanup`
need no password. `--export-config` rejects `--password`, `--password-file`,
`--no-encryption` and `--fips`.

**External archive names, logs and state remain visible**, including source
paths, sizes and metadata. Version 2 state keeps the same layout. Encrypted
`settings` strings carry the public prefix `encrypted-v1:`. Avoid writing
with older tools that do not understand this marker. Encryption covers only
selected archives for current sources. Untracked archives, old workspaces
and quarantine are untouched.

Use SecureZIP to recover ZIPs with encrypted central directories. 7-Zip
25.01 could not open them in testing. Use compatible RAR and 7z readers.
Verify restored files before deleting any backup. See [ADR 010](adr/010-archive-encryption.md).

## Preview a backup

```text
arctree backup SOURCE DESTINATION --incremental --dry-run
arctree backup @backup.lst DESTINATION --group-size 100MB --group-depth 3 --dry-run
arctree backup SOURCE DESTINATION --rebuild --dry-run
```

`--dry-run` prints a plan and totals. It leaves archives, state, logs,
workspaces, lists and locks untouched and never starts the archiver.
It uses the same source lists, filters, masks, naming, grouping,
`--store-only`, `--fft` and `--verify-content` rules as a real backup.

| Marker | Planned action |
| --- | --- |
| `CREATE` | Create a missing archive. |
| `UPDATE` | Ask the archiver to update an existing archive. |
| `REBUILD` | Recreate it after deletions, incompatible settings, pending work or another rebuild condition. |
| `SKIP` | Keep an unchanged folder and archive in incremental mode. |
| `REMOVE` | Remove obsolete tracked files and state, or just state if the files are gone. |

Incremental previews explain each action and count added, changed and removed
source files. Removals require successful backup and a final tree check.
Untracked archives are never authorized for removal by a plan.
A source change during planning returns `109` and suppresses planned removals.

A preview alone does not enable incremental mode. Add `--incremental` or
an option that implies it to compare against state. In normal mode every
selected folder goes to the archiver, which decides whether `UPDATE` changes
the file. An empty plan returns `0`.

Both directories and any required executable must be accessible. The executable
path and modification time contribute to the settings fingerprint.
An existing `.arctree-state.lock` blocks the preview and remains in place.
Read or state errors return `108`. `--export-config` is incompatible.
A preview does not check archive contents or CRCs. Changes to files or
settings may alter the subsequent backup.

## Check backup status

`status` needs only the destination. Sources and installed archivers may
be unavailable.

```text
arctree status D:\Backup
arctree status D:\Backup --report D:\Reports\arctree-status.txt
arctree status D:\Backup --config D:\Config\ArcTree-work.json --fft
```

ArcTree checks top-level archives, all tracked sources, archivers and naming
styles, and both state copies. It groups `.partN.rar`, `.7z.001` and `.zNN`
volumes by archive. Standard RAR, ZIP and 7z extensions are always recognized.
Configuration and saved state identify other formats. Work directories,
logs and unrelated files are ignored.

| Problem | Meaning |
| --- | --- |
| `UNTRACKED` | Archive exists without a state record. |
| `MISSING` | A tracked archive or volume is missing. |
| `CHANGED` | Size or modification time differs. |
| `EXTRA` | Additional volumes or files belong to the same family. |
| `PENDING` | The last operation did not finish. |
| `UNVERIFIED` | The record lacks archive metadata. |
| `UNREADABLE` | File metadata could not be read. |
| `CONFLICT` | Multiple state entries claim the same archive or volume. |

`UNTRACKED` says nothing about damage or whether a file is needed. With
no state, all recognized archives are untracked. If both existing state
copies are unusable, the command fails to avoid a misleading report.

`STATE_RECOVERED` means the mirror was used. `STATE_COPY_MISSING`,
`STATE_COPY_INVALID` and `STATE_COPY_STALE` identify copy problems.
`STATE_UNPROTECTED` means legacy state without SHA-256. One good copy
allows checks to continue. A writing incremental backup repairs the pair.

The check covers presence, size and `mtime_ns` only. It does not read
archive contents, check CRCs or compare with the current source.
`--fft` tolerates time differences under two seconds with exact sizes.
`LOCK_PRESENT` means an active or interrupted operation may affect the report.

`--report FILE` also writes the console text in UTF-8. Create the parent first.
An existing text report is overwritten. Archives and state files cannot be
report targets. The command leaves archives, locks and state unchanged.

Exit codes are `0` for no issues, `1` for archive problems, state warnings
or a lock, and `108` for state, directory read or report write errors.
Normal path and argument errors keep their usual codes.
See [ADR 002](adr/002-command-modes-and-status.md).

## Clean up unfinished operations

Cleanup needs only the destination. The `--unfinished` selector is mandatory.
Preview before making changes.

```text
arctree archive cleanup DESTINATION --unfinished --dry-run
arctree archive cleanup DESTINATION --unfinished
```

If a crash left a lock, inspect the owner before adding `--force`.

```text
arctree archive cleanup DESTINATION --unfinished --force --dry-run
arctree archive cleanup DESTINATION --unfinished --force
```

`--force` can reclaim `.arctree-state.lock` only when its owner PID no longer
exists. Check that any child archiver has also exited. ArcTree checks only
its own PID. New locks include the computer name. Legacy PID-only locks
are treated as local, so verify the originating computer for a shared drive.

Active or reused PIDs, unknown owners, access failures, a different host
and busy system locks all block cleanup with `108`. Remove a malformed
or unreadable lock manually only after confirming that no backup or archiver
is running on the owner machine.

`--force --dry-run` prints `[UNLOCK]` without changing the lock. A real run
rechecks ownership under an OS lock and claims the same file. Within ArcTree,
only `archive cleanup` accepts `--force`. State validation, archive ownership
and quarantine rules still apply. See [ADR 006](adr/006-stale-lock-recovery.md).

| Action | Effect |
| --- | --- |
| `FORGET` | Drop a `PENDING` record whose archive files are gone. |
| `KEEP` | Retain the last successful archive when all recorded files match, clear `PENDING` and quarantine extra volumes. |
| `QUARANTINE` | Move unfinished files aside, then remove the record. Used when metadata is missing or the previous set is incomplete or changed. |
| `WORK` | Handle leftover workspaces or clear stale references while preserving published archives. |
| `REPAIR_STATE` | Restore both state files from a validated copy or upgrade legacy state. |
| `LEAVE` | Leave conflicting records or workspaces with no recorded association in place. |

Confirmation of a successful archive compares names, sizes and exact `mtime_ns`,
without reading contents or CRCs. `MISSING`, `CHANGED` and `UNTRACKED` alone
do not authorize archive cleanup. Missing metadata does not prove corruption.

Cleanup preserves doubtful files under `.arctree-quarantine-<id>/archives`.
It moves associated workspaces intact, including `previous`, into `work`.
The quarantine contains `manifest.json` with SHA-256, original state, observed
metadata and move paths. Earlier quarantines stay intact. No automatic restore
or deletion occurs.

The preview lists exact paths, associated workspace contents and state changes.
It creates no locks, logs, quarantine or state. Each run chooses a fresh
quarantine ID. A real run takes the shared backup lock, rechecks the inventory
before moving files and checkpoints each record after all its planned moves
succeed. Only then can it drop a record or clear `PENDING`.

After failure, some files may already be in quarantine. Incomplete moves
retain the record. If a subsequent state write fails, normal generation
selection applies. Check the reported path and manifest, then rerun cleanup.
Older unassociated workspaces may contain the last good copy in `previous`
and stay in place. Links and junctions cannot serve as owned archives or
workspaces. Cleanup does not traverse links inside a directory moved as a unit.

A completed plan or cleanup returns `0`. Warnings about items left in place
return `1`. Lock, state or file errors return `108`. Cleanup requires a
validated copy of state. See [ADR 005](adr/005-unfinished-archive-cleanup.md).

## Exclusions

Each source root can have a UTF-8 `.arctreeignore`. Add shared rules with

```text
arctree backup @backup.lst D:\Backup --exclude-from common.ignore
```

The two sets of rules combine relative to each source root. Nested
`.arctreeignore` files do not supply rules. A BOM is accepted. ArcTree
validates all rule files before archiving and rejects missing explicit files.

```gitignore
# Files in any directory
*.tmp
desktop.ini
Thumbs.db

# Whole directories anywhere in the tree
.git/
__pycache__/

# Directory directly below the source root
/cache/

# Files in build and its subdirectories
build/**/*.log
```

Use `/` as the separator. Rules support the following patterns.

- `*` and `?` match within a path component. `**` spans any number of directories.
- A leading `/` anchors the pattern to the root. A trailing `/` selects directories.
- A name without a separator matches at any depth. An internal separator
  makes the path relative to the source root.
- Matching ignores case on Windows and respects it on POSIX.
- Whitespace at both ends is stripped. Blank lines and lines starting with
  `#` after trimming are ignored.
- Re-inclusion with `!` is an error. Escaping and classes like `[abc]` are unsupported.

ArcTree never descends into excluded directories or passes excluded files
to the archiver. A folder with every file excluded gets `[:..]`. Add
`.arctreeignore` as a rule to exclude the rules file itself. Rules select
the current input. Normal updates can retain previously archived files.
See [incremental decisions](#what-a-repeat-run-does) for tracked deletions.

## Store already compressed files

```text
arctree backup SOURCE DESTINATION --store-only "jpg;jpeg;mov;mp3;mp4;rar;zip;7z"
```

`--store-only LIST` (also `-store-only`) passes the archiver's list syntax
unchanged. RAR accepts semicolon-separated extensions without dots or masks
like `"*.jpg;*.mp4;*.zip"`. ArcTree concatenates the list with the `-ms`
prefix as one argument. Quote it to protect separators and wildcards from
the shell, including PowerShell.

The default RAR profile supports this option. ZIP and 7z have
`store_only: null`. Unsupported profiles emit one warning on stderr and
continue with normal settings without changing the exit code. An empty
list is invalid. In incremental mode adding, changing or removing the list
rebuilds selected archives. Reusing the same list allows skips.

## Archiver configuration

[archive_common.py](../src/arctree/archive_common.py) defines commands,
extensions, masks and exit messages. Source and editable Python installations
use the checkout's [ArcTree.json](../ArcTree.json) by default. Installed
commands use built-in profiles unless given `--config`. An existing JSON file
replaces the whole configuration. A missing file selects built-in defaults.
Unreadable or invalid files produce errors.

The default **Normal** settings come from PeaZip profile tests on 2026-11-05.

| Format | Compression settings |
| --- | --- |
| ZIP (PKZIPC) | `-deflate64 -level=5` |
| 7z | `-m0=LZMA2 -mmt=on -mx5 -md=32m -mfb=32 -ms=8g -mqs=on` |
| RAR | `-m3 -ma5 -md32m -htc` |
| TAR + Zstandard | `compression_level: 12`, `threads: -1` |

`-ms=8g` limits input per solid block, independently of memory and volume
size. 7z also records creation and access times. RAR stores all three times.
RAR profiles omit `-os` on every platform. Remove it from both argument
lists in custom profiles and use `--rebuild` to remove previously stored
NTFS streams. ArcTree never rewrites custom JSON automatically.

ArcTree controls recursion and output names. It omits RAR `-ep1` and PKZIPC
`-path=relative` to retain paths relative to the source's parent. Incremental
jobs use their own temporary directory instead of the benchmark's `-w`.
The 7z profile omits `-bse0` to keep error output enabled. See
[compression compatibility](#compression-settings-and-7z) for profile changes.

### Export and edit profiles

```text
arctree backup --export-config D:\Config\ArcTree-work.json
```

Choose a path outside the pipx environment so upgrades keep your changes.
With no filename, export defaults to the checkout root or the installed
package directory. Export never runs backup or overwrites an existing file.
Edit the result and select it explicitly.

```text
arctree backup SOURCE DESTINATION --config D:\Config\ArcTree-work.json
```

Set `volume_size_bytes` once for all occurrences of `{volume_size_bytes}`.
Each entry under `archivers` has the following fields.

| Field | Meaning |
| --- | --- |
| `backend` | `command` by default, or the internal `tar.zst` writer. |
| `executable` | Program name or path. |
| `extension` | Output extension without a dot. |
| `arguments` | Arguments before the archive name and file mask. |
| `recursive_arguments` | Complete replacement argument list for exact UTF-8 file lists in ordinary folders and groups. Supports the volume placeholder. |
| `file_mask` | Selection mask for files directly in each folder. |
| `nothing_to_do_code` | Native code for no work, or `null`. |
| `store_only` | Nonempty prefix such as `"-ms"`. ArcTree appends the list without spaces. Missing or `null` disables support. An empty string or another type is invalid. |
| `exit_codes` | Messages for known native exit codes. |

The internal backend uses `extension`, `file_mask`, `compression_level`
and `threads`. It needs no executable, argument lists or native code fields.
It rejects nonempty argument lists and a configured `store_only` prefix.

### How file lists work

Missing or null `recursive_arguments` disables grouping and leaves normal
mode to enumerate names on the command line with length checks.
When present, this field selects an exact `@files.lst` with one native
path per line, UTF-8 without BOM or quotes. External lists reject CR or LF
in names before writing. The list preserves exclusions, avoids excessive
command length and, with 7z `-spf`, retains the source prefix lost by
ordinary masks. ArcTree creates the list outside the source and removes
it after the archiver exits, including on error.

Configure the archiver to use explicit paths without searching for descendants.

- RAR uses `-r-` and `-scfl`.
- 7z uses `-r-`, `-scsUTF-8` and `-spf`. Omit the legacy `-x!*\`.
- PKZIP uses `-UTF8` and `-path=current`.

Avoid `-r` and `-recurse`. PKZIP with recursion can find same-named files in
excluded subdirectories that are absent from the list. Supported profiles
apply `--store-only` to both argument lists.

See “Compressing Files in Subdirectories” and “How PKZIP Builds a .ZIP File”
in `pkzipc.pdf` next to `pkzipc.exe` (usually `C:\Program Files\PKWARE\PKZIPC\pkzipc.pdf`).
`pkzipc -help` covers individual commands and switches.

Windows permits 32,767 UTF-16 code units including quotes, escapes and the
terminating NUL. Exceeding that limit returns `107` with actual and maximum
lengths before launch. A preview checks length without creating lists or workspaces.

## Logs

ArcTree writes UTF-8 logs in the destination.

| Marker | Meaning |
| --- | --- |
| `[:>>]` | Start of a source tree and the invocation with any literal password redacted. |
| `[:->]` | Folder processing starts. `Update` modifies an archive, `Rebuild` creates a fresh one. |
| `[:=>]` | Archiver command before launch. |
| `[:==]` | Incremental skip. File and archive metadata and relevant settings match. |
| `[:=0]` | Archiver success. |
| `[:!E]` | Warning or error with code `E`. |
| `[:._]` | Empty folder. |
| `[:..]` | Ignored folder. |
| `[:<<]` | Source tree completed successfully. |
| `[!<<]` | Completion with warnings or errors. |

Before `[:=>]`, `Command input:` reports `list-file`, `arguments` or `mask`,
explicit file counts and UTF-16 command length including NUL. Windows also
shows the limit. Previews show these details using calculated temporary paths.

Encrypted commands contain only public switches. The secret goes to stdin.
`Checking encrypted archive with the supplied password` means the new
archive is undergoing a full test before replacement. ArcTree also checks
for a regular result or split volumes such as `.7z.001` and `.part1.rar`.

## Tests and packaging

Run the standard suite without installing external archivers.

```text
python -m pip install -e .
python -m unittest discover -s tests -v
```

For an isolated pip test, allow access to a package index for build tools
and `zstandard`. This test installs the project in a temporary environment,
checks all three commands outside the checkout, verifies the base dependencies
and tests a real backup after installing `.[tar-zst]`.

```powershell
$env:ARCTREE_TEST_INSTALL = '1'
python -m unittest discover -s tests -p test_installation.py -v
Remove-Item Env:ARCTREE_TEST_INSTALL
```

Without this opt-in, ordinary tests install nothing. To build a wheel and sdist, run

```text
python -m pip install build
python -m build
```

Build from a Git checkout or a generated sdist. The Git tag determines the
version (`v0.1.7` gives `0.1.7`). No manual metadata edit is needed. A tag
push runs CI, TestPyPI upload, installation checks, PyPI upload and the
GitHub release with the Windows ZIP. See the [publishing guide](publishing.md)
in Russian. The sdist includes sample JSON, documentation, tests and workflows.
It excludes archiver binaries, local lists and test archives.

Real TAR tests require the optional dependency. The missing-dependency test
always runs. Encryption tests cover secret handling, protection against
implicit decryption, repeated runs and retention after errors. With the
corresponding Windows archivers, tests also create and restore encrypted
split archives and reject wrong passwords. See [ArcRePack tests](arcrepack.md#tests)
for format combinations and Linux coverage.
