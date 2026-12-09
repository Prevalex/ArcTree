"""Rename top-level files from DIVISION SLASH to FULLWIDTH SOLIDUS and preserve backup state."""

from __future__ import annotations

import argparse
import signal
import stat
import sys
from pathlib import Path

from . import backup as ArcTree

OLD_SLASH = "\N{DIVISION SLASH}"


def converted_name(name: str) -> str:
    return name.replace(OLD_SLASH, ArcTree.FULLWIDTH_SOLIDUS)


def convert_state_names(state: dict) -> int:
    """Change archive names only, preserving source paths, metadata and old working-directory associations."""
    changed = 0
    owners: dict[str, dict[tuple[str, str], set[str]]] = {}
    for scope, entries in state["sources"].items():
        for relative, entry in entries.items():
            owner = (scope, relative)
            old_name = entry["archive"]
            new_name = converted_name(old_name)
            owners.setdefault(ArcTree.file_name_key(new_name), {}).setdefault(owner, set()).add(ArcTree.file_name_key(old_name))
            for operation in entry.get("work_directories", {}).values():
                name = ArcTree.file_name_key(operation["archive"])
                owners.setdefault(name, {}).setdefault(owner, set()).add(name)
            artifacts = {}
            for name, metadata in entry.get("artifacts", {}).items():
                target = converted_name(name)
                if ArcTree.file_name_key(target) in {ArcTree.file_name_key(existing) for existing in artifacts}:
                    raise ValueError(f'Archive volumes collide in state after conversion: "{target}"')
                artifacts[target] = metadata
            if new_name != old_name or artifacts != entry.get("artifacts", {}):
                entry["archive"] = new_name
                entry["artifacts"] = artifacts
                changed += 1
    for name, records in owners.items():
        if len(records) > 1 and len(set().union(*records.values())) > 1:
            raise ValueError(f'Archive names collide in state after conversion: "{name}"')
    ArcTree.validate_backup_state(state)
    return changed


def rename_archive_slash(destination: Path, *, dry_run: bool = False, force: bool = False) -> int:
    """Rename files directly in destination under its backup lock; rerunning completes an interrupted conversion."""
    with ArcTree.backup_session(destination, incremental=True, dry_run=dry_run, force=force):
        state_path = destination / ArcTree.STATE_FILENAME
        snapshot = ArcTree.read_backup_state(state_path)
        plan = []
        targets = set()
        for path in sorted(destination.iterdir(), key=lambda item: ArcTree.file_name_key(item.name)):
            if OLD_SLASH not in path.name:
                continue
            value = ArcTree.cleanup_path_stat(path)
            if not stat.S_ISREG(value.st_mode):
                continue
            target = path.with_name(converted_name(path.name))
            if ArcTree.file_name_key(target.name) in targets or ArcTree.backup_marker_exists(target):
                raise ValueError(f'Rename target already exists or is ambiguous: "{target}"')
            targets.add(ArcTree.file_name_key(target.name))
            plan.append((path, target, value))
        changed = convert_state_names(snapshot.state)
        print(f'Rename archive slash{" dry run" if dry_run else ""}: "{destination}"')
        for code, message in snapshot.issues:
            print(f"Warning [{code}]: {message}")
        for path, target, _ in plan:
            print(f'RENAME "{path}" -> "{target}"')
        save_state = snapshot.exists and bool(changed or snapshot.issues)
        if save_state:
            print(f'STATE: update {changed} records and publish both copies with SHA-256')
        if not dry_run:
            for path, target, before in plan:
                current = ArcTree.cleanup_path_stat(path)
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                        current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
                    raise ValueError(f'File changed during conversion: "{path}"')
                if ArcTree.backup_marker_exists(target):
                    raise ValueError(f'Rename target appeared during conversion: "{target}"')
                path.rename(target)
            if save_state:
                ArcTree.save_backup_state(state_path, snapshot.state)
        else:
            ArcTree.validate_backup_destination(destination, incremental=True, force=force)
        print(f'{"Planned" if dry_run else "Finished"}: files={len(plan)}, state records={changed}')
        return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, metavar="DESTINATION")
    parser.add_argument("--dry-run", action="store_true", help="show renames and state updates without writes")
    parser.add_argument("--force", action="store_true", help="resume after a crash by reclaiming a verified stale lock")
    arguments = parser.parse_args(argv)
    try:
        return rename_archive_slash(ArcTree.existing_directory(arguments.destination),
                                    dry_run=arguments.dry_run, force=arguments.force)
    except ArcTree.ArcTreeError as error:
        parser.exit(int(error.return_code), f"{parser.prog}: Error: {error}\n")
    except (OSError, ValueError) as error:
        parser.exit(int(ArcTree.ExitCode.BACKUP_STATE_ERROR), f"{parser.prog}: Error: {error}; "
                    "rerun this script to complete conversion after resolving the cause\n")


def run_cli(argv=None) -> int:
    """Preserve interruption handling for both the script and installed console entry point."""
    signum = getattr(signal, "SIGBREAK", None)
    previous = signal.signal(signum, signal.default_int_handler) if signum is not None else None
    try:
        return main(argv)
    except KeyboardInterrupt:
        print("\nInterrupted by user; rerun this script to complete conversion. [RC=130]", file=sys.stderr)
        return 130
    finally:
        if signum is not None:
            signal.signal(signum, previous)


if __name__ == "__main__":
    raise SystemExit(run_cli())
