"""Build a standalone Windows installer ZIP from this Git checkout."""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[2]


def build_bundle(output: Path, wheel: Path) -> None:
    """Package the exact tested wheel alongside PowerShell sources, without profiles or DLLs from the checkout."""
    files = [
        "Install-ArcTree.ps1", "Update-ArcTree.ps1", "LICENSE", "docs/windows.md",
        "scripts/windows/UserPath.ps1", "scripts/windows/Launcher.cs", "scripts/windows/entry.py",
        "ArcTree-PS/ArcTree.ps1", "ArcTree-PS/ArcRePack.ps1",
        "ArcTree-PS/RenameArchiveSlash.ps1", "ArcTree-PS/Build.ps1",
        "ArcTree-PS/modules/defaults.json",
    ]
    modules = ROOT / "ArcTree-PS" / "modules"
    files.extend(p.relative_to(ROOT) for p in sorted(modules.iterdir()) if p.suffix in {".cs", ".ps1", ".psm1"})
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as bundle:
        bundle.write(wheel, "wheel/" + wheel.name)
        bundle.writestr("ArcTree-PS/VERSION", wheel.name.split("-")[1] + "\n")
        for name in files:
            bundle.write(ROOT / name, name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--dist", type=Path, help="Reuse the wheel from the Python distribution job")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        if args.dist is None:
            subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", tmp], cwd=ROOT, check=True)
        wheel, = (args.dist or Path(tmp)).glob("arctree-*.whl")
        build_bundle(args.output, wheel)
