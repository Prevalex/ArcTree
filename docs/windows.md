# ArcTree and ArcRePack on Windows

Install for your own account without administrator privileges. Python and
PowerShell editions can coexist with each other and with a pipx installation.

| Edition | Prerequisites | Commands |
| --- | --- | --- |
| Python | Python 3.12.10+ with pip | `arctree-py`, `arcrepack-py`, `arctree-rename-slash-py` |
| PowerShell | PowerShell 7.6 with `pwsh.exe` on PATH and `Add-Type` enabled | `arctree-ps`, `arcrepack-ps`, `arctree-rename-slash-ps` |

The installer also runs under Windows PowerShell 5.1. Only the selected
editions need their respective runtimes. The installer needs permission to
run scripts and the standard .NET Framework 4.x compiler to build launchers.

Install the archivers you use separately. Put `Rar.exe`, `7z.exe` or
`PkZipC.exe` on PATH for RAR, 7z or ZIP respectively. ArcRePack also uses
7-Zip to read RAR. SecureZIP is required for encrypted ZIP names.

## Install

1. Download `ArcTree-<version>-Windows.zip` from **Assets** in the
   [latest release](https://github.com/Prevalex/ArcTree/releases/latest).
   The automatic GitHub source ZIP lacks both a wheel and Git version history.
2. Run `Get-FileHash .\ArcTree-0.1.7-Windows.zip -Algorithm SHA256` with the
   actual filename. Compare the hash with the release notes before extracting.
3. Extract into a separate directory. Open PowerShell there and run

```powershell
.\Install-ArcTree.ps1 Install
.\Install-ArcTree.ps1 Status
```

The default installs both editions. If you already use pipx, you can add
just PowerShell with `.\Install-ArcTree.ps1 Install -Edition PowerShell`.
Use `-Edition Python` for Python only. To select an interpreter add
`-PythonExe 'C:\Python314\python.exe'`.

For Python TAR + Zstandard, add `-TarZst` during installation or update.
pip downloads `zstandard`. PowerShell uses `libzstd.dll` from PATH or
`%ProgramFiles%\Git\mingw64\bin`. The installer ZIP includes the Python wheel.
If you run from a Git checkout, pip builds locally and needs package index
access for the build tools.

Commands work immediately in the PowerShell session that ran the installer.
Reopen other terminals to refresh PATH. You can run commands from any
directory. Relative paths use your current directory.

```powershell
arctree-ps backup -h
arctree-py backup .\Data E:\Backup -a 7z --incremental --dry-run
arcrepack-ps -h
arcrepack-py -h
```

Store archives, state and custom JSON outside the application directory.
Installed editions use built-in profiles or an explicit `--config FILE`.
The unsuffixed pipx commands are managed separately.

## Identify the running copy

Use `--version` (0.1.5+) or `-V` (0.1.9+) on its own in cmd.exe or PowerShell.
Both work offline. Run the command with `-h` to find version and update flags
under `options` in the top-level help.

~~~text
> arctree -V
ArcTree 0.1.9 (Python, pipx)
> arcrepack-py --version
ArcRePack 0.1.9 (Python, Windows ZIP)
> arctree-ps -V
ArcTree 0.1.9 (PowerShell, Windows ZIP)
~~~

PowerShell scripts run directly from the extracted ZIP identify themselves
as `portable`. Both implementations report `source` for checkout runs,
including a Git description with `-dirty` for local edits. If the version
cannot be determined, the value is `unknown`.

## Update from GitHub Releases

Finish all archive jobs before updating. From version 0.1.4, use one of the
following standalone commands without paths or other options.

| Installation | Check for an update | Update both tools |
| --- | --- | --- |
| pipx | `arctree --check-update` | `arctree --update` |
| Python from the ZIP | `arctree-py --check-update` | `arctree-py --update` |
| PowerShell from the ZIP | `arctree-ps --check-update` | `arctree-ps --update` |

You can substitute `arcrepack` for `arctree`, keeping the suffix.
Each command targets its own installation. Checking does not download
the ZIP. The command waits for the updater and returns its exit code.
The Python edition calls the updater via Windows PowerShell.

### Update all installations or upgrade older versions

In PowerShell run the installed updater by name, without `.\`.
The pipx package includes it from 0.1.3 and the Windows installer from
0.1.2. Make sure the command directory is on PATH. For pipx you may
need `pipx ensurepath` and a new terminal.

```powershell
Update-ArcTree.ps1 -CheckOnly
Update-ArcTree.ps1
Update-ArcTree.ps1 -Edition Pipx
```

The first command only reports versions. The second updates every eligible
installation. The third restricts the update to pipx.
`-Edition Python` and `-Edition PowerShell` select individual ZIP installations.
`-Edition Both` selects both ZIP installations and excludes pipx.
Use `-Root D:\Tools\ArcTree` for a custom directory. When you specify
`-Root`, include pipx explicitly with `-Edition All` or `-Edition Pipx`.

For a first update from pipx 0.1.0–0.1.2 or ZIP 0.1.1, extract the current
installer and run `.\Update-ArcTree.ps1` there. With multiple installations,
`Get-Command Update-ArcTree.ps1 -All` lists copies in search order.
Removing an installation also removes its updater.

The updater checks the latest stable release and skips matching or newer
versions. It downloads one ZIP and its `.sha256` file, checks each against
its GitHub digest and verifies the ZIP against the checksum file before
extraction. All three checks rely on the same repository. Update development
and unrecognized versions manually.

For pipx, keep `pipx.exe` on PATH and use the standard `arctree` environment
with the pip backend. Legacy `arctree[tar-zst]==0.1.0` is supported. The
updater preserves the extra and unsuffixed commands. It skips Git installs,
custom paths and explicitly pinned environments (`pipx pin`).
ZIP installations update first. If pipx then fails, completed updates stay
in place. Resolve the issue and rerun.

## Update from a local copy or uninstall

Extract a new installer to a fresh directory or update the Git checkout.
Run the applicable command there.

```powershell
.\Install-ArcTree.ps1 Update
.\Install-ArcTree.ps1 Uninstall -Edition PowerShell
.\Install-ArcTree.ps1 Uninstall
```

`Update` refreshes only installed Windows editions using the local bundle.
It preserves the selected Python interpreter and extra. Repeating `Install`
reinstalls the selected editions. Any compatible bundle can uninstall them.

Uninstall removes the selected files and the user PATH entries added by the
installer. The operation stops if it finds modified or unexpected files.
Save personal files elsewhere and restore the original installation contents.

The default root is `%LOCALAPPDATA%\Programs\ArcTree`. Use the same
`-Root D:\Tools\ArcTree` on every command for a custom path. To leave PATH
untouched, consistently use `-NoPath` and run commands by their full paths,
such as `D:\Tools\ArcTree\PowerShell\bin\arctree-ps.exe`.

## Build the Windows ZIP from Git

For a disposable build and installer test, run `python scripts/check_local.py windows`.
This runs temporary launchers and removes the test ZIP afterwards. Failed runs
keep their console output in `.local-checks/`.

From a Git checkout with Python and `build` installed, choose a new output filename.

```powershell
python scripts/windows/build_bundle.py dist/ArcTree-Windows.zip
python scripts/windows/test_installer.py dist/ArcTree-Windows.zip
```
