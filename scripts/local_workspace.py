"""Own and recover temporary working directories for check_local.py only."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile


@contextmanager
def _claim(record: Path, *, new=False):
    """An OS lock survives in the running test process if the driver is killed."""
    if os.name == "nt":
        import _winapi
        import msvcrt

        def exclusive(path, flags):
            # No sharing, even after the parent exits while the child still has this handle.
            handle = _winapi.CreateFile(path, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                        0, 0, 1 if new else _winapi.OPEN_EXISTING, 0, 0)
            return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)

        with open(record, "x+b" if new else "r+b", opener=exclusive) as lock:
            yield lock
    else:
        import fcntl
        with record.open("x+b" if new else "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield lock


@contextmanager
def inherit_lock(lock):
    """Pass only this lock to the command, never all handles of the parent."""
    if os.name != "nt":
        yield {"pass_fds": (lock.fileno(),)}
        return
    import msvcrt
    import subprocess
    handle = msvcrt.get_osfhandle(lock.fileno())
    startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})
    os.set_handle_inheritable(handle, True)
    try:
        yield {"startupinfo": startup}
    finally:
        os.set_handle_inheritable(handle, False)


def _container(record):
    # Never deserialize a deletion path from a log or a marker.
    return Path(tempfile.gettempdir()).resolve() / ("arctree-" + record.stem)


def _retry_readonly(operation, path, error):
    # Git object files on Windows can be read-only.
    if os.name != "nt" or not isinstance(error, PermissionError) or operation is not os.unlink:
        raise error
    if os.path.islink(path) or os.path.isjunction(path):
        raise error
    os.chmod(path, stat.S_IWRITE)
    operation(path)


def _raise(error):
    raise error


def _log_files(work):
    for parent, dirs, files in work.walk(on_error=_raise):
        dirs[:] = [d for d in dirs if d != ".git" and not (parent / d).is_junction()]
        for name in files:
            item = parent / name
            if item.suffix.lower() == ".log" and not item.is_symlink() and stat.S_ISREG(item.stat().st_mode):
                yield item


def _save_logs(work, destination):
    if destination.exists() or destination.is_symlink():
        destination = destination.with_name(destination.name + "-retry-" + secrets.token_hex(6))
    for item in _log_files(work):
        target = destination / item.relative_to(work)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item, target)


def _finish(record, lock, *, failed, dry_run=False):
    container = _container(record)
    owner = container / ".owner"
    work = container / "work"
    lock.seek(0)
    token = lock.read(33)
    if (len(token) != 32 or any(p.is_symlink() or p.is_junction() for p in (container, owner, work))
            or not owner.is_file() or owner.stat().st_size != len(token) or owner.read_bytes() != token):
        raise ValueError(f"Unverified workspace: {container}")
    entries = {entry.name for entry in container.iterdir()}
    if entries - {".owner", "work"} or ("work" in entries and not work.is_dir()):
        raise ValueError(f"Unexpected workspace contents: {container}")
    if dry_run:
        count = sum(1 for _ in _log_files(work)) if "work" in entries else 0
        print(f"[DRY RUN] Would preserve {count} log(s) in {record.parent} and remove {container} and {record.name}")
        return
    if "work" in entries:
        if failed:
            _save_logs(work, record.with_suffix(""))
        shutil.rmtree(work, onexc=_retry_readonly)
    owner.unlink()
    container.rmdir()


def recover(results: Path, *, dry_run=False, report=False) -> int:
    """Return 1 for unsafe or incomplete recoveries. An active check is a normal skip."""
    try:
        if results.is_symlink() or results.is_junction():
            raise ValueError(f"Expected a local results directory: {results}")
        records = sorted(results.iterdir())
    except FileNotFoundError:
        records = []
    except (OSError, ValueError) as error:
        print(f"Cannot inspect {results}: {error}", file=sys.stderr)
        return 1
    ready = active = errors = 0
    for record in records:
        if not re.fullmatch(r"check-[0-9a-f]{24}\.pending", record.name):
            continue
        claimed = False
        try:
            if record.is_symlink() or not record.is_file():
                raise ValueError("Expected a regular record file")
            with _claim(record) as lock:
                claimed = True
                _finish(record, lock, failed=True, dry_run=dry_run)
            if not dry_run:
                record.unlink()
                print(f"Recovered interrupted check: {record.stem}")
            ready += 1
        except (OSError, ValueError) as error:
            if not claimed and (isinstance(error, BlockingIOError) or getattr(error, "winerror", None) == 32):
                active += 1
                if report:
                    print(f"[ACTIVE] Skipped {record.stem}")
            else:
                errors += 1
                print(f"Skipped {record.name}: {error}", file=sys.stderr)
    if report:
        action = "Would recover" if dry_run else "Recovered"
        print(f"{action}: {ready}, active: {active}, errors: {errors}")
    return int(bool(errors))


@contextmanager
def workspace(log):
    """Register ownership before starting work. Keep the pair if saving diagnostics fails."""
    record = Path(log.name).with_suffix(".pending")
    container = _container(record)
    work = container / "work"
    finished = False
    try:
        with _claim(record, new=True) as lock:
            container.mkdir(mode=0o700)
            token = secrets.token_bytes(32)
            lock.write(token)
            lock.flush()
            os.fsync(lock.fileno())
            with (container / ".owner").open("xb") as owner:
                owner.write(token)
                owner.flush()
                os.fsync(owner.fileno())
            work.mkdir(mode=0o700)
            print(f"Workspace: {work}", file=log, flush=True)
            failed = True
            try:
                yield work, lock
                failed = False
            finally:
                _finish(record, lock, failed=failed)
                finished = True
    finally:
        if finished:
            record.unlink()
