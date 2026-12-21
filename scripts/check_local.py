"""Run local ArcTree checks in a disposable copy of the current Git working tree."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import traceback

if __name__ == "__main__":
    sys.dont_write_bytecode = True  # Even a preview should leave the checkout untouched.

from local_workspace import inherit_lock, recover, workspace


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


def run_step(args, checkout, env, log, lock):
    # Avoid logging command arguments, which may contain credentials.
    with inherit_lock(lock) as options:
        child = subprocess.Popen(args, cwd=checkout, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **options)
    with child:
        for line in child.stdout:
            log.write(line)
            print(line, end="")
        return child.wait()


def run_checks(source: Path, mode: str, command=()) -> int:
    """Recover abandoned runs before starting. Keep the transcript on failure."""
    results = source / ".local-checks"
    results.mkdir(exist_ok=True)
    if results.is_symlink() or results.is_junction():
        raise ValueError(f"Expected a local results directory: {results}")
    recover(results)
    path = results / f"check-{secrets.token_hex(12)}.log"
    with path.open("x", encoding="utf-8", buffering=1) as log:
        try:
            with workspace(log) as (work, lock):
                checkout = work / "repo"
                copy_checkout(source, checkout, log)
                profiles = results / "profiles"
                env = dict(os.environ, TEMP=str(work), TMP=str(work), TMPDIR=str(work), PYTHONUTF8="1",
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
                    code = run_step(args, checkout, env | extra, log, lock)
                    if code:
                        print(f"{label} exited with {code}", file=log)
                        raise SystemExit(code)
        except SystemExit as error:
            print(f"Check failed. Log: {path}", file=sys.stderr)
            return error.code
        except BaseException:
            traceback.print_exc(file=log)
            print(f"Check interrupted. Log: {path}", file=sys.stderr)
            raise
    path.unlink()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode")
    for mode in ("test", "compat", "package", "pipx", "windows"):
        modes.add_parser(mode)
    run = modes.add_parser("run", help="Run a custom command in a temporary checkout")
    run.add_argument("command", nargs=argparse.REMAINDER)
    cleanup = modes.add_parser("cleanup", help="Recover interrupted checks without building or testing",
                               allow_abbrev=False)
    cleanup.add_argument("--dry-run", action="store_true", help="Preview recovery without changing files")
    args = parser.parse_args()
    if args.mode == "cleanup":
        return recover(ROOT / ".local-checks", dry_run=args.dry_run, report=True)
    if args.mode == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            run.error("Specify a command to run")
        return run_checks(ROOT, args.mode, command)
    return run_checks(ROOT, args.mode or "test")


if __name__ == "__main__":
    sys.exit(main())
