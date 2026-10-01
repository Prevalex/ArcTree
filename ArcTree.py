"""Archive every directory in a tree into a separate archive.

Only the files located directly in a directory are added to that directory's
archive.  Paths inside archives are relative to the parent of the source tree,
so the original directory structure can be restored.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import tempfile
import time
import json
import re
import shutil
import stat as stat_module
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from pathlib import Path, PureWindowsPath
from typing import Any, TextIO

DIVISION_SLASH = "\N{DIVISION SLASH}"
DEFAULT_ARCHIVER = "rar"
DEFAULT_CONFIG_PATH = Path(__file__).with_name("ArcTree.json")
# Built-in defaults; external JSON files replace this configuration in full.
DEFAULT_CONFIG: dict[str, Any] = {'volume_size_bytes': 4294963200,
 'archivers': {'zip': {'executable': 'PkZipC',
                       'extension': 'zip',
                       'arguments': ['-add=update',
                                     '-span={volume_size_bytes}',
                                     '-max',
                                     '-deflate64',
                                     '-silent=progress,banner',
                                     '-UTF8',
                                     '-path=current'],
                       'file_mask': '*.*',
                       'nothing_to_do_code': 8,
                       'exit_codes': {'1': 'PkZipC finished with Warnings.',
                                      '2': 'Ambiguous option or command specified.',
                                      '3': 'Ambiguous sub-option specified.',
                                      '4': 'Unknown or illegal option.',
                                      '5': 'Unknown or illegal sub-option.',
                                      '6': 'No .ZIP file specified.',
                                      '7': "Can't create file",
                                      '8': 'Nothing to do!',
                                      '9': 'No file(s) were processed.',
                                      '10': 'No files specified for deletion.',
                                      '11': 'Disk full.',
                                      '12': "Can't find file.",
                                      '13': "Can't open .ZIP file.",
                                      '14': "Can't create archive.",
                                      '15': 'Renaming temporary .ZIP file.',
                                      '16': "Can't open for write access.",
                                      '17': 'Error encrypting file data.',
                                      '18': "Can't open list file.",
                                      '19': 'Aborted file extract.',
                                      '20': 'Aborted file compression.',
                                      '21': "Can't modify a spanned or split .ZIP file",
                                      '22': 'Cannot format removable media.',
                                      '23': 'Suboption is too long',
                                      '26': 'Device not ready.',
                                      '27': '2.04g compatibility cannot be used with '
                                            'the option',
                                      '28': 'Share violation, file is in use by '
                                            'another process',
                                      '29': 'Missing sub-option',
                                      '34': 'Invalid archive format',
                                      '58': 'Invalid archive - method not supported.',
                                      '65': 'Could not encode archive file.',
                                      '71': "Can't open PKCS#7 file.",
                                      '72': 'Smartcrypt wanted user input, but '
                                            'silent=input or silent=all was specified',
                                      '73': 'Warning configured as an error',
                                      '75': 'Incorrect passphrase or certificate not '
                                            'found, unable to open archive: <archive '
                                            'name>',
                                      '76': 'Cannot open alternate config file.',
                                      '77': 'Archive can only support one file inside!',
                                      '78': 'Unable to FTP archive file.',
                                      '79': 'Unable to E-mail archive file.',
                                      '80': 'Unable to run anti-virus',
                                      '81': 'Possible virus detected',
                                      '82': 'Too many recipients, recipient count '
                                            'limited to 3275 certificates',
                                      '83': 'Specified SFX cannot extract archive '
                                            'created with the option.',
                                      '84': 'Fatal policy error, contact your system '
                                            'administrator',
                                      '85': 'Unable to encrypt, no certificates passed '
                                            '-strict check',
                                      '86': 'Archive is not signed by a specified '
                                            'verification certificate',
                                      '87': 'Certificate not found.',
                                      '88': 'Multiple certificates found.',
                                      '89': 'Policy requires the ZIP archive to be '
                                            'encrypted',
                                      '90': 'Policy requires the ZIP archive and/or '
                                            'files to be signed',
                                      '91': 'Policy prohibits creation of non-ZIP '
                                            'archives',
                                      '92': 'Timeout error on file.',
                                      '93': 'Timestamp failed',
                                      '94': "Can't modify a timestamped .ZIP.",
                                      '98': 'Encryption verification failed',
                                      '99': 'AE-x encryption cannot be used with the '
                                            'option -[name]',
                                      '100': 'Insufficient memory',
                                      '150': 'Error reading .ZIP file.',
                                      '155': 'Too many files in archive',
                                      '156': 'File is now too big for valid zip data.',
                                      '157': 'This archive requires a product '
                                             'compliant with ZIP APPNOTE version XX.X',
                                      '158': 'Errors encountered reading archive',
                                      '171': 'Unable to encrypt for the Smartkey',
                                      '172': 'Unable to update Smartkey encrypted '
                                             'archive.',
                                      '173': 'Unable to create Smartkey',
                                      '174': 'Unable to modify Smartkey',
                                      '175': 'Unable to delete Smartkey',
                                      '176': 'Policy conflict',
                                      '200': 'FIPS 140 mode is enabled, but archive is '
                                             'not encrypted with a FIPS-approved '
                                             'algorithm',
                                      '201': 'FIPS 140 mode is enabled, but encryption '
                                             'requested is not a FIPS-approved '
                                             'algorithm',
                                      '202': 'FIPS 140 mode is enabled, but signature '
                                             'hash requested is not a FIPS-approved '
                                             'algorithm',
                                      '203': 'FIPS 140 mode failed to initialize',
                                      '204': 'The specified certificate does not meet '
                                             'the minimum requirements for signing '
                                             'when FIPS mode is enabled',
                                      '205': 'The specified certificate does not meet '
                                             'the minimum requirements for encrypting '
                                             'when FIPS mode is enabled.',
                                      '249': 'Unable to start agent: [text]',
                                      '254': 'Your evaluation period for Smartcrypt '
                                             'has expired. Please register to continue '
                                             'using this product.',
                                      '255': 'User pressed ctrl-c or control-break.'}},
               'rar': {'executable': 'Rar',
                       'extension': 'rar',
                       'arguments': ['u', '-m5', '-v{volume_size_bytes}b'],
                       'file_mask': '*.*',
                       'nothing_to_do_code': 10,
                       'exit_codes': {'1': 'Non fatal error(s) occurred.',
                                      '2': 'A fatal error occurred.',
                                      '3': 'Invalid checksum. Data is damaged.',
                                      '4': "Attempt to modify an archive locked by 'k' "
                                           'command.',
                                      '5': 'Write error.',
                                      '6': 'File open error.',
                                      '7': 'Wrong command line option.',
                                      '8': 'Not enough memory.',
                                      '9': 'File create error',
                                      '10': 'No files matching the specified mask and '
                                            'options were found.',
                                      '11': 'Wrong password.',
                                      '12': 'Read error.',
                                      '255': 'User stopped the process.'}},
               '7z': {'executable': '7z',
                      'extension': '7z',
                      'arguments': ['u',
                                    '-v{volume_size_bytes}b',
                                    '-t7z',
                                    '-r-',
                                    '-mx9',
                                    '-x!*\\',
                                    '-scsUTF-8'],
                      'file_mask': '*',
                      'nothing_to_do_code': None,
                      'exit_codes': {'1': 'Warning (Non fatal error(s)). For example, '
                                          'one or more files were locked by some other '
                                          'application, so they were not compressed.',
                                     '2': 'Fatal error',
                                     '7': 'Command line error',
                                     '8': 'Not enough memory for operation',
                                     '255': 'User stopped the process'}}}}

IGNORED_FILE_NAMES = frozenset({"desktop.ini", "thumbs.db"})
IGNORED_DIRECTORY_NAMES = frozenset({".tmp.drivedownload", ".tmp.driveupload"})


class ExitCode(IntEnum):
    """ArcTree-specific process return codes."""

    INVALID_ARGUMENTS = 101
    PATH_NOT_FOUND = 102
    PATH_NOT_DIRECTORY = 103
    ARCHIVER_NOT_FOUND = 104
    ARCHIVER_NOT_RUN = 105
    ARCHIVE_NOT_CREATED = 106
    ARCHIVER_LAUNCH_FAILED = 107
    BACKUP_STATE_ERROR = 108
    SOURCE_CHANGED = 109


class ArcTreeError(Exception):
    """An expected command-line error with a stable process return code."""

    def __init__(self, message: str, return_code: ExitCode) -> None:
        super().__init__(message)
        self.return_code = return_code


@dataclass(frozen=True, slots=True)
class ArchiverConfig:
    """Validated configuration for one command-line archiver."""

    name: str
    executable: str
    extension: str
    arguments: tuple[str, ...]
    file_mask: str
    nothing_to_do_code: int | None
    exit_codes: Mapping[int, str]

    @classmethod
    def from_mapping(
        cls,
        name: str,
        value: Mapping[str, Any],
        *,
        volume_size_bytes: int,
    ) -> ArchiverConfig:
        required = {"executable", "extension", "arguments", "file_mask", "exit_codes"}
        missing = required.difference(value)
        if missing:
            missing_names = ", ".join(sorted(missing))
            raise ValueError(f'archiver "{name}" is missing: {missing_names}')

        arguments_value = value["arguments"]
        exit_codes_value = value["exit_codes"]
        if not isinstance(arguments_value, list) or not all(
            isinstance(argument, str) for argument in arguments_value
        ):
            raise ValueError(
                f'archiver "{name}": "arguments" must be a list of strings'
            )
        if not isinstance(exit_codes_value, dict):
            raise TypeError(f'archiver "{name}": "exit_codes" must be an object')

        try:
            arguments = tuple(
                argument.format(volume_size_bytes=volume_size_bytes)
                for argument in arguments_value
            )
            exit_codes = {
                int(return_code): str(message)
                for return_code, message in exit_codes_value.items()
            }
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f'archiver "{name}": {error}') from error

        nothing_to_do_code = value.get("nothing_to_do_code")
        if nothing_to_do_code is not None and not isinstance(nothing_to_do_code, int):
            raise ValueError(
                f'archiver "{name}": "nothing_to_do_code" must be an integer or null'
            )

        executable = value["executable"]
        extension = value["extension"]
        file_mask = value["file_mask"]
        if not all(
            isinstance(item, str) and item
            for item in (executable, extension, file_mask)
        ):
            raise ValueError(
                f'archiver "{name}": executable, extension and file_mask must be non-empty strings'
            )

        return cls(
            name=name,
            executable=executable,
            extension=extension.removeprefix("."),
            arguments=arguments,
            file_mask=file_mask,
            nothing_to_do_code=nothing_to_do_code,
            exit_codes=exit_codes,
        )

    def error_message(self, return_code: int) -> str:
        message = self.exit_codes.get(return_code)
        if message is None:
            return f"{self.executable}: ErrorCode {return_code}: Unknown Error"
        return f'{self.executable}: "{message.strip()}"'


@dataclass(frozen=True, slots=True)
class ArchiveJob:
    """One directory and the archive command derived from it."""

    directory: Path
    archive_path: Path
    file_spec: str
    file_specs: tuple[str, ...] = ()


class BackupLog:
    """Console and UTF-8 file logger preserving ArcTree's searchable markers."""

    def __init__(self, handle: TextIO) -> None:
        self._handle = handle

    def write(self, message: str = "") -> None:
        print(message, flush=True)
        self._handle.write(f"{message}\n")
        self._handle.flush()


