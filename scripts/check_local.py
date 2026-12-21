"""Run local ArcTree checks in a disposable copy of the current Git working tree."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback


ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
TESTS = [PYTHON, "-m", "unittest", "discover", "-s", "tests", "-v"]
BUNDLE = "dist/ArcTree-Windows.zip"


def steps(mode, command):
    if mode == "test":
        yield "Python", TESTS, {}
        yield "PowerShell", ["pwsh", "-NoProfile", "-File", "ArcTree-PS/tests/Run-Tests.ps1"], {}
    elif mode == "compat":
        for suite in ("test_backup", "test_compatibility"):
            yield suite, [PYTHON, f"ArcTree-PS/tests/{suite}.py", "-v"], {}
    elif mode in ("package", "pipx"):
        yield "Tagged builds", [*TESTS, "-p", "test_release.py"], {"ARCTREE_TEST_BUILD": "1"}
        yield "GitHub release tests", [PYTHON, "scripts/windows/test_github_release.py", "-v"], {}
        yield "Build sdist and wheel", [PYTHON, "-m", "build"], {}
        yield "Check metadata", [PYTHON, "-m", "twine", "check", "--strict", "dist/*"], {}
        if mode == "pipx":
            yield "pipx", [*TESTS, "-p", "test_distribution.py"], {"ARCTREE_TEST_DIST": "1"}
    elif mode == "windows":
        yield "Build ZIP", [PYTHON, "scripts/windows/build_bundle.py", BUNDLE], {}
        yield "Windows installer", [PYTHON, "scripts/windows/test_installer.py", BUNDLE], {}
    else:
        yield "Custom check", command, {}


def copy_checkout(source: Path, checkout: Path, log) -> None:
    """Keep real history for setuptools-scm, including local edits and deletions in the working tree."""
    if any(key in os.environ for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")):
        raise RuntimeError("Run outside Git hooks with no Git directory or index overrides")
    subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", source, checkout],
                   check=True, stdout=log, stderr=subprocess.STDOUT)
    subprocess.run(["git", "read-tree", "HEAD"], cwd=checkout, check=True, stdout=log, stderr=subprocess.STDOUT)
    names = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                                    cwd=source, stderr=log)
    for name in os.fsdecode(names).split("\0"):
        if not name or name.startswith(".local-checks/"):
            continue
        original = source / name
        if original.is_file():
            target = checkout / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, target, follow_symlinks=False)


def preserve_logs(work: Path, destination: Path) -> None:
    """Save remaining diagnostic files without following links into unrelated directories."""
    for parent, dirs, files in work.walk():
        dirs[:] = [d for d in dirs if d != ".git" and not (parent / d).is_junction()]
        for name in files:
            item = parent / name
            if item.suffix.lower() == ".log" and not item.is_symlink() and item.is_file():
                target = destination / item.relative_to(work)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item, target)


def run_step(args, checkout, env, log):
    # Avoid logging command arguments, which may contain credentials.
    with subprocess.Popen(args, cwd=checkout, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace") as child:
        for line in child.stdout:
            log.write(line)
            print(line, end="")
        return child.wait()


def run_checks(source: Path, mode: str, command=()) -> int:
    """Delete only this run's scratch directory. Keep the transcript unless all steps and cleanup succeed."""
    results = source / ".local-checks"
    results.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", buffering=1, dir=results, prefix="check-",
                                     suffix=".log", delete=False) as log:
        path = Path(log.name)
        try:
            with tempfile.TemporaryDirectory(prefix="arctree-check-") as work:
                print(f"Workspace: {work}", file=log)
                checkout = Path(work) / "repo"
                copy_checkout(source, checkout, log)
                profiles = results / "profiles"
                env = dict(os.environ, TEMP=work, TMP=work, TMPDIR=work, PYTHONUTF8="1",
                           PYTHONDONTWRITEBYTECODE="1",
                           ARCTREE_DIST_DIR=str(checkout / "dist"), ARCTREE_PROFILE_DIR=str(profiles))
                if mode in ("test", "run"):
                    env["PYTHONPATH"] = str(checkout / "src")
                if mode == "run":
                    profiles.mkdir(exist_ok=True)
                    print(f"Profiles: {profiles}")
                else:
                    for flag in ("ARCTREE_TEST_INSTALL", "ARCTREE_TEST_BUILD", "ARCTREE_TEST_DIST",
                                 "ARCTREE_TEST_PIPX_UPDATE"):
                        env.pop(flag, None)
                for label, args, extra in steps(mode, command):
                    print(f"== {label} ==", flush=True)
                    print(f"== {label} ==", file=log, flush=True)
                    try:
                        code = run_step(args, checkout, env | extra, log)
                    except BaseException:
                        preserve_logs(Path(work), path.with_suffix(""))
                        raise
                    if code:
                        print(f"{label} exited with {code}", file=log)
                        preserve_logs(Path(work), path.with_suffix(""))
                        print(f"Check failed. Log: {path}", file=sys.stderr)
                        return code
        except BaseException:
            traceback.print_exc(file=log)
            print(f"Check interrupted. Log: {path}", file=sys.stderr)
            raise
    path.unlink()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", default="test", choices=("test", "compat", "package", "pipx", "windows", "run"))
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Command and arguments for run")
    args = parser.parse_args()
    if (args.mode == "run") != bool(args.command):
        parser.error("Only run takes a command, e.g. run python -m unittest discover -s tests")
    return run_checks(ROOT, args.mode, args.command)


if __name__ == "__main__":
    sys.exit(main())
