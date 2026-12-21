# ArcRePack user guide

[Quick start](../README.md) · [ArcTree](arctree.md) · [Windows](windows.md) · [PowerShell](../ArcTree-PS/README.md)

ArcRePack converts one ZIP, RAR or 7z archive and all its volumes to a new
archive. It preserves regular file contents, relative paths and empty
directories without adding an enclosing directory. Windows supports all nine
source/result pairs, including same-format password changes. WSL/Linux
supports RAR and 7z. The Python module `arctree.repack` runs independently
of the backup workflow. It never reads or changes incremental state.

## Requirements

Use Python 3.12+ with no additional Python packages. On Windows use
3.12.10+ in the 3.12 series, or 3.13+, for private work directories created
with mode `0700`. Alternatively use the standalone PowerShell 7.6 edition.

After [pipx installation](arctree.md#install-with-pipx), run `arcrepack`
from any directory. For source runs use `python ArcRePack.py`.
For the PowerShell installation use `arcrepack-ps`. The options match.

`arcrepack --version` or `arcrepack -V` (0.1.9+) identifies the running copy.
On Windows, `arcrepack --check-update`
and `arcrepack --update` [check and update](windows.md#update-from-github-releases)
ArcRePack and ArcTree together for that installation.

| Format | Read and verify | Create |
| --- | --- | --- |
| ZIP on Windows | PkZipC, with SecureZIP for encrypted names | PkZipC / SecureZIP |
| RAR | 7z or 7zz | Rar |
| 7z | 7z or 7zz | 7z or 7zz |

Put all three native tools on PATH for every Windows combination.
On WSL/Linux use native `rar` and `7z` or `7zz`.
ArcRePack uses the shared `zip`, `rar` and `7z` profiles, including compression
and volume size. Editable Python installs read the repository's `ArcTree.json`.
Choose another JSON with `--config FILE`. Missing JSON selects the built-in
profiles. Use native profiles with the corresponding extension and
`recursive_arguments` for an exact file list. ArcRePack copies the whole
archive regardless of `file_mask` or ArcTree exclusions. Verification detects
custom profiles that drop or rename selected files.

SecureZIP archives with encrypted central directories require PkZipC.
7-Zip 25.01 could not read them. ArcRePack never silently removes protection
or substitutes a different format. Testing covers Windows and native RAR/7z
on WSL2. Linux SecureZIP is unsupported. Licensed users must configure
and test their own executable, options and listing format.
See [Linux and WSL paths](arctree.md#linux-macos-and-wsl-paths).

## Commands

Create the destination directory first. The result extension selects the format.

```text
arcrepack -h
arcrepack source.zip result.7z
arcrepack source.7z result.rar --config D:\Config\ArcTree-work.json
arcrepack source.rar result.zip --password-file D:\Secrets\new.pass
arcrepack source.rar result.7z --input-password-file D:\Secrets\old.pass --password-file D:\Secrets\new.pass
arcrepack source.7z changed.7z --input-password-file D:\Secrets\old.pass --password-file D:\Secrets\new.pass
arcrepack source.zip decrypted.zip --input-password-file D:\Secrets\old.pass --no-encryption
arcrepack source.rar encrypted.zip --input-password-file D:\Secrets\old.pass --fips
arcrepack source.zip result.7z --overwrite
```

## Passwords

Since 0.1.6 you can choose one input method independently for each archive.
Place bare password options after both paths.

| Method | Source archive | New archive |
| --- | --- | --- |
| Hidden terminal prompt | `--input-password` | `--password` |
| Literal text | `--input-password "Old example"` | `--password "New example"` |
| UTF-8 file | `--input-password-file old.pass` | `--password-file new.pass` |

```text
arcrepack source.rar result.7z --input-password --password
arcrepack source.rar result.7z --input-password "Old example" --password "New example"
arcrepack-ps source.zip result.7z --input-password-file old.pass --password
```

If both passwords are requested, enter the source password first.
A hidden prompt requires a terminal. Use files with redirected stdin.
Empty `--password=` is invalid. For a leading dash use `--password=-example1`
or `--input-password=-example2`.

**Explicit passwords are visible in process arguments and may appear in
shell history.** Shells can also expand special characters. Prefer prompts
for interactive work. The result password is never used to open the input.

| Input | Result option | Output |
| --- | --- | --- |
| Plain | None | Plain |
| Plain or encrypted | `--password-file` or `--password` | New password, including encrypted names |
| Encrypted | No new password | Existing password, including encrypted names |
| Encrypted | `--no-encryption` | Explicitly decrypted |

Encrypted input always needs `--input-password` or `--input-password-file`,
including when removing encryption. Mixed plain and encrypted entries
produce an entirely encrypted result unless you explicitly remove protection.
`--fips` requires encrypted ZIP output and accepts an inherited password.
A SecureZIP refusal stops the operation. `--no-encryption` conflicts with
a new password and with `--fips`.

The [ArcTree encryption rules](arctree.md#encryption) cover length, encoding
and native algorithms. Password files are read before writing and cannot
be input or existing output volumes. ArcRePack passes passwords to child
archivers only via stdin, without recording them in configuration, logs
or temporary files. It suppresses native diagnostics and displays progress
and the published path.

## Volumes and safe retries

Keep every part together. Supported sets include `.7z.001`,
`.part1.rar` or `.part01.rar`, legacy `.rar` plus `.r00`, and `.z01` plus
`.zip`. Supply any volume or the nominal name, even `source.7z` when only
`source.7z.001` exists. ArcRePack selects the correct starting volume.
ZIP uses the final `.zip`. Mixed numbering schemes, duplicate numbers
and gaps are rejected. Reading data also detects missing final volumes.

Always specify `result.7z`, `result.rar` or `result.zip` without a part
number. The shared `volume_size_bytes` controls new volumes. Even small
7z archives normally produce `.7z.001`.

The original set stays intact. Source and result cannot overlap, including
through hard links. Existing output volumes block publication unless you
pass `--overwrite`, which replaces the entire previous set after verification,
including surplus volumes. `.result.ext.arcrepack.lock` prevents concurrent
writers to the same name.

### Verification and recovery

1. ArcRePack requests a private `.arcrepack-*` directory under the output
   directory, copies the input volumes there and validates the listing.
   Under WSL on NTFS (`/mnt/c`, `/mnt/d`), inherited Windows ACLs can expose
   decrypted files to other users despite `0700`. Choose suitable destination
   permissions and DrvFS settings.
2. The archiver streams individual files via stdout. ArcRePack builds paths
   from the validated list and checks extracted sizes and CRCs.
3. It writes and natively tests the new archive, reads it back and compares
   the tree, sizes, encryption and SHA-256 of each file.
4. It publishes only a verified set. The filesystem must support hard links
   to avoid overwriting a file that appears during publication.

Errors and Ctrl+C preserve the input, restore previous output volumes and
remove temporary plaintext. If rollback itself fails, ArcRePack reports the
retained `rollback` path and leaves the workspace for manual recovery.

Publishing multiple volumes cannot be atomic as a set. After power loss or
forced termination, inspect `.arcrepack-*/rollback`, restore the previous
set and remove leftover work files. Remove the lock only after confirming
the previous process has stopped. Retry the same command. Recovery requires
no backup state or backup settings.

## What transfers

- Regular file bytes, relative paths and empty directories transfer. An archive
  containing only empty directories is valid. One with no entries is rejected.
- Links, special files and NTFS streams are unsupported. ArcRePack rejects
  absolute paths, `..`, ADS, duplicates, file/directory collisions, control
  characters, ambiguous listings and names unsafe for native selectors or
  Windows. These include `*?<>:"|`, reserved devices, trailing dots or spaces
  and leading `-` or `@`. A leading `./` is stripped and separators are normalized.
  Plain ZIP names are checked before SecureZIP normalization. Encrypted
  directories use the native listing.
- Original timestamps, permissions, ownership, ACLs, comments, signatures,
  recovery data and format-specific fields do not transfer. New metadata
  comes from the archiver profile and temporary files.
- Listing parsers were tested with 7-Zip 25.01, Linux 7-Zip 26.06 and Windows
  SecureZIP Command Line 14. Unknown listings and unexpected or unmasked
  password prompts stop processing. Listings are limited to 64 MiB.
- Solid archives with many files can be slow because extraction and verification
  read files individually. Allow space for copied input, extracted files, new
  output, previous output and an intermediate stream for the largest file.

## Tests

```text
python -m pip install -e .
python -m unittest discover -s tests -p test_arcrepack.py -v
python -m unittest discover -s tests -v
```

Without native programs, tests cover policy, names, streams and rollback.
With Rar, 7z and PkZipC on Windows they exercise all nine pairs with 64 KiB
volumes, plain and encrypted input, Cyrillic names, empty files and directories,
password rotation and explicit decryption. On Linux with `rar` and `7z` or
`7zz`, a separate test creates encrypted split RAR archives and restores data
and empty directories without SecureZIP.