def load_archiver_configs(config_path: Path) -> dict[str, ArchiverConfig]:
    """Load an external JSON configuration, or built-in defaults if absent."""

    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw_config = DEFAULT_CONFIG
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ArcTreeError(
            f'Cannot read configuration file "{config_path}": {error}',
            ExitCode.INVALID_ARGUMENTS,
        ) from error

    if not isinstance(raw_config, dict):
        raise ArcTreeError(
            f'Configuration file "{config_path}" must contain a JSON object',
            ExitCode.INVALID_ARGUMENTS,
        )

    volume_size = raw_config.get("volume_size_bytes")
    raw_archivers = raw_config.get("archivers")
    if not isinstance(volume_size, int) or volume_size <= 0:
        raise ArcTreeError(
            '"volume_size_bytes" must be a positive integer',
            ExitCode.INVALID_ARGUMENTS,
        )
    if not isinstance(raw_archivers, dict) or not raw_archivers:
        raise ArcTreeError(
            '"archivers" must be a non-empty JSON object',
            ExitCode.INVALID_ARGUMENTS,
        )

    for name, value in raw_archivers.items():
        if not isinstance(name, str) or not name:
            raise ArcTreeError(
                "Every archiver name must be a non-empty string",
                ExitCode.INVALID_ARGUMENTS,
            )
        if not isinstance(value, dict):
            raise ArcTreeError(
                f'Archiver "{name}" must be a JSON object',
                ExitCode.INVALID_ARGUMENTS,
            )

    try:
        return {
            name: ArchiverConfig.from_mapping(
                name,
                value,
                volume_size_bytes=volume_size,
            )
            for name, value in raw_archivers.items()
        }
    except (TypeError, ValueError) as error:
        raise ArcTreeError(
            f'Invalid configuration in "{config_path}": {error}',
            ExitCode.INVALID_ARGUMENTS,
        ) from error


