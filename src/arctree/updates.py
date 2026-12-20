"""Handle standalone Windows update requests before parsing archive operations."""
import os
from pathlib import Path
import subprocess
import sys
from collections.abc import Sequence


HELP = ("Windows: --check-update checks GitHub Releases. --update installs a newer "
        "version of this installation. Use either option alone.")


def updater_location() -> tuple[Path, str]:
    """Find the installation's own script without looking in the caller's directory."""
    package = Path(__file__).resolve().parent
    root = package.parent.parent
    if package.parent.name == "app" and (root / ".arctree-install.json").is_file():
        return root / "bin" / "Update-ArcTree.ps1", "Python"
    if package.parent.name == "src" and (root / "pyproject.toml").is_file():
        return root / "Update-ArcTree.ps1", "Pipx"
    return Path(sys.executable).with_name("Update-ArcTree.ps1"), "Pipx"


def dispatch(argv: Sequence[str] | None) -> int | None:
    """Return the updater exit code, or None to leave normal CLI parsing untouched."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in ("--check-update", "--update"):
        return None
    if sys.platform != "win32":
        print("Automatic updates require Windows. For pipx use: pipx upgrade arctree", file=sys.stderr)
        return 1
    script, edition = updater_location()
    if not script.is_file():
        print(f"ArcTree updater not found: {script}", file=sys.stderr)
        return 1
    host = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = [str(host), "-NoProfile", "-NonInteractive", "-File", str(script), "-Edition", edition]
    if args[0] == "--check-update":
        command.append("-CheckOnly")
    # A cmd.exe launched from pwsh can inherit its incompatible module path.
    # Let Windows PowerShell find its own built-ins, including Get-FileHash.
    environment = os.environ.copy()
    environment.pop("PSMODULEPATH", None)
    try:
        return subprocess.run(command, env=environment).returncode
    except OSError as error:
        print(f"Cannot start ArcTree updater: {error}", file=sys.stderr)
        return 1
