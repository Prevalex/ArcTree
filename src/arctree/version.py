"""Identify the running copy without consulting the release service."""
from collections.abc import Sequence
from pathlib import Path
import sys


HELP = "--version shows the local version, implementation and installation method. "


def _source_version(root: Path) -> str:
    import shutil
    import subprocess

    if (root / ".git").exists() and (git := shutil.which("git")):
        try:
            return subprocess.check_output(
                [git, "-C", str(root), "describe", "--tags", "--match", "v[0-9]*", "--always", "--dirty"],
                text=True, stderr=subprocess.DEVNULL,
            ).strip().removeprefix("v")
        except (OSError, subprocess.CalledProcessError):
            return "unknown"
    if (root / "PKG-INFO").is_file():
        from email import message_from_binary_file

        with (root / "PKG-INFO").open("rb") as metadata:
            return message_from_binary_file(metadata).get("Version", "unknown")
    return "unknown"


def _installation() -> tuple[str, str]:
    from importlib.metadata import distributions
    import json

    location = Path(__file__).resolve().parent.parent
    root = location.parent
    marker = root / ".arctree-install.json"
    if location.name == "app" and marker.is_file():
        state = json.loads(marker.read_text(encoding="utf-8-sig"))
        method = "Windows installer (source)" if "SourceVersion" in state else "Windows ZIP"
        return state["Version"], method

    pipx = (Path(sys.prefix) / "pipx_metadata.json").is_file()
    if location.name == "src" and (root / "pyproject.toml").is_file():
        # An editable install points at src too. Ignore stale egg-info left by builds.
        if Path(sys.argv[0]).resolve().parent != root:
            import sysconfig

            for dist in distributions(name="arctree", path=[sysconfig.get_path("purelib")]):
                origin = json.loads(dist.read_text("direct_url.json") or "{}")
                if origin.get("dir_info", {}).get("editable") and origin.get("url") == root.as_uri():
                    return dist.version, "pipx editable" if pipx else "pip editable"
        return _source_version(root), "source"

    for dist in distributions(name="arctree", path=[str(location)]):
        installer = (dist.read_text("INSTALLER") or "package").strip()
        return dist.version, "pipx" if pipx else installer
    return "unknown", "source"


def show_version(program: str, argv: Sequence[str] | None) -> bool:
    """Handle only a standalone --version, leaving archive arguments untouched."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] != "--version":
        return False
    version, method = _installation()
    print(f"{program} {version} (Python, {method})")
    return True