def export_config(config_path: Path) -> None:
    """Export built-in defaults without overwriting an existing file."""

    try:
        with config_path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n")
    except OSError as error:
        raise ArcTreeError(
            f'Cannot export configuration to "{config_path}": {error}',
            ExitCode.INVALID_ARGUMENTS,
        ) from error



@dataclass(frozen=True, slots=True)
class IgnoreRule:
    pattern: re.Pattern[str]
    directories_only: bool

    def matches(self, relative_path: Path, *, is_directory: bool) -> bool:
        return (is_directory or not self.directories_only) and bool(
            self.pattern.fullmatch(relative_path.as_posix())
        )


def load_ignore_rules(path: Path, *, optional: bool = False) -> tuple[IgnoreRule, ...]:
    """Read a root-relative subset of gitignore syntax from a UTF-8 file."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError as error:
        if optional:
            return ()
        raise ArcTreeError(f'Ignore file "{path}" not found', ExitCode.PATH_NOT_FOUND) from error
    except (OSError, UnicodeError) as error:
        raise ArcTreeError(f'Cannot read ignore file "{path}": {error}', ExitCode.INVALID_ARGUMENTS) from error

    rules = []
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.startswith("!"):
            raise ArcTreeError(
                f'Ignore file "{path}", line {number}: ! re-inclusion is not supported',
                ExitCode.INVALID_ARGUMENTS,
            )
        directories_only = text.endswith("/")
        anchored = text.startswith("/")
        text = text.removeprefix("/").removesuffix("/")
        if not text:
            continue
        prefix = "" if anchored or "/" in text else "(?:.*/)?"
        expression = []
        index = 0
        while index < len(text):
            if text[index:index + 3] == "**/":
                expression.append("(?:.*/)?")
                index += 3
            elif text[index:index + 2] == "**":
                expression.append(".*")
                index += 2
            elif text[index] == "*":
                expression.append("[^/]*")
                index += 1
            elif text[index] == "?":
                expression.append("[^/]")
                index += 1
            else:
                expression.append(re.escape(text[index]))
                index += 1
        rules.append(IgnoreRule(re.compile(prefix + "".join(expression), re.IGNORECASE), directories_only))
    return tuple(rules)



def existing_directory(path: Path) -> Path:
    """Resolve a path and require it to be an existing directory."""

    try:
        resolved_path = path.expanduser().resolve(strict=True)
    except FileNotFoundError as error:
        raise ArcTreeError(
            f'Folder "{path}" not found',
            ExitCode.PATH_NOT_FOUND,
        ) from error
    except OSError as error:
        raise ArcTreeError(
            f'Cannot resolve folder "{path}": {error}',
            ExitCode.PATH_NOT_FOUND,
        ) from error

    if not resolved_path.is_dir():
        raise ArcTreeError(
            f'"{resolved_path}" is not a folder',
            ExitCode.PATH_NOT_DIRECTORY,
        )
    return resolved_path


def load_source_paths(source_specification: str | Path) -> list[Path]:
    """Resolve one source path or all paths from an ``@listfile`` argument."""

    source_text = str(source_specification)
    if not source_text.startswith("@"):
        return [existing_directory(Path(source_text))]

    list_name = source_text[1:]
    if not list_name:
        raise ArcTreeError(
            'A source list must be specified after "@"',
            ExitCode.INVALID_ARGUMENTS,
        )

    list_path = Path(list_name).expanduser()
    try:
        list_path = list_path.resolve(strict=True)
    except FileNotFoundError as error:
        raise ArcTreeError(
            f'Source list file "{list_path}" not found',
            ExitCode.PATH_NOT_FOUND,
        ) from error
    except OSError as error:
        raise ArcTreeError(
            f'Cannot resolve source list file "{list_path}": {error}',
            ExitCode.PATH_NOT_FOUND,
        ) from error

    if not list_path.is_file():
        raise ArcTreeError(
            f'"{list_path}" is not a source list file',
            ExitCode.INVALID_ARGUMENTS,
        )

    try:
        lines = list_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as error:
        raise ArcTreeError(
            f'Cannot read source list file "{list_path}": {error}',
            ExitCode.INVALID_ARGUMENTS,
        ) from error

    sources: list[Path] = []
    seen_sources: set[Path] = set()
    invalid_entries: list[str] = []
    for line_number, line in enumerate(lines, start=1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue

        entry_path = Path(entry).expanduser()
        if not entry_path.is_absolute():
            entry_path = list_path.parent / entry_path

        try:
            source = existing_directory(entry_path)
        except ArcTreeError as error:
            invalid_entries.append(f"line {line_number}: {error}")
            continue

        if source not in seen_sources:
            sources.append(source)
            seen_sources.add(source)

    if invalid_entries:
        details = "\n  ".join(invalid_entries)
        raise ArcTreeError(
            f'Invalid paths in source list "{list_path}":\n  {details}',
            ExitCode.INVALID_ARGUMENTS,
        )
    if not sources:
        raise ArcTreeError(
            f'Source list "{list_path}" contains no folder paths',
            ExitCode.INVALID_ARGUMENTS,
        )
    return sources


def validate_source_and_destination(source: Path, destination: Path) -> None:
    """Prevent generated archives and the log from entering the source walk."""

    if destination == source or destination.is_relative_to(source):
        raise ArcTreeError(
            "The destination folder must be outside the source tree",
            ExitCode.INVALID_ARGUMENTS,
        )


def validate_unique_source_namespaces(sources: Sequence[Path]) -> None:
    """Reject source roots that would produce the same archive filenames."""

    namespaces: dict[str, Path] = {}
    conflicts: list[str] = []
    for source in sources:
        namespace = archive_name(source, source, use_slash=False).casefold()
        previous_source = namespaces.get(namespace)
        if previous_source is None:
            namespaces[namespace] = source
        else:
            conflicts.append(f'"{previous_source}" and "{source}"')

    if conflicts:
        details = "; ".join(conflicts)
        raise ArcTreeError(
            "Source folders would create colliding archive names: " + details,
            ExitCode.INVALID_ARGUMENTS,
        )


def resolve_executable(executable: str) -> Path:
    """Find an archiver beside the working directory or on PATH."""

    configured_path = Path(executable).expanduser()
    explicit_path = configured_path.is_absolute() or configured_path.parent != Path(".")

    candidates: list[Path] = []
    if explicit_path:
        candidates.append(configured_path)
    else:
        candidates.append(Path.cwd() / configured_path)
        if configured_path.suffix.lower() != ".exe":
            candidates.append(Path.cwd() / f"{configured_path}.exe")

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()

    located = shutil.which(executable)
    if located is None and not configured_path.suffix:
        located = shutil.which(f"{executable}.exe")
    if located is None:
        raise ArcTreeError(
            f'Archiver executable "{executable}" not found in the working directory or PATH',
            ExitCode.ARCHIVER_NOT_FOUND,
        )
    return Path(located).resolve()


def timestamp(*, for_filename: bool = False) -> str:
    format_string = "%Y-%m-%d_%H-%M-%S" if for_filename else "%Y-%m-%d %H:%M:%S"
    return local_now().strftime(format_string)


def local_now() -> datetime:
    """Return an aware datetime in the operating system's local timezone."""

    return datetime.now(tz=UTC).astimezone()


