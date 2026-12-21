# ArcTree for PowerShell 7.6

ArcTree, ArcRePack and RenameArchiveSlash run independently of Python.
You can alternate between these scripts and the [Python implementation](../README.md)
on the same system with the same paths, profiles and state.

## Run on Windows

For commands on your user PATH, run
`.\Install-ArcTree.ps1 Install -Edition PowerShell` from the repository
or extracted installer. This adds `arctree-ps`, `arcrepack-ps` and
`arctree-rename-slash-ps`. See [Windows setup](../docs/windows.md) for
side-by-side installation, updates and removal.

For source runs, start in the repository root. Replace `D:\Data` and
`E:\Backup` with your paths. Create the destination outside the source first.

```powershell
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 --version
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 --version
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup -h
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup D:\Data E:\Backup -a 7z --incremental --dry-run
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup D:\Data E:\Backup -a 7z --incremental
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 status E:\Backup --report D:\report.txt
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 archive cleanup E:\Backup --unfinished --dry-run
```

For [encryption](../docs/arctree.md#encryption), append `--password` for a
hidden prompt, `--password "Example password"` for explicit text or
`--password-file FILE` for a file. ArcTree redacts literal passwords in its
log. The original command may appear in shell history or process arguments.

For multiple sources, replace the folder with `"@D:\Config\ArcTree.lst"`.
The scripts support [exclusions](../docs/arctree.md#exclusions),
`--group-size`, `--group-depth`, `--verify-content`, `--fft`, `--rebuild`
and both naming styles. For old names containing `∕`, first run
`pwsh -File .\ArcTree-PS\RenameArchiveSlash.ps1 E:\Backup --dry-run`.
Check the plan and rerun without `--dry-run`.

### Shared state and recovery

After the first incremental run, keep using `--incremental` or a switch
that implies it. To test a switch from Python, repeat the command with
`pwsh -File .\ArcTree-PS\ArcTree.ps1` in place of `arctree` and append
`--dry-run`. Expect `[SKIP]` for unchanged archives. Test the reverse
transition the same way. `.arctree-state.lock` excludes concurrent writers.

Both implementations check generations and SHA-256 in `.arctree-state.json`
and `.arctree-state.json.bak`. Two invalid copies or a same-generation
conflict stop processing with `108`. Only a writing operation repairs the
pair or upgrades version 1. See [incremental backups](../docs/arctree.md#incremental-backups).

PowerShell rereads both copies under the write lock. It reuses a validation
result only for byte-identical data, independently of size and timestamps.
It invalidates this association before mutating state.

Before removing obsolete archives, the [planner](modules/BackupPlan.ps1)
[scans the source](modules/BackupCodec.cs) again. With `--verify-content`
both passes compute SHA-256 for selected files. The final comparison stays
strict even with `--fft`. A mismatch retains obsolete archives and returns `109`.

PowerShell checks a single `.7z.001` directly when the index has no other
candidates. The entire volume set must still match state. If a previously
recorded `.002` disappears, `--incremental --dry-run` shows `REBUILD`.

After failure, inspect `status` and the `archive cleanup --unfinished --dry-run`
plan. Add `--force` only for a confirmed stale local lock. Review and rerun
without `--dry-run`. Ambiguous data goes to
[quarantine](../docs/arctree.md#clean-up-unfinished-operations) with `manifest.json`.

### Repack an archive

```powershell
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 -h
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.zip result.7z
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.7z result.rar --input-password --password
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.7z.001 result.rar --input-password-file old.pass --password-file new.pass
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.rar result.zip --input-password-file old.pass --no-encryption
```

## Dependencies and configuration

You can copy the entire `ArcTree-PS` directory. Use `pwsh` 7.6, allow
`Add-Type` for compilation and source runs, and keep archivers on PATH
or in a trusted working directory. Windows PowerShell 5.1 can start
`ArcTree.ps1`, which forwards arguments to the installed `pwsh.exe`.

- RAR creation needs `Rar.exe`. Reading RAR for repacking needs `7z.exe`.
- 7z reading and writing use `7z.exe`.
- ZIP reading and writing use `PkZipC.exe`. Encrypted names require SecureZIP.

No Python, standalone SDK or module installation is needed.
Only `backup -a tar.zst` requires native Zstandard. Supply `libzstd.dll`
on PATH or in `%ProgramFiles%\Git\mingw64\bin` with Git for Windows.
Its architecture must match `pwsh`. Compression streams without an
intermediate TAR. For older Python archives, see
[fingerprint migration](../docs/arctree.md#tar--zstandard).

The checkout uses [ArcTree.json](../ArcTree.json) at its root.
Standalone copies look next to `ArcTree.ps1`. Choose a custom profile with
`--config FILE`. Missing files select [defaults](modules/defaults.json).
Invalid existing JSON stops the run.

### Optional DLL build

To reduce startup time in fresh processes, run once from the repository root.

```powershell
pwsh -NoProfile -File .\ArcTree-PS\Build.ps1
```

For a standalone copy, run `pwsh -NoProfile -File .\Build.ps1` from the
script directory. This creates `bin/` beside the scripts. Commands stay the
same. Rebuild in a new process after C# changes.

Keep `modules/*.cs` with the scripts. The `bin/` directory is optional.
If a DLL is missing, corrupt or incompatible with its source or runtime,
the loader compiles that helper in memory. Normal runs never write to `bin/`.
Use a trusted copy of the whole directory, including DLLs and verification files.

To force source compilation, set `$env:ARCTREE_PS_SOURCE = '1'` before starting
a new `pwsh`. Restore automatic selection with `Remove-Item Env:ARCTREE_PS_SOURCE`.
Loaded types live until process exit. The choice does not affect backup
state. See [ADR 016](../docs/adr/016-optional-powershell-build.md).

## ArcRePack compatibility and retries

See the [ArcRePack guide](../docs/arcrepack.md) for options, passwords,
volumes and metadata limits. Replace `arcrepack` with
`pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1` in its examples.

- Specify the nominal output name. The default 7z profile produces `.7z.001`.
- Encrypted input requires `--input-password-file` or `--input-password`.
  Bare `--input-password` and `--password` request hidden prompts. Explicit
  text appears in process arguments. Protection is inherited unless you
  choose a new password or explicitly request `--no-encryption`.
- Input volumes stay intact. Use `--overwrite` for the entire previous result.
  Publication follows a native test and checks of paths, sizes, encryption
  and SHA-256. On Windows a single read-only output volume blocks replacement
  before any old volume moves.
- Publication requires hard links. Multi-volume replacement is not atomic.
  Keep the reported `rollback` directory after a failed rollback.
  After a crash [inspect the volumes and lock](../docs/arcrepack.md#volumes-and-safe-retries).

| ArcRePack code | Meaning |
| --- | --- |
| `0` | Success |
| `2` | Syntax error |
| `101` | Invalid arguments or contents |
| `104` | Missing archiver |
| `105` | I/O error or lock |
| `106` | Result verification or rollback failure |
| `107` | Command too long |
| `130` | Interrupted |

## Tests

From a Git checkout, `python scripts/check_local.py test` runs the Python and
PowerShell module tests in a temporary copy. Use `python scripts/check_local.py compat`
for the cross-implementation suites. Failed runs keep their console output in
`.local-checks/`. To run individual checks directly, use the commands below.

```powershell
pwsh -NoProfile -File .\ArcTree-PS\tests\Run-Tests.ps1
python -B .\ArcTree-PS\tests\test_backup.py -v
python -B .\ArcTree-PS\tests\test_compatibility.py -v
```

The first command tests the modules without third-party packages or archivers.
Run the others in the checkout with Python 3.12.10+ or 3.13+.
`test_backup.py` alternates implementations and checks metadata, contents,
failures and recovery. TAR tests also need Python `zstandard` and the native
library. With all three Windows archivers, `test_compatibility.py` launches
PowerShell in a temporary directory and checks results with the
[Python tests](../tests/test_arcrepack.py), including all nine format pairs
with 64 KiB volumes. Missing tools skip the corresponding cases.

## Code map

[ArcTree.ps1](ArcTree.ps1) and [ArcRePack.ps1](ArcRePack.ps1) are the entry points.

- [ArchiveBackup](modules/ArchiveBackup.psm1) coordinates backups.
  [BackupState](modules/BackupState.ps1) manages state and locking.
  [BackupJobs](modules/BackupJobs.ps1) handles fingerprints and actions.
- [BackupPlan](modules/BackupPlan.ps1) takes snapshots on each pass.
  [BackupCodec](modules/BackupCodec.cs) compares them and encodes shared state.
- [ArchiveCommon](modules/ArchiveCommon.psm1) handles profiles and processes.
  [ArchiveManifest](modules/ArchiveManifest.ps1) parses listings and verifies bytes.
  [ArchiveRePack](modules/ArchiveRePack.psm1) handles conversion and rollback.

See [ADR 014](../docs/adr/014-powershell-port.md) for implementation boundaries.