def duration_stamp(duration: timedelta) -> str:
    total_seconds = max(duration.total_seconds(), 0.0)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{int(hours)}:{int(minutes):02d}:{seconds:06.3f}"


def drive_sign(path: Path) -> str:
    """Return the filesystem-safe label used for a source drive root."""

    drive = path.drive
    if len(drive) == 2 and drive.endswith(":"):
        return f"{drive[0].upper()}$"
    if drive:
        safe_drive = (
            drive.strip("\\/")
            .replace("\\", DIVISION_SLASH)
            .replace("/", DIVISION_SLASH)
        )
        return f"{safe_drive}$"
    return "ROOT$"


def delimit_parts(parts: Iterable[str], *, use_slash: bool) -> str:
    path_parts = tuple(parts)
    if use_slash:
        return DIVISION_SLASH.join(path_parts)
    return "".join(f"[{part}]" for part in path_parts)


def archive_name(source: Path, directory: Path, *, use_slash: bool) -> str:
    """Build an archive filename from the directory's relative path."""

    source_parent = source.parent
    relative_parts = directory.relative_to(source_parent).parts
    if source_parent == source:
        relative_parts = (drive_sign(source), *relative_parts)
    return delimit_parts(relative_parts, use_slash=use_slash)


def directory_skip_marker(directory: Path, file_names: Sequence[str]) -> str:
    """Return the legacy log marker for a directory that needs no archive."""

    if not file_names:
        return "[:._]"
    if all(file_name.casefold() in IGNORED_FILE_NAMES for file_name in file_names):
        return "[:..]"
    if directory.name.casefold() in IGNORED_DIRECTORY_NAMES:
        return "[:..]"
    return ""


def windows_file_spec(source_parent: Path, directory: Path, file_mask: str) -> str:
    """Build the relative Windows wildcard expected by the archiver CLIs."""

    relative_parts = directory.relative_to(source_parent).parts
    relative_spec = PureWindowsPath(*relative_parts, file_mask)
    return f".\\{relative_spec}"


def raise_walk_error(error: OSError) -> None:
    """Never mistake an unreadable subtree for deleted source data."""
    raise error



def iter_archive_jobs(
    source: Path,
    destination: Path,
    archiver: ArchiverConfig,
    *,
    use_slash: bool,
    ignore_rules: Sequence[IgnoreRule] = (),
) -> Iterable[tuple[ArchiveJob | None, str]]:
    """Yield an archive job or a skip marker for every directory in the tree."""

    source_parent = source.parent
    for directory, directory_names, file_names in source.walk(on_error=raise_walk_error):
        for child in list(directory_names):
            relative = (directory / child).relative_to(source)
            if child.casefold() in IGNORED_DIRECTORY_NAMES or any(
                rule.matches(relative, is_directory=True) for rule in ignore_rules
            ):
                directory_names.remove(child)
                yield None, f'[:..] {timestamp()} "{directory / child}" (excluded directory)'
        directory_names.sort(key=str.casefold)
        original_files = file_names
        file_names = [
            name for name in file_names
            if not any(rule.matches((directory / name).relative_to(source), is_directory=False)
                       for rule in ignore_rules)
        ]
        file_names.sort(key=str.casefold)
        if original_files and not file_names:
            yield None, f'[:..] {timestamp()} "{directory}" (all files excluded)'
            continue

        skip_marker = directory_skip_marker(directory, file_names)
        if skip_marker:
            yield None, f'{skip_marker} {timestamp()} "{directory}"'
            continue

        selected_specs = tuple(
            windows_file_spec(source_parent, directory, file_name)
            for file_name in file_names
            if archiver.file_mask in ("*", "*.*") or fnmatch.fnmatchcase(
                file_name.casefold(), archiver.file_mask.casefold()
            )
        ) if len(file_names) != len(original_files) else ()
        if len(file_names) != len(original_files) and not selected_specs:
            yield None, f'[:..] {timestamp()} "{directory}" (no files matching mask)'
            continue
        name = archive_name(source, directory, use_slash=use_slash)
        yield (
            ArchiveJob(
                directory=directory,
                archive_path=destination / f"{name}.{archiver.extension}",
                file_spec=windows_file_spec(
                    source_parent, directory, archiver.file_mask
                ),
                file_specs=selected_specs,
            ),
            "",
        )


def find_archive_artifacts(archive_path: Path) -> list[Path]:
    """Find a regular archive or its RAR/7z split-volume files."""

    expected_name = archive_path.name.casefold()
    stem = archive_path.stem.casefold()
    suffix = archive_path.suffix.casefold()
    artifacts: list[Path] = []

    for candidate in archive_path.parent.iterdir():
        if not candidate.is_file():
            continue
        candidate_name = candidate.name.casefold()
        is_exact = candidate_name == expected_name
        is_numbered_extension = (
            candidate_name.startswith(f"{expected_name}.")
            and candidate_name.removeprefix(f"{expected_name}.").isdigit()
        )
        is_rar_part = suffix == ".rar" and bool(re.fullmatch(
            re.escape(stem) + r"\.part\d+\.rar", candidate_name
        ))
        is_zip_part = suffix == ".zip" and bool(re.fullmatch(
            re.escape(stem) + r"\.z\d+", candidate_name
        ))
        if is_exact or is_numbered_extension or is_rar_part or is_zip_part:
            artifacts.append(candidate)

    return sorted(artifacts, key=lambda item: item.name.casefold())


def archive_status(archive_path: Path) -> tuple[str, bool]:
    artifacts = find_archive_artifacts(archive_path)
    if not artifacts:
        return f'Not Created: "{archive_path}"', False
    if len(artifacts) == 1:
        return f'"{artifacts[0]}"', True
    return f'"{artifacts[0]}" ({len(artifacts)} archive parts)', True


def write_log_header(
    log: BackupLog,
    *,
    program_name: str,
    source: Path,
    destination: Path,
    log_path: Path,
    archiver: ArchiverConfig,
) -> None:
    ignored_files = '"desktop.ini" and/or "thumbs.db" files'
    ignored_directories = ".tmp.drivedownload, .tmp.driveupload"
    ignored_message = (
        f":.. = {archiver.executable} not launched: Folder ignored "
        f"({ignored_directories} or contains only {ignored_files})"
    )
    separator_line = "_" * len(ignored_message)

    for line in (
        separator_line,
        "",
        f"{program_name}:",
        "",
        f" Top Source folder: {source}",
        f" Arc Store  folder: {destination}",
        f" Log File name:     {log_path}",
        separator_line,
        "",
        "Log Signs in square brackets:",
        "",
        ":>> = Script Started",
        ":<< = Script Finished Successfully",
        "!<< = Script Finished, but the archiver reported errors or warnings",
        ":-> = Select folder to archive",
        f":=> = Execute {archiver.executable} Command",
        f":=0 = {archiver.executable} Finished with ErrorCode = 0",
    ):
        log.write(line)

    if archiver.nothing_to_do_code is not None:
        log.write(
            f":={archiver.nothing_to_do_code} = {archiver.executable} Archiver Returned "
            f"'Nothing to do' ErrorCode={archiver.nothing_to_do_code}"
        )

    for line in (
        f":!E = {archiver.executable} Finished with ErrorCode = E",
        f":._ = {archiver.executable} not launched: Folder Empty",
        ignored_message,
        separator_line,
        "",
    ):
        log.write(line)


def command_for_job(
    executable: Path,
    archiver: ArchiverConfig,
    job: ArchiveJob,
) -> list[str]:
    return [
        str(executable),
        *archiver.arguments,
        str(job.archive_path),
        *(job.file_specs or (job.file_spec,)),
    ]


def run_backup(
    source: Path,
    destination: Path,
    archiver: ArchiverConfig,
    executable: Path,
    *,
    use_slash: bool,
    invocation: Sequence[str],
    ignore_rules: Sequence[IgnoreRule] = (),
) -> int:
    """Run all archive jobs, write the journal, and return the highest error code."""

    source_name = drive_sign(source) if source.parent == source else source.name
    log_name = (
        f"{source_name}_{timestamp(for_filename=True)}_"
        f"{archiver.extension.capitalize()}Tree.Log"
    )
    log_path = destination / log_name
    source_parent = source.parent

    highest_return_code = 0
    archiver_was_run = False
    nothing_to_do_seen = False
    tree_started_at = local_now()

    with log_path.open("w", encoding="utf-8", newline="\n") as log_handle:
        log = BackupLog(log_handle)
        write_log_header(
            log,
            program_name=Path(invocation[0]).name,
            source=source,
            destination=destination,
            log_path=log_path,
            archiver=archiver,
        )
        log.write(
            f"[:>>] {timestamp()} Started: {subprocess.list2cmdline(list(invocation))}"
        )
        log.write()

        for job, skip_message in iter_archive_jobs(
            source,
            destination,
            archiver,
            use_slash=use_slash,
            ignore_rules=ignore_rules,
        ):
            if job is None:
                log.write(skip_message)
                continue

            display_command = [
                archiver.executable,
                *archiver.arguments,
                str(job.archive_path),
                *(job.file_specs or (job.file_spec,)),
            ]
            log.write(f'[:->] {timestamp()} "{job.directory}"')
            log.write(
                f"[:=>] {timestamp()} {source_parent}>"
                f"{subprocess.list2cmdline(display_command)}"
            )

            command = command_for_job(executable, archiver, job)
            archive_started_at = local_now()
            try:
                result = subprocess.run(command, cwd=source_parent, check=False)
            except OSError as error:
                elapsed = duration_stamp(local_now() - archive_started_at)
                log.write(
                    f"[:!{ExitCode.ARCHIVER_LAUNCH_FAILED}] {timestamp()} <{elapsed}> "
                    f'Failed to launch {archiver.executable}: "{error}"'
                )
                highest_return_code = max(
                    highest_return_code,
                    int(ExitCode.ARCHIVER_LAUNCH_FAILED),
                )
                continue

            archiver_was_run = True
            return_code = result.returncode
            elapsed = duration_stamp(local_now() - archive_started_at)
            status_message, artifact_exists = archive_status(job.archive_path)

            if return_code == 0 and not artifact_exists:
                log.write(
                    f"[:!{ExitCode.ARCHIVE_NOT_CREATED}] {timestamp()} <{elapsed}> "
                    f"{archiver.executable} returned ErrorCode = 0, {status_message}"
                )
                highest_return_code = max(
                    highest_return_code,
                    int(ExitCode.ARCHIVE_NOT_CREATED),
                )
            elif return_code == 0:
                log.write(f"[:=0] {timestamp()} <{elapsed}> {status_message}")
            elif return_code == archiver.nothing_to_do_code:
                log.write(
                    f"[:={return_code}] {timestamp()} <{elapsed}> "
                    f"{archiver.error_message(return_code)}, {status_message}"
                )
                nothing_to_do_seen = True
            else:
                log.write(
                    f"[:!{return_code}] {timestamp()} <{elapsed}> "
                    f"{archiver.error_message(return_code)}, {status_message}"
                )
                highest_return_code = max(highest_return_code, return_code)

            log.write()

        tree_elapsed = duration_stamp(local_now() - tree_started_at)
        if not archiver_was_run and highest_return_code == 0:
            highest_return_code = int(ExitCode.ARCHIVER_NOT_RUN)
            final_message = (
                f"[:<<] {timestamp()} <{tree_elapsed}> The archiver has never been launched. "
                f"Details: {log_path}"
            )
        elif highest_return_code:
            final_message = (
                f"[!<<] {timestamp()} <{tree_elapsed}> Finished with highest error code: "
                f"[{highest_return_code}]. Details: {log_path}"
            )
        elif nothing_to_do_seen:
            final_message = (
                f'[!<<] {timestamp()} <{tree_elapsed}> Finished with "Nothing to do" warnings. '
                f"Details: {log_path}"
            )
        else:
            final_message = (
                f"[:<<] {timestamp()} <{tree_elapsed}> Successfully Finished "
                f"[RC=0]. Details: {log_path}"
            )
        log.write(final_message)

    return highest_return_code


def file_snapshot(job: ArchiveJob, archiver: ArchiverConfig,
                  rules: Sequence[IgnoreRule], source: Path, *, hashes: bool) -> dict:
    """Capture precisely the immediate files selected for this directory."""
    files = {}
    for path in sorted(job.directory.iterdir(), key=lambda item: item.name.casefold()):
        stat = path.stat()
        if not stat_module.S_ISREG(stat.st_mode):
            continue
        if any(rule.matches(path.relative_to(source), is_directory=False) for rule in rules):
            continue
        if archiver.file_mask not in ("*", "*.*") and not fnmatch.fnmatchcase(
            path.name.casefold(), archiver.file_mask.casefold()
        ):
            continue
        value = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        if hashes:
            with path.open("rb") as handle:
                value["sha256"] = hashlib.file_digest(handle, "sha256").hexdigest()
            after = path.stat()
            if (stat.st_size, stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError(f'Source changed while hashing: "{path}"')
        files[path.name] = value
    return files


def artifact_snapshot(archive_path: Path) -> dict:
    return {path.name: {"size": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns}
            for path in find_archive_artifacts(archive_path)}


def metadata_matches(previous: Mapping[str, Any], current: Mapping[str, Any], *, fft: bool) -> bool:
    """Compare recorded metadata, allowing only FAT timestamp rounding when requested."""
    if not fft:
        return previous == current
    if previous.keys() != current.keys():
        return False
    return all(
        abs(previous[key] - value) < 2_000_000_000
        if key == "mtime_ns" else previous[key] == value
        for key, value in current.items()
    )


def snapshots_match(previous: dict | None, current: dict, *, fft: bool) -> bool:
    if previous is None or previous.keys() != current.keys():
        return False
    return all(metadata_matches(previous[name], value, fft=fft)
               for name, value in current.items())


def replace_with_retry(source: Path, destination: Path) -> None:
    """Allow transient Windows sharing/lock violations to clear before failing."""
    delays = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.0)
    for attempt in range(len(delays) + 1):
        try:
            source.replace(destination)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in (32, 33) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def save_backup_state(path: Path, state: dict) -> None:
    """Replace the state atomically, flushing the new contents before promotion."""
    descriptor, temporary = tempfile.mkstemp(prefix=".arctree-state-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_backup_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "sources": {}}
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("sources"), dict):
        raise ValueError("Unsupported or invalid backup state")
    for scope in state["sources"].values():
        if not isinstance(scope, dict):
            raise ValueError("Invalid source state")
        for entry in scope.values():
            if not isinstance(entry, dict) or not isinstance(entry.get("archive"), str):
                raise ValueError("Invalid archive state")
            if not isinstance(entry.get("files", {}), dict) or not isinstance(entry.get("artifacts", {}), dict):
                raise ValueError("Invalid file or artifact state")
            for value in entry.get("files", {}).values():
                if not isinstance(value, dict) or not isinstance(value.get("size"), int) or not isinstance(value.get("mtime_ns"), int):
                    raise ValueError("Invalid file metadata in backup state")
            name = entry["archive"]
            if name in ("", ".", "..") or Path(name).name != name or "/" in name or "\\" in name or ":" in name:
                raise ValueError("Unsafe archive filename in backup state")
    return state


def promote_archive(staged: Path, target: Path, rollback: Path) -> None:
    """Replace all volumes, rolling back on an ordinary filesystem failure."""
    moved_old = []
    moved_new = []
    try:
        for old in find_archive_artifacts(target):
            saved = rollback / old.name
            replace_with_retry(old, saved)
            moved_old.append((saved, old))
        for new in find_archive_artifacts(staged):
            final = target.parent / new.name
            replace_with_retry(new, final)
            moved_new.append(final)
    except OSError:
        for new in moved_new:
            new.unlink(missing_ok=True)
        for saved, old in moved_old:
            replace_with_retry(saved, old)
        raise


def run_incremental_backup(
    source: Path, destination: Path, archiver: ArchiverConfig, executable: Path, *,
    use_slash: bool, invocation: Sequence[str], ignore_rules: Sequence[IgnoreRule] = (),
    rebuild: bool = False, verify_content: bool = False, fft: bool = False,
) -> int:
    """Checkpoint successful folders and publish archives only after source verification."""
    state_path = destination / ".arctree-state.json"
    lock_path = destination / ".arctree-state.lock"
    try:
        lock = lock_path.open("x", encoding="utf-8")
    except OSError as error:
        raise ArcTreeError(f'Cannot lock backup destination "{destination}": {error}', ExitCode.BACKUP_STATE_ERROR) from error
    try:
        with lock:
            lock.write(f"pid={os.getpid()}\n")
            lock.flush()
            state = load_backup_state(state_path)
            # Scopes keep different archivers and naming styles independent.
            key = json.dumps([os.path.normcase(str(source)), archiver.name, use_slash], ensure_ascii=False)
            entries = state["sources"].setdefault(key, {})
            settings = asdict(archiver)
            settings["executable_path"] = str(executable)
            settings["executable_mtime_ns"] = executable.stat().st_mtime_ns
            settings["hashes"] = verify_content
            fingerprint = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
            log_path = destination / f"{source.name or drive_sign(source)}_{timestamp(for_filename=True)}_IncrementalTree.Log"
            highest = 0
            with log_path.open("w", encoding="utf-8") as handle:
                log = BackupLog(handle)
                log.write(f"[:>>] {timestamp()} {subprocess.list2cmdline(list(invocation))}")
                # Exhaust the walk and inspect every selected file before permitting cleanup.
                scanned = list(iter_archive_jobs(source, destination, archiver,
                    use_slash=use_slash, ignore_rules=ignore_rules))
                jobs = []
                for job, message in scanned:
                    if job is None:
                        log.write(message)
                    else:
                        files = file_snapshot(job, archiver, ignore_rules, source, hashes=verify_content)
                        if files:
                            jobs.append((job, files))
                owned_names = {entry["archive"].casefold() for entry in entries.values()}
                requested_names = owned_names | {job.archive_path.name.casefold() for job, _ in jobs}
                for other_key, other_entries in state["sources"].items():
                    if other_key != key and requested_names.intersection(
                        entry["archive"].casefold() for entry in other_entries.values()
                    ):
                        raise ValueError("Archive names collide with another incremental source or mode")
                active = {job.directory.relative_to(source).as_posix() for job, _ in jobs}
                for job, before in jobs:
                    relative = job.directory.relative_to(source).as_posix()
                    previous = entries.get(relative, {})
                    artifacts = artifact_snapshot(job.archive_path)
                    same_settings = previous.get("settings") == fingerprint
                    if (not rebuild and not previous.get("pending") and same_settings
                        and snapshots_match(previous.get("files"), before, fft=fft) and artifacts
                        and snapshots_match(previous.get("artifacts"), artifacts, fft=fft)):
                        log.write(f'[:==] {timestamp()} Unchanged: "{job.directory}"')
                        continue
                    old_files = previous.get("files", {})
                    must_rebuild = (rebuild or previous.get("pending") or not same_settings
                        or not artifacts or set(artifacts) != {job.archive_path.name}
                        or not snapshots_match(previous.get("artifacts"), artifacts, fft=fft)
                        or bool(set(old_files) - set(before))
                        or previous.get("archive") != job.archive_path.name
                        or any(name in old_files and not metadata_matches(old_files[name], value, fft=fft)
                               and (value["mtime_ns"] <= old_files[name]["mtime_ns"]
                                    or value["size"] == old_files[name]["size"])
                               for name, value in before.items()))
                    # Persist pending before launching; interrupted updates must never be skipped.
                    entries[relative] = {**previous, "archive": previous.get("archive", job.archive_path.name), "pending": True}
                    save_backup_state(state_path, state)
                    log.write(f'[:->] {timestamp()} {"Rebuild" if must_rebuild else "Update"}: "{job.directory}"')
                    # Keep staging on failure, including rollback volumes, for recovery.
                    staging = Path(tempfile.mkdtemp(prefix=".arctree-work-", dir=destination))
                    rollback = staging / "previous"
                    rollback.mkdir()
                    staged_path = staging / job.archive_path.name
                    operation = "preparing the working archive"
                    try:
                        if not must_rebuild:
                            for artifact in find_archive_artifacts(job.archive_path):
                                shutil.copy2(artifact, staging / artifact.name)
                        staged_job = replace(job, archive_path=staged_path)
                        command = command_for_job(executable, archiver, staged_job)
                        log.write(f"[:=>] {subprocess.list2cmdline(command)}")
                        operation = "running the archiver"
                        result = subprocess.run(command, cwd=source.parent, check=False)
                        if result.returncode != 0:
                            log.write(f"[:!{result.returncode}] {archiver.error_message(result.returncode)}; previous archive retained")
                            highest = max(highest, abs(result.returncode))
                            shutil.rmtree(staging)
                            continue
                        if not find_archive_artifacts(staged_path):
                            log.write(f"[:!106] No archive created: {staged_path}")
                            highest = max(highest, int(ExitCode.ARCHIVE_NOT_CREATED))
                            shutil.rmtree(staging)
                            continue
                        operation = "checking source files after archiving"
                        after = file_snapshot(job, archiver, ignore_rules, source, hashes=verify_content)
                        if before != after:
                            log.write(f'[:!109] Source changed during archiving: "{job.directory}"; previous archive retained')
                            highest = max(highest, int(ExitCode.SOURCE_CHANGED))
                            shutil.rmtree(staging)
                            continue
                        operation = "replacing the destination archive"
                        promote_archive(staged_path, job.archive_path, rollback)
                        # An extension change leaves a different old archive to remove.
                        if previous.get("archive") and previous["archive"] != job.archive_path.name:
                            for old in find_archive_artifacts(destination / previous["archive"]):
                                old.unlink()
                        entries[relative] = {"archive": job.archive_path.name, "files": after,
                            "settings": fingerprint, "artifacts": artifact_snapshot(job.archive_path)}
                        operation = "saving state after archive replacement"
                        save_backup_state(state_path, state)
                        operation = "removing the working directory"
                        shutil.rmtree(staging)
                        log.write(f'[:=0] {timestamp()} "{job.archive_path}"')
                    except OSError as error:
                        log.write(f'[:!108] Failed while {operation}: {error}; recovery files: "{staging}"')
                        highest = max(highest, int(ExitCode.BACKUP_STATE_ERROR))
                # Only a successful source run can remove archives for vanished/empty/excluded folders.
                if highest == 0:
                    # Recheck the entire tree before deleting: an empty folder may have
                    # received files, or an ignored directory may have become readable.
                    final_jobs = []
                    for final_job, _ in iter_archive_jobs(source, destination, archiver,
                            use_slash=use_slash, ignore_rules=ignore_rules):
                        if final_job is not None:
                            files = file_snapshot(final_job, archiver, ignore_rules, source, hashes=verify_content)
                            if files:
                                final_jobs.append((final_job.directory, files))
                    if final_jobs != [(job.directory, files) for job, files in jobs]:
                        highest = int(ExitCode.SOURCE_CHANGED)
                        log.write("[:!109] Source tree changed during backup; obsolete archives retained")
                if highest == 0:
                    for relative in list(entries):
                        if relative not in active:
                            old_path = destination / entries[relative]["archive"]
                            for artifact in find_archive_artifacts(old_path):
                                artifact.unlink()
                            del entries[relative]
                            save_backup_state(state_path, state)
                            log.write(f'[:--] {timestamp()} Removed obsolete archive: "{old_path}"')
                log.write(f'{"[!<<]" if highest else "[:<<]"} {timestamp()} Finished [RC={highest}]')
            return highest
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ArcTreeError(f'Incremental backup failed: {error}', ExitCode.BACKUP_STATE_ERROR) from error
    finally:
        lock_path.unlink(missing_ok=True)


def create_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compress every folder in a tree into a separate archive",
        epilog='Sources: use sourcePath or @listfile (UTF-8, one folder per line). '
               'Example: python ArcTree.py @backup.lst D:\\Backup',
    )
    parser.add_argument(
        "source_path",
        nargs="?",
        metavar="sourcePath",
        help='top folder of the source tree or "@listfile" with multiple folders',
    )
    parser.add_argument(
        "destination_path",
        nargs="?",
        type=Path,
        metavar="destPath",
        help="existing destination folder for archives and the log",
    )
    parser.add_argument(
        "-a",
        "--archiver",
        default=DEFAULT_ARCHIVER,
        help=f"archiver configuration name (default: {DEFAULT_ARCHIVER})",
    )
    name_style = parser.add_mutually_exclusive_group()
    name_style.add_argument(
        "-s",
        "--slash",
        dest="use_slash",
        action="store_true",
        help=f'use "{DIVISION_SLASH}" as the path delimiter (default)',
    )
    name_style.add_argument(
        "-b",
        "--square",
        "--square-brackets",
        "--square_brackets",
        dest="use_slash",
        action="store_false",
        help="enclose every path component in square brackets",
    )
    parser.set_defaults(use_slash=True)
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"archiver configuration file; built-in defaults if absent (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--export-config",
        type=Path,
        nargs="?",
        const=DEFAULT_CONFIG_PATH,
        metavar="FILE",
        help="export built-in defaults and exit (default: ArcTree.json beside script)",
    )
    parser.add_argument(
        "--exclude-from",
        type=Path,
        metavar="FILE",
        help="additional UTF-8 ignore rules for every source; .arctreeignore in each source root is loaded automatically",
    )
    parser.add_argument("--incremental", action="store_true",
                        help="skip unchanged folders using .arctree-state.json in destination")
    parser.add_argument("--rebuild", action="store_true",
                        help="rebuild every archive safely; implies --incremental")
    parser.add_argument("--verify-content", action="store_true",
                        help="compare SHA-256 file hashes; implies --incremental and reads all files")
    parser.add_argument("--fft", action="store_true",
                        help="allow timestamp differences below 2 seconds between runs (FAT precision); implies --incremental")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = create_argument_parser()
    arguments = parser.parse_args(argv)

    try:
        if arguments.export_config is not None:
            export_config(arguments.export_config)
            print(f'Configuration exported to "{arguments.export_config}"')
            return 0
        if arguments.source_path is None or arguments.destination_path is None:
            parser.error("sourcePath and destPath are required unless --export-config is used")
        archivers = load_archiver_configs(arguments.config)
        if arguments.archiver not in archivers:
            available = ", ".join(sorted(archivers))
            raise ArcTreeError(
                f'Unknown archiver "{arguments.archiver}". Available: {available}',
                ExitCode.INVALID_ARGUMENTS,
            )

        destination = existing_directory(arguments.destination_path)
        sources = load_source_paths(arguments.source_path)
        for source in sources:
            validate_source_and_destination(source, destination)
        validate_unique_source_namespaces(sources)

        common_rules = load_ignore_rules(arguments.exclude_from) if arguments.exclude_from else ()
        source_rules = {
            source: (*load_ignore_rules(source / ".arctreeignore", optional=True), *common_rules)
            for source in sources
        }
        archiver = archivers[arguments.archiver]
        executable = resolve_executable(archiver.executable)
        invocation = [sys.argv[0], *(argv if argv is not None else sys.argv[1:])]
        highest_return_code = 0
        for source_number, source in enumerate(sources, start=1):
            if len(sources) > 1:
                print(
                    f"\n=== Source {source_number}/{len(sources)}: {source} ===\n",
                    flush=True,
                )
            backup_runner = run_incremental_backup if (arguments.incremental or arguments.rebuild or arguments.verify_content or arguments.fft) else run_backup
            extra_options = {"rebuild": arguments.rebuild, "verify_content": arguments.verify_content, "fft": arguments.fft} if backup_runner is run_incremental_backup else {}
            return_code = backup_runner(
                source,
                destination,
                archiver,
                executable,
                use_slash=arguments.use_slash,
                invocation=invocation,
                ignore_rules=source_rules[source],
                **extra_options,
            )
            highest_return_code = max(highest_return_code, return_code)
        return highest_return_code
    except ArcTreeError as error:
        parser.exit(int(error.return_code), f"{parser.prog}: Error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
