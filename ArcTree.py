"""Archive every directory in a tree into a separate archive.

By default, only immediate files are added to each directory's archive.
Optional size and depth limits combine small subtrees into one archive.
Paths inside archives remain relative to the parent of the source tree.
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
import signal
import socket
import stat as stat_module
import subprocess
import sys
import tarfile
import uuid
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from pathlib import Path, PureWindowsPath
from typing import Any, TextIO

FULLWIDTH_SOLIDUS = "\N{FULLWIDTH SOLIDUS}"
DEFAULT_ARCHIVER = "rar"
DEFAULT_CONFIG_PATH = Path(__file__).with_name("ArcTree.json")
STATE_FILENAME = ".arctree-state.json"
STATE_BACKUP_FILENAME = STATE_FILENAME + ".bak"
LOCK_FILENAME = ".arctree-state.lock"
WORK_PREFIX = ".arctree-work-"
QUARANTINE_PREFIX = ".arctree-quarantine-"
FILE_LIST_PREFIX = ".arctree-list-"
WINDOWS_COMMAND_LINE_LIMIT = 32767
# Built-in defaults; external JSON files replace this configuration in full.
DEFAULT_CONFIG: dict[str, Any] = {'volume_size_bytes': 4294963200,
 'archivers': {'zip': {'executable': 'PkZipC',
                       'extension': 'zip',
                       'arguments': ['-add=update',
                                     '-span={volume_size_bytes}',
                                     '-level=5',
                                     '-deflate64',
                                     '-silent=normal',
                                     '-UTF8',
                                     '-path=current'],
                       'file_mask': '*.*',
                       'nothing_to_do_code': 8,
                       'store_only': None,
                       # Exact lists already include descendants; -recurse would
                       # also pick matching names from excluded directories.
                       'recursive_arguments': ['-add=update',
                                               '-span={volume_size_bytes}',
                                               '-level=5', '-deflate64',
                                               '-silent=normal', '-UTF8',
                                               '-path=current'],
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
                       'arguments': ['u', '-m3', '-ma5', '-md32m', '-htc',
                                     '-os', '-ts', '-idq', '-v{volume_size_bytes}b'],
                       'file_mask': '*.*',
                       'nothing_to_do_code': 10,
                       'store_only': '-ms',
                       'recursive_arguments': ['u', '-m3', '-ma5', '-md32m', '-htc',
                                               '-os', '-ts', '-idq', '-v{volume_size_bytes}b',
                                               '-r-', '-scfl'],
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
                                    '-m0=LZMA2', '-mmt=on', '-mx5', '-md=32m',
                                    '-mfb=32', '-ms=8g', '-mqs=on',
                                    '-snl', '-mtc=on', '-mta=on',
                                    '-sccUTF-8', '-bb0', '-bsp2',
                                    '-x!*\\',
                                    '-scsUTF-8'],
                      'file_mask': '*',
                      'nothing_to_do_code': None,
                      'store_only': None,
                      'recursive_arguments': ['u', '-v{volume_size_bytes}b', '-t7z',
                                              '-r-', '-m0=LZMA2', '-mmt=on', '-mx5',
                                              '-md=32m', '-mfb=32', '-ms=8g', '-mqs=on',
                                              '-snl', '-mtc=on', '-mta=on',
                                              '-sccUTF-8', '-bb0', '-bsp2',
                                              '-scsUTF-8', '-spf'],
                      'exit_codes': {'1': 'Warning (Non fatal error(s)). For example, '
                                          'one or more files were locked by some other '
                                          'application, so they were not compressed.',
                                     '2': 'Fatal error',
                                     '7': 'Command line error',
                                     '8': 'Not enough memory for operation',
                                     '255': 'User stopped the process'}},
               'tar.zst': {'backend': 'tar.zst', 'extension': 'tar.zst',
                           'file_mask': '*', 'compression_level': 12, 'threads': -1}}}

IGNORED_FILE_NAMES = frozenset({"desktop.ini", "thumbs.db"})
IGNORED_DIRECTORY_NAMES = frozenset({".tmp.drivedownload", ".tmp.driveupload"})


class ExitCode(IntEnum):
    """ArcTree-specific process return codes."""

    STATUS_PROBLEMS = 1
    INVALID_ARGUMENTS = 101
    PATH_NOT_FOUND = 102
    PATH_NOT_DIRECTORY = 103
    ARCHIVER_NOT_FOUND = 104
    ARCHIVER_NOT_RUN = 105
    ARCHIVE_NOT_CREATED = 106
    ARCHIVER_LAUNCH_FAILED = 107
    BACKUP_STATE_ERROR = 108
    SOURCE_CHANGED = 109
    INTERRUPTED = 130


class ArcTreeError(Exception):
    """An expected command-line error with a stable process return code."""

    def __init__(self, message: str, return_code: ExitCode) -> None:
        super().__init__(message)
        self.return_code = return_code


@dataclass(frozen=True, slots=True)
class ArchiverConfig:
    """Validated configuration for an external command or the internal TAR+Zstandard writer."""

    name: str
    executable: str
    extension: str
    arguments: tuple[str, ...]
    file_mask: str
    nothing_to_do_code: int | None
    exit_codes: Mapping[int, str]
    store_only: str | None = None
    recursive_arguments: tuple[str, ...] | None = None
    backend: str = "command"
    compression_level: int = 12
    threads: int = -1

    @classmethod
    def from_mapping(
        cls,
        name: str,
        value: Mapping[str, Any],
        *,
        volume_size_bytes: int,
    ) -> ArchiverConfig:
        backend = value.get("backend", "command")
        if backend not in ("command", "tar.zst"):
            raise ValueError(f'archiver "{name}": backend must be "command" or "tar.zst"')
        if backend == "tar.zst":
            value = {"executable": "TAR+Zstandard", "arguments": [], "recursive_arguments": [],
                     "file_mask": "*", "exit_codes": {}, **value}
            if value["arguments"] != [] or value["recursive_arguments"] != [] or value.get("store_only") is not None:
                raise ValueError(f'archiver "{name}": tar.zst does not accept command arguments or store_only')
        level, threads = value.get("compression_level", 12), value.get("threads", -1)
        if type(level) is not int or not 1 <= level <= 22:
            raise ValueError(f'archiver "{name}": compression_level must be an integer from 1 to 22')
        if type(threads) is not int or threads < -1:
            raise ValueError(f'archiver "{name}": threads must be an integer >= -1')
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

        recursive_value = value.get("recursive_arguments")
        if recursive_value is not None and (
            not isinstance(recursive_value, list) or (not recursive_value and backend == "command")
            or not all(isinstance(argument, str) for argument in recursive_value)
        ):
            raise ValueError(
                f'archiver "{name}": "recursive_arguments" must be a non-empty list of strings or null'
            )

        try:
            arguments = tuple(
                argument.format(volume_size_bytes=volume_size_bytes)
                for argument in arguments_value
            )
            recursive_arguments = tuple(
                argument.format(volume_size_bytes=volume_size_bytes)
                for argument in recursive_value
            ) if recursive_value is not None else None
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

        store_only = value.get("store_only")
        if store_only is not None and (
            not isinstance(store_only, str) or not store_only.strip()
        ):
            raise ValueError(
                f'archiver "{name}": "store_only" must be a non-empty string or null'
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
            store_only=store_only,
            recursive_arguments=recursive_arguments,
            backend=backend,
            compression_level=level,
            threads=threads,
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
    recursive: bool = False


@dataclass(frozen=True, slots=True)
class ArchiveProblem:
    """One archive family with metadata or ownership problems, including its volumes."""

    name: str
    issues: tuple[tuple[str, str], ...]
    artifacts: tuple[str, ...] = ()


class BackupLog:
    """Console logger with an optional UTF-8 journal and ArcTree's searchable markers."""

    def __init__(self, handle: TextIO | None) -> None:
        self._handle = handle

    def write(self, message: str = "") -> None:
        print(message, flush=True)
        if self._handle is not None:
            self._handle.write(f"{message}\n")
            self._handle.flush()


def write_dry_run_action(
    log: BackupLog, counts: dict[str, int], action: str, archive_path: Path,
    *, source: Path | None = None, detail: str = "",
) -> None:
    counts[action] += 1
    message = f'[{action}] "{archive_path}"'
    if source is not None:
        message += f' <- "{source}"'
    if detail:
        message += f"; {detail}"
    log.write(message)


def write_dry_run_summary(log: BackupLog, counts: Mapping[str, int], return_code: int) -> None:
    log.write("Dry run: " + ", ".join(f"{action}={count}" for action, count in counts.items())
              + f"; RC={return_code}")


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


def file_name_key(name: str) -> str:
    """Keep POSIX names distinct; preserve the existing case-insensitive Windows comparison."""
    return name.casefold() if os.name == "nt" else name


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
        flags = re.IGNORECASE if os.name == "nt" else 0
        rules.append(IgnoreRule(re.compile(prefix + "".join(expression), flags), directories_only))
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
        namespace = file_name_key(archive_name(source, source, use_slash=False))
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

    names = [executable]
    if os.name != "nt" and not explicit_path:
        names.extend({"Rar": ("rar",), "PkZipC": ("pkzipc",), "7z": ("7zz",)}.get(executable, ()))
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(configured_path)
    else:
        candidates.extend(Path.cwd() / name for name in names)
        if os.name == "nt" and configured_path.suffix.lower() != ".exe":
            candidates.append(Path.cwd() / f"{configured_path}.exe")

    for candidate in candidates:
        if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return candidate.resolve()

    located = next((path for name in names if (path := shutil.which(name)) is not None), None)
    if located is None and os.name == "nt" and not configured_path.suffix:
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
            .replace("\\", FULLWIDTH_SOLIDUS)
            .replace("/", FULLWIDTH_SOLIDUS)
        )
        return f"{safe_drive}$"
    return "ROOT$"


def delimit_parts(parts: Iterable[str], *, use_slash: bool) -> str:
    path_parts = tuple(parts)
    if use_slash:
        return FULLWIDTH_SOLIDUS.join(path_parts)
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
    if all(file_name_key(file_name) in IGNORED_FILE_NAMES for file_name in file_names):
        return "[:..]"
    if file_name_key(directory.name) in IGNORED_DIRECTORY_NAMES:
        return "[:..]"
    return ""


def relative_file_spec(source_parent: Path, directory: Path, file_mask: str) -> str:
    """Build a host-relative path without interpreting characters inside a filename."""

    relative_parts = directory.relative_to(source_parent).parts
    separator = "\\" if os.name == "nt" else "/"
    if os.name == "nt":
        file_mask = file_mask.replace("/", separator)
    return "." + separator + separator.join((*relative_parts, file_mask))


def raise_walk_error(error: OSError) -> None:
    """Never mistake an unreadable subtree for deleted source data."""
    raise error



def iter_directory_jobs(
    source: Path,
    destination: Path,
    archiver: ArchiverConfig,
    *,
    use_slash: bool,
    ignore_rules: Sequence[IgnoreRule] = (),
    walk_root: Path | None = None,
) -> Iterable[tuple[Path, ArchiveJob | None, str]]:
    """Select immediate files while pruning excluded directories before traversal."""

    source_parent = source.parent
    for directory, directory_names, file_names in (walk_root or source).walk(on_error=raise_walk_error):
        for child in list(directory_names):
            relative = (directory / child).relative_to(source)
            if file_name_key(child) in IGNORED_DIRECTORY_NAMES or any(
                rule.matches(relative, is_directory=True) for rule in ignore_rules
            ):
                directory_names.remove(child)
                yield directory / child, None, f'[:..] {timestamp()} "{directory / child}" (excluded directory)'
        directory_names.sort(key=file_name_key)
        original_files = file_names
        file_names = [
            name for name in file_names
            if not any(rule.matches((directory / name).relative_to(source), is_directory=False)
                       for rule in ignore_rules)
        ]
        file_names.sort(key=file_name_key)
        if original_files and not file_names:
            yield directory, None, f'[:..] {timestamp()} "{directory}" (all files excluded)'
            continue

        skip_marker = directory_skip_marker(directory, file_names)
        if skip_marker:
            yield directory, None, f'{skip_marker} {timestamp()} "{directory}"'
            continue

        # Exact lists keep 7z's source prefix and the selected files identical
        # across ordinary folders, filtered folders and grouped subtrees.
        explicit_files = archiver.recursive_arguments is not None or len(file_names) != len(original_files)
        selected_specs = tuple(
            relative_file_spec(source_parent, directory, file_name)
            for file_name in file_names
            if archiver.file_mask in ("*", "*.*") or fnmatch.fnmatchcase(
                file_name_key(file_name), file_name_key(archiver.file_mask)
            )
        ) if explicit_files else ()
        if explicit_files and not selected_specs:
            yield directory, None, f'[:..] {timestamp()} "{directory}" (no files matching mask)'
            continue
        name = archive_name(source, directory, use_slash=use_slash)
        yield (
            directory,
            ArchiveJob(
                directory=directory,
                archive_path=destination / f"{name}.{archiver.extension}",
                file_spec=relative_file_spec(
                    source_parent, directory, archiver.file_mask
                ),
                file_specs=selected_specs,
            ),
            "",
        )


def iter_archive_jobs(
    source: Path,
    destination: Path,
    archiver: ArchiverConfig,
    *,
    use_slash: bool,
    ignore_rules: Sequence[IgnoreRule] = (),
    group_size: int | None = None,
    group_depth: int = 0,
) -> Iterable[tuple[ArchiveJob | None, str]]:
    """Select disjoint archives; eligible small subtrees replace their descendant jobs."""
    directories = iter_directory_jobs(source, destination, archiver,
        use_slash=use_slash, ignore_rules=ignore_rules)
    if group_size is None:
        for _, job, message in directories:
            yield job, message
        return
    if archiver.recursive_arguments is None:
        raise ArcTreeError(
            f'Archiver "{archiver.name}" has no recursive_arguments for --group-size',
            ExitCode.INVALID_ARGUMENTS,
        )

    entries = {directory: (job, message) for directory, job, message in directories}
    children: dict[Path, list[Path]] = {directory: [] for directory in entries}
    local_specs: dict[Path, tuple[str, ...]] = {}
    sizes: dict[Path, int] = {}
    for directory, (job, _) in entries.items():
        if directory != source:
            children[directory.parent].append(directory)
        if job is not None:
            files = file_snapshot(job, archiver, ignore_rules, source, hashes=False)
            if files:
                sizes[directory] = sum(value["size"] for value in files.values())
                local_specs[directory] = tuple(
                    relative_file_spec(source.parent, directory, name) for name in files
                )
    # Each selected file is stat-ed once; totals then flow from children to parents.
    for directory in sorted(entries, key=lambda path: len(path.parts), reverse=True):
        if directory != source and directory in sizes:
            sizes[directory.parent] = sizes.get(directory.parent, 0) + sizes[directory]

    pending = [source]
    while pending:
        directory = pending.pop()
        if (len(directory.relative_to(source).parts) > group_depth
                and directory in sizes and sizes[directory] < group_size):
            specs = []
            subtree = [directory]
            while subtree:
                child = subtree.pop()
                specs.extend(local_specs.get(child, ()))
                subtree.extend(reversed(sorted(children[child], key=lambda path: file_name_key(path.name))))
            name = archive_name(source, directory, use_slash=use_slash)
            yield ArchiveJob(
                directory, destination / f"{name}.{archiver.extension}",
                relative_file_spec(source.parent, directory, archiver.file_mask),
                tuple(specs), recursive=True,
            ), ""
            continue
        yield entries[directory]
        pending.extend(reversed(sorted(children[directory], key=lambda path: file_name_key(path.name))))


def is_archive_artifact(archive_name: str, file_name: str) -> bool:
    """Match a nominal archive filename to a regular result or one of its volumes."""
    expected_name = file_name_key(archive_name)
    candidate_name = file_name_key(file_name)
    archive_path = Path(expected_name)
    if candidate_name == expected_name:
        return True
    if candidate_name.startswith(f"{expected_name}."):
        if candidate_name.removeprefix(f"{expected_name}.").isdigit():
            return True
    if archive_path.suffix.lower() == ".rar":
        return bool(re.fullmatch(re.escape(archive_path.stem) + r"\.part\d+" + re.escape(archive_path.suffix), candidate_name))
    if archive_path.suffix.lower() == ".zip":
        return bool(re.fullmatch(re.escape(archive_path.stem) + r"\.z\d+", candidate_name))
    return False


def reject_name_alias(directory: Path, name: str, existing_names: set[str]) -> None:
    """Refuse a POSIX lookup that aliases a differently spelled existing name on this filesystem."""
    if os.name != "nt" and name not in existing_names and backup_marker_exists(directory / name):
        raise ArcTreeError(f'Filename conflict: "{directory / name}" aliases a differently spelled existing name; '
                           "use distinct archive names or a case-sensitive destination",
                           ExitCode.INVALID_ARGUMENTS)


def find_archive_artifacts(archive_path: Path) -> list[Path]:
    """Find a regular archive or its RAR/7z split-volume files."""
    candidates = archive_path.parent.iterdir()
    if os.name != "nt":
        candidates = list(candidates)
        reject_name_alias(archive_path.parent, archive_path.name, {path.name for path in candidates})
    artifacts = [candidate for candidate in candidates
                 if candidate.is_file() and is_archive_artifact(archive_path.name, candidate.name)]

    return sorted(artifacts, key=lambda item: file_name_key(item.name))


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
    *,
    file_list: Path | None = None,
) -> list[str]:
    # These arguments accept exact UTF-8 paths and preserve their archive paths;
    # ordinary wildcard arguments (notably 7z's) are not interchangeable with them.
    arguments = archiver.recursive_arguments if job.recursive or file_list is not None else archiver.arguments
    if arguments is None:
        raise ArcTreeError(
            f'Archiver "{archiver.name}" has no recursive_arguments for UTF-8 file lists',
            ExitCode.INVALID_ARGUMENTS,
        )
    return [
        str(executable),
        *arguments,
        str(job.archive_path),
        *([f"@{file_list}"] if file_list is not None else job.file_specs or (job.file_spec,)),
    ]


def backup_marker_exists(path: Path) -> bool:
    """Inspect backup markers without treating unreadable or broken links as absent."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise ArcTreeError(f'Cannot inspect backup marker "{path}": {error}',
                           ExitCode.BACKUP_STATE_ERROR) from error
    return True


def process_is_running(pid: int) -> bool:
    """Probe a local PID without signalling it; an inaccessible process raises OSError."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    # os.kill(pid, 0) terminates the target on Windows rather than probing it.
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: no such PID
            return False
        raise ctypes.WinError(error)
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result not in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 258
    finally:
        kernel.CloseHandle(handle)


@dataclass(frozen=True)
class BackupLockInfo:
    pid: int | None
    host: str | None
    running: bool | None
    detail: str


def inspect_backup_lock(path: Path, *, handle: TextIO | None = None) -> BackupLockInfo:
    """Read legacy PID-only or PID/host metadata; uncertainty never proves a stale lock."""
    pid, host = None, None
    try:
        value = path.lstat()
        if (not stat_module.S_ISREG(value.st_mode)
                or getattr(value, "st_file_attributes", 0) & getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("lock path is not a regular file or is a link")
        if handle is None:
            with path.open(encoding="utf-8") as source:
                contents = source.read(1024)
        else:
            opened = os.fstat(handle.fileno())
            if (opened.st_dev, opened.st_ino) != (value.st_dev, value.st_ino):
                raise ValueError("lock was replaced while opening it")
            handle.seek(0)
            contents = handle.read(1024)
        after = path.lstat()
        if (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("lock changed while reading it")
        lines = contents.splitlines()
        fields = dict(line.split("=", 1) for line in lines)
        if (len(contents) == 1024 or len(fields) != len(lines) or set(fields) - {"pid", "host"}
                or not re.fullmatch(r"[1-9][0-9]{0,9}", fields.get("pid", ""))):
            raise ValueError("missing or invalid owner metadata")
        pid = int(fields["pid"])
        if pid > 0x7fffffff:
            raise ValueError("invalid owner PID")
        host = fields.get("host")
        if host is not None and (not host or host.casefold() != socket.gethostname().casefold()):
            return BackupLockInfo(pid, host, None, "Owner is on another or unknown host; local PID checks cannot verify it")
        running = process_is_running(pid)
        return BackupLockInfo(pid, host, running, "Owner process is still running" if running
                              else "Owner process is no longer running; the lock is stale")
    except (OSError, ValueError, UnicodeError) as error:
        return BackupLockInfo(pid, host, None, f"Cannot verify the lock owner: {error}")


def backup_lock_error(destination: Path, info: BackupLockInfo | None = None) -> ArcTreeError:
    lock_path = destination / LOCK_FILENAME
    info = info or inspect_backup_lock(lock_path)
    owner = f"PID={info.pid}" if info.pid is not None else "PID unknown"
    if info.host:
        owner += f", host={info.host}"
    return ArcTreeError(
        f'Backup destination is locked: "{destination}"\n'
        f'Lock file: "{lock_path}"; {owner}. {info.detail}.\n'
        "A lock may remain after a crash or reboot. --force only reclaims a lock whose owner is confirmed absent; "
        "running or unverifiable owners remain protected.\n"
        f'To recover a stale lock, preview: ArcTree.py archive cleanup "{destination}" --unfinished --force --dry-run; '
        "then repeat without --dry-run. If ownership cannot be verified, confirm that no backup or archiver "
        "is running on the owning computer before manually removing this lock file.",
        ExitCode.BACKUP_STATE_ERROR,
    )


@contextmanager
def exclusive_backup_lock(handle: TextIO):
    """Serialize forced takeovers on the same file; the OS releases this guard after a crash."""
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    try:
        if os.name == "nt":
            # Buffered metadata reads must not overlap Windows' mandatory byte lock.
            handle.seek(1 << 20)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        raise ArcTreeError(f'Lock file is held by another operation: "{handle.name}". '
                           f'--force cannot override an active operating-system lock: {error}',
                           ExitCode.BACKUP_STATE_ERROR) from error
    try:
        handle.seek(0)
        yield
    finally:
        if os.name == "nt":
            handle.seek(1 << 20)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def validate_backup_destination(
    destination: Path, *, incremental: bool, lock_owned: bool = False, force: bool = False,
) -> None:
    """Require a compatible mode and reject a foreign lock without modifying either marker."""
    if not lock_owned and backup_marker_exists(destination / LOCK_FILENAME):
        info = inspect_backup_lock(destination / LOCK_FILENAME)
        if not force or info.running is not False:
            raise backup_lock_error(destination, info)
    if not incremental and any(backup_marker_exists(destination / name)
                               for name in (STATE_FILENAME, STATE_BACKUP_FILENAME)):
        raise ArcTreeError(
            f'Destination "{destination}" contains backup state and requires '
            "incremental backup. Add --incremental or an option that implies it; "
            "normal backup is disabled for this destination.",
            ExitCode.INVALID_ARGUMENTS,
        )


@contextmanager
def backup_session(destination: Path, *, incremental: bool, dry_run: bool, force: bool = False):
    """Protect both backup modes with one lock; previews only inspect the destination."""
    validate_backup_destination(destination, incremental=incremental, force=force)
    lock_path = destination / LOCK_FILENAME
    if dry_run:
        if force and backup_marker_exists(lock_path):
            print(f'[UNLOCK] Would reclaim stale lock: "{lock_path}"')
        yield
        return
    recovering = force and backup_marker_exists(lock_path)
    try:
        lock = lock_path.open("r+" if recovering else "x", encoding="utf-8")
    except FileExistsError as error:
        raise backup_lock_error(destination) from error
    except OSError as error:
        raise ArcTreeError(f'Cannot lock backup destination "{destination}": {error}',
                           ExitCode.BACKUP_STATE_ERROR) from error
    owned = not recovering
    try:
        with lock, exclusive_backup_lock(lock):
            if recovering:
                info = inspect_backup_lock(lock_path, handle=lock)
                if info.running is not False:
                    raise backup_lock_error(destination, info)
                owned = True
                print(f'[UNLOCK] Reclaimed stale lock: "{lock_path}"; previous PID={info.pid}')
            # Another backup may have saved state between the preflight and lock acquisition.
            validate_backup_destination(destination, incremental=incremental, lock_owned=True)
            lock.seek(0)
            lock.truncate()
            lock.write(f"pid={os.getpid()}\nhost={socket.gethostname()}\n")
            lock.flush()
            yield
    finally:
        if owned:
            lock_path.unlink(missing_ok=True)


def create_work_directory(parent: Path, *, prefix: str) -> Path:
    """Create a unique work directory, inheriting the destination ACL on Windows."""
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    # tempfile uses mkdir(0700), which installs a private Windows ACL. Archives
    # keep that ACL when renamed out of staging on the same volume.
    for _ in range(100):
        directory = parent / f"{prefix}{uuid.uuid4().hex}"
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        return directory
    raise FileExistsError(f'Cannot create a unique work directory in "{parent}"')


def uses_file_list(archiver: ArchiverConfig, job: ArchiveJob) -> bool:
    return archiver.backend == "command" and (
        job.recursive or bool(job.file_specs and archiver.recursive_arguments is not None))


def load_zstandard():
    """Load the optional writer only when TAR+Zstandard is selected."""
    try:
        import zstandard
    except ImportError as error:
        raise ArcTreeError(
            'TAR+Zstandard requires the zstandard package. Install it with: '
            f'"{sys.executable}" -m pip install -r "{Path(__file__).with_name("requirements-tar-zst.txt")}"',
            ExitCode.ARCHIVER_NOT_FOUND,
        ) from error
    return zstandard


def resolve_archiver(archiver: ArchiverConfig) -> Path:
    if archiver.backend == "tar.zst":
        return Path(load_zstandard().__file__).resolve()
    return resolve_executable(archiver.executable)


def write_tar_zst(archiver: ArchiverConfig, job: ArchiveJob, *, source_parent: Path) -> None:
    """Stream exactly the selected files as PAX TAR; callers publish the staged result after verification."""
    if not job.file_specs:
        raise ArcTreeError("TAR+Zstandard requires an exact, non-empty file selection", ExitCode.INVALID_ARGUMENTS)
    zstandard = load_zstandard()
    try:
        compressor = zstandard.ZstdCompressor(
            level=archiver.compression_level, threads=archiver.threads, write_checksum=True)
        with job.archive_path.open("xb") as output, compressor.stream_writer(output) as stream:
            with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT, dereference=True) as archive:
                for spec in job.file_specs:
                    relative = Path(spec)
                    if relative.drive or relative.root or ".." in relative.parts:
                        raise ValueError(f"Expected a source-relative file: {spec}")
                    path = source_parent.joinpath(*relative.parts)
                    archive.add(path, arcname=relative.as_posix(), recursive=False)
    except (tarfile.TarError, zstandard.ZstdError, ValueError) as error:
        raise ArcTreeError(f'TAR+Zstandard failed: {error}', ExitCode.ARCHIVER_LAUNCH_FAILED) from error


def preview_job_details(executable: Path, archiver: ArchiverConfig, job: ArchiveJob, *,
                        staged: bool = False, file_count: int | None = None) -> str:
    if archiver.backend == "tar.zst":
        count = len(job.file_specs) if file_count is None else file_count
        return f"input=files, files={count}, level={archiver.compression_level}, threads={archiver.threads}"
    return command_details(preview_command(executable, archiver, job, staged=staged), job, file_count=file_count)


def execute_archive_job(executable: Path, archiver: ArchiverConfig, job: ArchiveJob, *,
                        source_parent: Path, log: BackupLog, file_count: int | None = None) -> subprocess.CompletedProcess:
    """Write one staged internal archive or execute the configured external command."""
    if archiver.backend == "tar.zst":
        log.write(f"[:=>] TAR+Zstandard: {preview_job_details(executable, archiver, job, file_count=file_count)}")
        write_tar_zst(archiver, job, source_parent=source_parent)
        return subprocess.CompletedProcess([], 0)
    with prepared_command(executable, archiver, job) as command:
        log.write(f"Command input: {command_details(command, job, file_count=file_count)}")
        log.write(f"[:=>] {subprocess.list2cmdline(command)}")
        return run_archiver(command, cwd=source_parent)


def windows_command_length(command: Sequence[str]) -> int:
    """Count the serialized Windows command in UTF-16 units, including its final NUL."""
    # Quoting adds characters; non-BMP characters occupy two Windows WCHARs.
    return len(subprocess.list2cmdline(command).encode("utf-16-le", errors="surrogatepass")) // 2 + 1


def validate_command_length(command: Sequence[str]) -> None:
    length = windows_command_length(command)
    if os.name == "nt" and length > WINDOWS_COMMAND_LINE_LIMIT:
        raise ArcTreeError(
            f"Windows command line is too long: {length} UTF-16 units including NUL; "
            f"limit is {WINDOWS_COMMAND_LINE_LIMIT}. "
            "Configure recursive_arguments for UTF-8 @file lists, or shorten paths and archiver arguments.",
            ExitCode.ARCHIVER_LAUNCH_FAILED,
        )


def validate_file_list_names(job: ArchiveJob) -> None:
    if any("\n" in spec or "\r" in spec for spec in job.file_specs):
        raise ArcTreeError("An external @file list cannot represent filenames containing line breaks; "
                           "use tar.zst for these files", ExitCode.INVALID_ARGUMENTS)


def preview_command(
    executable: Path, archiver: ArchiverConfig, job: ArchiveJob, *, staged: bool = False,
) -> list[str]:
    """Check the eventual command without creating staging directories or list files."""
    # On Windows work-directory names contain 32 hex digits, so placeholders have
    # the same command-line length as the paths used by the real operation.
    if staged:
        job = replace(job, archive_path=job.archive_path.parent / (WORK_PREFIX + "0" * 32) / job.archive_path.name)
    file_list = (job.archive_path.parent / (FILE_LIST_PREFIX + "0" * 32) / "files.lst"
                 if uses_file_list(archiver, job) else None)
    if file_list is not None:
        validate_file_list_names(job)
    command = command_for_job(executable, archiver, job, file_list=file_list)
    validate_command_length(command)
    return command


def command_details(command: Sequence[str], job: ArchiveJob, *, file_count: int | None = None) -> str:
    input_mode = "list-file" if command[-1].startswith("@") else "arguments" if job.file_specs else "mask"
    if file_count is None and job.file_specs:
        file_count = len(job.file_specs)
    files = f", files={file_count}" if file_count is not None else ""
    limit = f"/{WINDOWS_COMMAND_LINE_LIMIT}" if os.name == "nt" else ""
    return f"input={input_mode}{files}, command_length={windows_command_length(command)}{limit} UTF-16 units including NUL"


@contextmanager
def prepared_command(executable: Path, archiver: ArchiverConfig, job: ArchiveJob):
    """Keep exact UTF-8 input alive outside the source tree; reject oversized Windows commands."""
    if not uses_file_list(archiver, job):
        # Legacy/custom configurations without list support keep their ordinary
        # arguments, but must fail clearly rather than exceed the process limit.
        command = command_for_job(executable, archiver, job)
        validate_command_length(command)
        yield command
        return
    validate_file_list_names(job)
    folder = create_work_directory(job.archive_path.parent, prefix=FILE_LIST_PREFIX)
    try:
        file_list = folder / "files.lst"
        # PKZIP treats quotes and a BOM as filename characters, silently skipping files.
        file_list.write_text("\n".join(job.file_specs) + "\n", encoding="utf-8")
        command = command_for_job(executable, archiver, job, file_list=file_list)
        validate_command_length(command)
        yield command
    finally:
        shutil.rmtree(folder)


def run_archiver(command: Sequence[str], *, cwd: Path) -> subprocess.CompletedProcess:
    """Wait for the direct child to stop before unwinding the destination lock."""
    validate_command_length(command)
    with subprocess.Popen(command, cwd=cwd) as process:
        try:
            while True:
                try:
                    # Windows console signals need Python to regain control even
                    # when the child ignores Ctrl-C or Ctrl-Break.
                    return subprocess.CompletedProcess(command, process.wait(timeout=0.25 if os.name == "nt" else None))
                except subprocess.TimeoutExpired:
                    continue
        except KeyboardInterrupt:
            process.kill()
            process.wait()
            raise


def run_backup(
    source: Path,
    destination: Path,
    archiver: ArchiverConfig,
    executable: Path,
    *,
    use_slash: bool,
    invocation: Sequence[str],
    ignore_rules: Sequence[IgnoreRule] = (),
    group_size: int | None = None,
    group_depth: int = 0,
    dry_run: bool = False,
) -> int:
    """Run archive jobs and journal them, or preview them without creating any files."""

    if archiver.backend == "tar.zst":
        return run_incremental_backup(source, destination, archiver, executable, use_slash=use_slash,
            invocation=invocation, ignore_rules=ignore_rules, group_size=group_size,
            group_depth=group_depth, dry_run=dry_run)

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

    counts = dict.fromkeys(("CREATE", "UPDATE", "REBUILD", "SKIP", "REMOVE"), 0)
    with backup_session(destination, incremental=False, dry_run=dry_run), \
            (nullcontext() if dry_run else log_path.open("w", encoding="utf-8", newline="\n")) as log_handle:
        log = BackupLog(log_handle)
        if dry_run:
            log.write(f'ArcTree backup dry run (normal): "{source}" -> "{destination}"')
            log.write("Existing archives will be passed to the archiver, which decides whether an update is needed.")
        else:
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
            group_size=group_size,
            group_depth=group_depth,
        ):
            if job is None:
                log.write(skip_message)
                continue

            if dry_run:
                try:
                    action = "UPDATE" if find_archive_artifacts(job.archive_path) else "CREATE"
                except OSError as error:
                    raise ArcTreeError(f'Cannot preview archive "{job.archive_path}": {error}',
                                       ExitCode.BACKUP_STATE_ERROR) from error
                write_dry_run_action(log, counts, action, job.archive_path, source=job.directory,
                                     detail=preview_job_details(executable, archiver, job))
                continue

            log.write(f'[:->] {timestamp()} "{job.directory}"')
            archive_started_at = local_now()
            try:
                result = execute_archive_job(executable, archiver, job, source_parent=source_parent, log=log)
            except (OSError, ArcTreeError) as error:
                code = error.return_code if isinstance(error, ArcTreeError) else ExitCode.ARCHIVER_LAUNCH_FAILED
                elapsed = duration_stamp(local_now() - archive_started_at)
                log.write(
                    f"[:!{code}] {timestamp()} <{elapsed}> "
                    f'Failed to launch {archiver.executable}: "{error}"'
                )
                highest_return_code = max(
                    highest_return_code,
                    int(code),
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

        if dry_run:
            validate_backup_destination(destination, incremental=False)
            write_dry_run_summary(log, counts, 0)
            return 0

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
    """Capture selected live files; recursive keys include paths below the job root."""
    if job.recursive:
        files = {}
        for directory, child_job, _ in iter_directory_jobs(
                source, job.archive_path.parent, archiver, use_slash=True,
                ignore_rules=rules, walk_root=job.directory):
            if child_job is not None:
                for name, value in file_snapshot(child_job, archiver, rules, source, hashes=hashes).items():
                    relative = (directory / name).relative_to(job.directory).as_posix()
                    files[relative] = value
        return files
    files = {}
    for path in sorted(job.directory.iterdir(), key=lambda item: file_name_key(item.name)):
        stat = path.stat()
        if not stat_module.S_ISREG(stat.st_mode):
            continue
        if any(rule.matches(path.relative_to(source), is_directory=False) for rule in rules):
            continue
        if archiver.file_mask not in ("*", "*.*") and not fnmatch.fnmatchcase(
            file_name_key(path.name), file_name_key(archiver.file_mask)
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


def state_backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def state_checksum(state: dict) -> str:
    payload = {key: value for key, value in state.items() if key != "sha256"}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def write_state_copy(path: Path, contents: str) -> None:
    """Flush one complete snapshot before atomically replacing its destination."""
    descriptor, temporary = tempfile.mkstemp(prefix=".arctree-state-", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def validate_backup_state(state: dict) -> None:
    if (not isinstance(state, dict) or type(state.get("version")) is not int
            or state["version"] not in (1, 2) or not isinstance(state.get("sources"), dict)):
        raise ValueError("Unsupported or invalid backup state")
    if state["version"] == 1 and ("generation" in state or "sha256" in state):
        raise ValueError("Invalid legacy state envelope")
    if state["version"] == 2 and (type(state.get("generation")) is not int
                                  or state["generation"] < 1):
        raise ValueError("Invalid state generation")
    for scope in state["sources"].values():
        if not isinstance(scope, dict):
            raise ValueError("Invalid source state")
        for entry in scope.values():
            if not isinstance(entry, dict) or not isinstance(entry.get("archive"), str):
                raise ValueError("Invalid archive state")
            if not isinstance(entry.get("files", {}), dict) or not isinstance(entry.get("artifacts", {}), dict):
                raise ValueError("Invalid file or artifact state")
            for value in entry.get("files", {}).values():
                if (not isinstance(value, dict) or type(value.get("size")) is not int
                        or value["size"] < 0 or type(value.get("mtime_ns")) is not int):
                    raise ValueError("Invalid file metadata in backup state")
            name = entry["archive"]
            if (name in ("", ".", "..") or Path(name).name != name
                    or "/" in name or "\\" in name or ":" in name
                    or name.casefold() in {STATE_FILENAME, STATE_BACKUP_FILENAME, ".arctree-state.lock"}):
                raise ValueError("Unsafe archive filename in backup state")
            if "pending" in entry and not isinstance(entry["pending"], bool):
                raise ValueError("Invalid pending flag in backup state")
            work_directories = entry.get("work_directories", {})
            if not isinstance(work_directories, dict):
                raise ValueError("Invalid working directory state")
            for directory, operation in work_directories.items():
                if (not isinstance(directory, str) or not re.fullmatch(r"\.arctree-work-[A-Za-z0-9_-]+", directory)
                        or Path(directory).name != directory or any(char in directory for char in "/\\:")
                        or not isinstance(operation, dict) or not isinstance(operation.get("archive"), str)):
                    raise ValueError("Invalid working directory association")
                target = operation["archive"]
                if (target in ("", ".", "..") or Path(target).name != target
                        or any(char in target for char in "/\\:")
                        or target.casefold() in {STATE_FILENAME, STATE_BACKUP_FILENAME, ".arctree-state.lock"}):
                    raise ValueError("Unsafe working archive filename")
            for artifact, metadata in entry.get("artifacts", {}).items():
                if (not is_archive_artifact(name, artifact) or not isinstance(metadata, dict)
                        or type(metadata.get("size")) is not int or metadata["size"] < 0
                        or type(metadata.get("mtime_ns")) is not int):
                    raise ValueError(f'Invalid archive metadata for "{name}"')


@dataclass(frozen=True)
class BackupStateSnapshot:
    state: dict
    exists: bool
    issues: tuple[tuple[str, str], ...] = ()


def read_backup_state(path: Path) -> BackupStateSnapshot:
    """Validate both copies and select the newest generation; never repair files here."""
    copies = (path, state_backup_path(path))
    valid: dict[Path, dict] = {}
    failures: dict[Path, str] = {}
    for candidate in copies:
        try:
            state = json.loads(candidate.read_text(encoding="utf-8"))
            validate_backup_state(state)
            if state["version"] == 2:
                if (not isinstance(state.get("sha256"), str)
                        or state["sha256"] != state_checksum(state)):
                    raise ValueError("State SHA-256 mismatch")
            valid[candidate] = state
        except FileNotFoundError:
            # A dangling link is a damaged marker, not a new backup destination.
            if backup_marker_exists(candidate):
                failures[candidate] = "State file is a broken link"
        except (OSError, ValueError, TypeError, KeyError) as error:
            failures[candidate] = str(error)
    if not valid:
        if failures:
            raise ValueError("No valid backup state copy: " + "; ".join(
                f'{candidate.name}: {error}' for candidate, error in failures.items()))
        return BackupStateSnapshot({"version": 1, "sources": {}}, False)
    selected = max(valid, key=lambda candidate: valid[candidate].get("generation", 0)
                   if valid[candidate]["version"] == 2 else 0)
    state = valid[selected]
    generation = state.get("generation", 0) if state["version"] == 2 else 0
    issues = []
    if state["version"] == 1:
        issues.append(("STATE_UNPROTECTED", "Legacy state has no SHA-256; the next incremental backup will upgrade it"))
    for candidate in copies:
        if candidate == selected:
            continue
        other = valid.get(candidate)
        if other is None:
            code = "STATE_COPY_INVALID" if candidate in failures else "STATE_COPY_MISSING"
            reason = failures.get(candidate, "File is missing")
        else:
            other_generation = other.get("generation", 0) if other["version"] == 2 else 0
            if generation == other_generation:
                if state != other:
                    raise ValueError("Conflicting backup state copies with the same generation")
                continue
            code, reason = "STATE_COPY_STALE", f"Older state generation {other_generation}"
        issues.append((code, f'{candidate.name}: {reason}; using "{selected.name}"'))
    if selected != path:
        issues.append(("STATE_RECOVERED", f'Using backup state "{selected.name}"; the next incremental backup will repair both copies'))
    return BackupStateSnapshot(state, True, tuple(issues))


def load_backup_state(path: Path) -> dict:
    """Return verified state, with legacy version 1 accepted for migration."""
    return read_backup_state(path).state


def save_backup_state(path: Path, state: dict) -> None:
    """Publish identical checksummed copies; a partial save remains identifiable by generation."""
    validate_backup_state(state)
    generation = state.get("generation", 0) if state["version"] == 2 else 0
    if state["version"] == 1:
        previous = read_backup_state(path).state
        generation = previous.get("generation", 0) if previous["version"] == 2 else 0
    snapshot = {"version": 2, "generation": generation + 1, "sources": state["sources"]}
    snapshot["sha256"] = state_checksum(snapshot)
    contents = json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # Publish the mirror first: a crash before the primary replacement must not
    # roll back a pending checkpoint and let an unfinished archive be skipped.
    write_state_copy(state_backup_path(path), contents)
    state.update(snapshot)
    write_state_copy(path, contents)


def promote_archive(staged: Path, target: Path, rollback: Path) -> None:
    """Replace all volumes, rolling back on an ordinary filesystem failure."""
    if os.name != "nt":
        existing_names = {path.name for path in target.parent.iterdir()}
        for artifact in find_archive_artifacts(staged):
            reject_name_alias(target.parent, artifact.name, existing_names)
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


def compatible_archive_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Ignore known per-entry compression policies; retain paths, selection and unknown options."""
    if settings.get("backend") == "tar.zst":
        settings = {key: value for key, value in settings.items() if key not in ("compression_level", "threads")}
    family = PureWindowsPath(settings["executable"]).stem.casefold()
    patterns = {
        "pkzipc": r"-(?:level=[0-9]|max|deflate(?:64)?|silent=.+)",
        "rar": (r"-(?:m[0-5]|md\d+[kmg]?|mt\d+|ma5|ht[bc]|os|ts[mcap]?[+\-1]?"
                r"|id[cdnpq]+|r-|scfl)"),
        "7z": (r"-(?:mx=?[0-9]|m0=(?:lzma2?|copy|ppmd|bzip2)|md=?\d+[bkmg]?"
               r"|mfb=?\d+|ms=(?:on|off|\d+[bkmg]?)|mqs=(?:on|off)|mmt=(?:on|off|\d+)"
               r"|mt[ca]=(?:on|off)|snl|sccutf-8|bb[0-3]|bs[oep][0-2]|r-|scsutf-8)"),
    }
    pattern = patterns.get(family)
    return {**settings, "settings_policy": "compression-independent-v1",
            "recursive": settings.get("recursive", False),
            "arguments": [argument for argument in settings["arguments"]
                          if pattern is None or re.fullmatch(pattern, argument, re.IGNORECASE) is None]}


def archive_settings_fingerprints(
    settings: Mapping[str, Any], archiver: ArchiverConfig, job: ArchiveJob,
) -> tuple[str, set[str]]:
    """Match old full-command hashes only when their known layout agrees with the current job."""
    effective = dict(settings)
    if uses_file_list(archiver, job):
        effective.update(arguments=archiver.recursive_arguments, recursive=job.recursive)
    elif archiver.backend == "tar.zst":
        effective["recursive"] = job.recursive
    compatible = compatible_archive_settings(effective)

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    fingerprint = digest(compatible)
    accepted = {fingerprint, digest(effective)}
    candidates = [dict(settings)]
    # Older states contain only a hash, so arbitrary previous commands cannot
    # be recovered. Recognize the shipped defaults without guessing user options.
    legacy_arguments = {
        "pkzipc": (["-add=update", "-span=4294963200", "-max", "-deflate64",
                    "-silent=progress,banner", "-UTF8", "-path=current"], []),
        "rar": (["u", "-m5", "-v4294963200b"], ["-r-", "-scfl"]),
        "7z": (["u", "-v4294963200b", "-t7z", "-r-", "-mx9", "-x!*\\", "-scsUTF-8"],
               ["u", "-v4294963200b", "-t7z", "-r-", "-mx9", "-scsUTF-8", "-spf"]),
    }
    family = PureWindowsPath(archiver.executable).stem.casefold()
    if family in legacy_arguments:
        ordinary, extra = legacy_arguments[family]
        listed = extra if family == "7z" else ordinary + extra
        if family == "rar" and archiver.store_only == "-ms":
            suffix = [argument for argument in effective["arguments"] if argument.startswith("-ms")]
            ordinary, listed = ordinary + suffix, listed + suffix
        candidates.extend(({**settings, "arguments": ordinary},
                           {**settings, "arguments": listed, "recursive": job.recursive}))
    for candidate in candidates:
        if compatible_archive_settings(candidate) == compatible:
            accepted.add(digest(candidate))
    return fingerprint, accepted


def run_incremental_backup(
    source: Path, destination: Path, archiver: ArchiverConfig, executable: Path, *,
    use_slash: bool, invocation: Sequence[str], ignore_rules: Sequence[IgnoreRule] = (),
    rebuild: bool = False, verify_content: bool = False, fft: bool = False,
    group_size: int | None = None, group_depth: int = 0,
    dry_run: bool = False,
) -> int:
    """Checkpoint verified archives, or preview the same decisions without writes or launches."""
    state_path = destination / STATE_FILENAME
    try:
        with backup_session(destination, incremental=True, dry_run=dry_run):
            snapshot = read_backup_state(state_path)
            state = snapshot.state
            for code, message in snapshot.issues:
                print(f"Warning [{code}]: {message}", file=sys.stderr)
            if snapshot.exists and snapshot.issues and not dry_run:
                save_backup_state(state_path, state)
            # Scopes keep different archivers and naming styles independent.
            key = json.dumps([os.path.normcase(str(source)), archiver.name, use_slash], ensure_ascii=False)
            entries = state["sources"].setdefault(key, {})
            settings = asdict(archiver)
            if archiver.backend == "command":
                # Preserve existing command fingerprints when adding internal-backend fields.
                for field in ("backend", "compression_level", "threads"):
                    settings.pop(field)
            # The capability itself does not affect archives; its use changes arguments.
            # Keep fingerprints compatible with states created before this field existed.
            settings.pop("store_only")
            settings.pop("recursive_arguments")
            settings["executable_path"] = str(executable)
            settings["executable_mtime_ns"] = executable.stat().st_mtime_ns
            settings["hashes"] = verify_content
            log_path = destination / f"{source.name or drive_sign(source)}_{timestamp(for_filename=True)}_IncrementalTree.Log"
            highest = 0
            counts = dict.fromkeys(("CREATE", "UPDATE", "REBUILD", "SKIP", "REMOVE"), 0)
            with (nullcontext() if dry_run else log_path.open("w", encoding="utf-8")) as handle:
                log = BackupLog(handle)
                if dry_run:
                    log.write(f'ArcTree backup dry run (incremental): "{source}" -> "{destination}"')
                    log.write("REMOVE actions depend on successful backup and a final source-tree check.")
                log.write(f"[:>>] {timestamp()} {subprocess.list2cmdline(list(invocation))}")
                if group_size is not None:
                    log.write(f"Grouping: subtree size < {group_size} bytes, depth > {group_depth} (root = 0)")
                # Exhaust the walk and inspect every selected file before permitting cleanup.
                scanned = list(iter_archive_jobs(source, destination, archiver,
                    use_slash=use_slash, ignore_rules=ignore_rules,
                    group_size=group_size, group_depth=group_depth))
                jobs = []
                for job, message in scanned:
                    if job is None:
                        log.write(message)
                    else:
                        files = file_snapshot(job, archiver, ignore_rules, source, hashes=verify_content)
                        if files:
                            if job.recursive:
                                job = replace(job, file_specs=tuple(
                                    relative_file_spec(source.parent, job.directory, name)
                                    for name in files
                                ))
                            jobs.append((job, files))
                owned_names = {file_name_key(name) for entry in entries.values()
                               for name in (entry["archive"], *(operation["archive"]
                                            for operation in entry.get("work_directories", {}).values()))}
                requested_names = owned_names | {file_name_key(job.archive_path.name) for job, _ in jobs}
                for other_key, other_entries in state["sources"].items():
                    if other_key != key and requested_names.intersection(
                        file_name_key(name) for entry in other_entries.values()
                        for name in (entry["archive"], *(operation["archive"]
                                     for operation in entry.get("work_directories", {}).values()))
                    ):
                        raise ValueError("Archive names collide with another incremental source or mode")
                active = {job.directory.relative_to(source).as_posix() for job, _ in jobs}
                for job, before in jobs:
                    relative = job.directory.relative_to(source).as_posix()
                    previous = entries.get(relative, {})
                    artifacts = artifact_snapshot(job.archive_path)
                    job_fingerprint, compatible_fingerprints = archive_settings_fingerprints(settings, archiver, job)
                    same_settings = previous.get("settings") in compatible_fingerprints
                    if (not rebuild and not previous.get("pending") and same_settings
                        and snapshots_match(previous.get("files"), before, fft=fft) and artifacts
                        and snapshots_match(previous.get("artifacts"), artifacts, fft=fft)):
                        if dry_run:
                            write_dry_run_action(log, counts, "SKIP", job.archive_path,
                                                 source=job.directory, detail="unchanged")
                        else:
                            if previous.get("settings") != job_fingerprint:
                                previous["settings"] = job_fingerprint
                                save_backup_state(state_path, state)
                            log.write(f'[:==] {timestamp()} Unchanged: "{job.directory}"')
                        continue
                    old_files = previous.get("files", {})
                    must_rebuild = (rebuild or archiver.backend == "tar.zst" or previous.get("pending") or not same_settings
                        or not artifacts or set(artifacts) != {job.archive_path.name}
                        or not snapshots_match(previous.get("artifacts"), artifacts, fft=fft)
                        or bool(set(old_files) - set(before))
                        or previous.get("archive") != job.archive_path.name
                        or any(name in old_files and not metadata_matches(old_files[name], value, fft=fft)
                               and (value["mtime_ns"] <= old_files[name]["mtime_ns"]
                                    or value["size"] == old_files[name]["size"])
                               for name, value in before.items()))
                    file_count = f"{len(before)} file" + ("" if len(before) == 1 else "s")
                    detail = f"whole subtree ({file_count})" if job.recursive else file_count
                    if dry_run:
                        command_info = preview_job_details(executable, archiver, job, staged=True, file_count=len(before))
                        action = ("REBUILD" if must_rebuild else "UPDATE") if artifacts else "CREATE"
                        added = len(before.keys() - old_files.keys())
                        removed = len(old_files.keys() - before.keys())
                        changed = sum(not metadata_matches(old_files[name], before[name], fft=fft)
                                      for name in before.keys() & old_files.keys())
                        reason = next((message for condition, message in (
                            (rebuild, "forced rebuild"),
                            (previous.get("pending"), "unfinished previous update"),
                            (not artifacts, "no archive files"),
                            (not previous, "no saved state"),
                            (not same_settings, "settings changed"),
                            (not snapshots_match(previous.get("artifacts"), artifacts, fft=fft), "archive metadata changed"),
                            (removed, "source files removed"),
                            (set(artifacts) != {job.archive_path.name}, "split archive must be rebuilt"),
                            (previous.get("archive") != job.archive_path.name, "archive name changed"),
                            (archiver.backend == "tar.zst", "tar.zst archives cannot be updated"),
                        ) if condition), "source files changed")
                        write_dry_run_action(log, counts, action, job.archive_path, source=job.directory,
                            detail=f"{detail}; {reason}; added={added}, changed={changed}, removed={removed}; "
                                   f"{command_info}")
                        if previous.get("archive") and previous["archive"] != job.archive_path.name:
                            old_path = destination / previous["archive"]
                            if find_archive_artifacts(old_path):
                                write_dry_run_action(log, counts, "REMOVE", old_path,
                                                     detail="after successful replacement")
                        continue
                    # Save the operation association before native tools can write files.
                    staging = create_work_directory(destination, prefix=WORK_PREFIX)
                    work_directories = {**previous.get("work_directories", {}),
                                        staging.name: {"archive": job.archive_path.name}}
                    entries[relative] = {**previous, "archive": previous.get("archive", job.archive_path.name),
                                         "pending": True, "work_directories": work_directories}
                    save_backup_state(state_path, state)
                    log.write(f'[:->] {timestamp()} {"Rebuild" if must_rebuild else "Update"}: "{job.directory}"'
                              + (f"; {detail}" if job.recursive else ""))
                    # Keep staging on failure, including rollback volumes, for recovery.
                    rollback = staging / "previous"
                    rollback.mkdir()
                    staged_path = staging / job.archive_path.name
                    operation = "preparing the working archive"
                    try:
                        if not must_rebuild:
                            for artifact in find_archive_artifacts(job.archive_path):
                                shutil.copy2(artifact, staging / artifact.name)
                        staged_job = replace(job, archive_path=staged_path)
                        operation = "running the archiver"
                        result = execute_archive_job(executable, archiver, staged_job,
                            source_parent=source.parent, log=log, file_count=len(before))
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
                            "settings": job_fingerprint, "artifacts": artifact_snapshot(job.archive_path),
                            "work_directories": work_directories}
                        operation = "saving state after archive replacement"
                        save_backup_state(state_path, state)
                        operation = "removing the working directory"
                        shutil.rmtree(staging)
                        # The saved association also covers a crash during directory removal.
                        # Missing associations can be pruned by cleanup without another checkpoint.
                        del work_directories[staging.name]
                        log.write(f'[:=0] {timestamp()} "{job.archive_path}"')
                    except (OSError, ArcTreeError) as error:
                        code = error.return_code if isinstance(error, ArcTreeError) else ExitCode.BACKUP_STATE_ERROR
                        log.write(f'[:!{code}] Failed while {operation}: {error}; recovery files: "{staging}"')
                        highest = max(highest, int(code))
                # Only a successful source run can remove archives for vanished/empty/excluded folders.
                if highest == 0:
                    # Recheck the entire tree before deleting: an empty folder may have
                    # received files, or an ignored directory may have become readable.
                    final_jobs = []
                    for final_job, _ in iter_archive_jobs(source, destination, archiver,
                            use_slash=use_slash, ignore_rules=ignore_rules,
                            group_size=group_size, group_depth=group_depth):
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
                            remaining_work = {name: operation for name, operation
                                              in entries[relative].get("work_directories", {}).items()
                                              if backup_marker_exists(destination / name)}
                            if dry_run:
                                detail = ("obsolete archive; after successful backup" if find_archive_artifacts(old_path)
                                          else "obsolete state record; no archive files")
                                if remaining_work:
                                    detail += "; retain PENDING state until associated working directories are cleaned"
                                write_dry_run_action(log, counts, "REMOVE", old_path, detail=detail)
                                continue
                            for artifact in find_archive_artifacts(old_path):
                                artifact.unlink()
                            if remaining_work:
                                entries[relative] = {**entries[relative], "pending": True,
                                                     "work_directories": remaining_work}
                            else:
                                del entries[relative]
                            save_backup_state(state_path, state)
                            log.write(f'[:--] {timestamp()} Removed obsolete archive: "{old_path}"')
                if dry_run:
                    validate_backup_destination(destination, incremental=True)
                    write_dry_run_summary(log, counts, highest)
                else:
                    log.write(f'{"[!<<]" if highest else "[:<<]"} {timestamp()} Finished [RC={highest}]')
            return highest
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ArcTreeError(f'Incremental backup failed: {error}', ExitCode.BACKUP_STATE_ERROR) from error


def archive_family_name(file_name: str, extensions: Iterable[str]) -> str | None:
    """Recognize archive filenames and map split volumes to their nominal archive."""
    extensions = {extension.casefold().removeprefix(".") for extension in extensions}
    numbered = re.fullmatch(r"(.+)\.\d+", file_name)
    if numbered and any(numbered[1].casefold().endswith(f".{extension}") for extension in extensions):
        return numbered[1]
    if "rar" in extensions:
        part = re.fullmatch(r"(.+)\.part\d+\.rar", file_name, re.IGNORECASE if os.name == "nt" else 0)
        if part:
            return f"{part[1]}.rar"
    if "zip" in extensions:
        part = re.fullmatch(r"(.+)\.z\d+", file_name, re.IGNORECASE if os.name == "nt" else 0)
        if part:
            return f"{part[1]}.zip"
    if any(file_name.casefold().endswith(f".{extension}") for extension in extensions):
        return file_name
    return None


def collect_archive_problems(
    destination: Path,
    archivers: Mapping[str, ArchiverConfig],
    *,
    fft: bool = False,
    state: dict | None = None,
) -> list[ArchiveProblem]:
    """Compare one directory inventory with all saved scopes; never inspect or change sources."""
    state_path = destination / STATE_FILENAME
    try:
        if state is None:
            state = load_backup_state(state_path)
        records: dict[str, list[dict]] = {}
        artifact_owners: dict[str, set[str]] = {}
        extensions = {value["extension"].casefold() for value in DEFAULT_CONFIG["archivers"].values()}
        extensions.update(archiver.extension.casefold() for archiver in archivers.values())
        for entries in state["sources"].values():
            for entry in entries.values():
                key = file_name_key(entry["archive"])
                records.setdefault(key, []).append(entry)
                extensions.add(Path(entry["archive"]).suffix.removeprefix(".").casefold())
                for name in entry.get("artifacts", {}):
                    artifact_owners.setdefault(file_name_key(name), set()).add(key)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ArcTreeError(f'Cannot inspect backup state "{state_path}": {error}', ExitCode.BACKUP_STATE_ERROR) from error

    groups: dict[str, dict[str, tuple[str, dict | None, str]]] = {}
    display_names = {key: entries[0]["archive"] for key, entries in records.items()}
    conflicts: set[str] = set()
    try:
        candidates = sorted(destination.iterdir(), key=lambda path: file_name_key(path.name))
    except OSError as error:
        raise ArcTreeError(f'Cannot inspect archive directory "{destination}": {error}', ExitCode.BACKUP_STATE_ERROR) from error
    for path in candidates:
        name = file_name_key(path.name)
        if name in {STATE_FILENAME, STATE_BACKUP_FILENAME, ".arctree-state.lock"}:
            continue
        owners = set(artifact_owners.get(name, ()))
        if name in records:
            owners.add(name)
        if not owners:
            family = archive_family_name(path.name, extensions)
            if family is None:
                continue
            owners.add(file_name_key(family))
            display_names.setdefault(file_name_key(family), family)
        if len(owners) > 1:
            conflicts.update(owners)
        try:
            stat = path.stat()
            if not stat_module.S_ISREG(stat.st_mode):
                continue
            metadata = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
            error_message = ""
        except OSError as error:
            metadata = None
            error_message = str(error)
        for owner in owners:
            groups.setdefault(owner, {})[name] = (path.name, metadata, error_message)

    problems = []
    for key in sorted(records.keys() | groups.keys()):
        files = groups.get(key, {})
        entries = records.get(key, [])
        issues = []
        if not entries:
            issues.append(("UNTRACKED", "No saved state record; ownership and contents are unverified"))
        if len(entries) > 1 or key in conflicts:
            issues.append(("CONFLICT", "Archive files are claimed by more than one saved record"))
        for name, _, error_message in files.values():
            if error_message:
                issues.append(("UNREADABLE", f"{name}: {error_message}"))
        if any(entry.get("pending") for entry in entries):
            issues.append(("PENDING", "The last update did not finish successfully"))
        if entries and not files:
            issues.append(("MISSING", "No archive files found"))
        elif len(entries) == 1:
            expected = {file_name_key(name): (name, metadata) for name, metadata in entries[0].get("artifacts", {}).items()}
            if not expected:
                issues.append(("UNVERIFIED", "No saved archive metadata to compare"))
            else:
                missing = [expected[name][0] for name in sorted(expected.keys() - files.keys())]
                if missing:
                    issues.append(("MISSING", "Missing recorded files: " + ", ".join(missing)))
                extra = [files[name][0] for name in sorted(files.keys() - expected.keys())]
                changed = [files[name][0] for name in sorted(files.keys() & expected.keys())
                           if files[name][1] is not None and not metadata_matches(expected[name][1], files[name][1], fft=fft)]
                if extra:
                    issues.append(("EXTRA", "Unrecorded archive files: " + ", ".join(extra)))
                if changed:
                    issues.append(("CHANGED", "Size or modification time differs: " + ", ".join(changed)))
        if issues:
            problems.append(ArchiveProblem(display_names[key], tuple(issues),
                tuple(value[0] for _, value in sorted(files.items()))))
    return problems


def run_status(
    destination: Path,
    archivers: Mapping[str, ArchiverConfig],
    *,
    report_path: Path | None = None,
    fft: bool = False,
) -> int:
    """Print only problems and optionally save a UTF-8 report, leaving backup data unchanged."""
    if report_path is not None:
        report_path = report_path.expanduser().resolve()
        protected = {(destination / name).resolve()
                     for name in (STATE_FILENAME, STATE_BACKUP_FILENAME, ".arctree-state.lock")}
        extensions = {archiver.extension for archiver in archivers.values()}
        extensions.update(value["extension"] for value in DEFAULT_CONFIG["archivers"].values())
        if report_path in protected or archive_family_name(report_path.name, extensions) is not None:
            raise ArcTreeError("Report must not overwrite an archive or backup state", ExitCode.INVALID_ARGUMENTS)
    lock_path = destination / ".arctree-state.lock"
    lock_present = lock_path.exists()
    state_path = destination / STATE_FILENAME
    try:
        snapshot = read_backup_state(state_path)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ArcTreeError(f'Cannot inspect backup state "{state_path}": {error}', ExitCode.BACKUP_STATE_ERROR) from error
    problems = collect_archive_problems(destination, archivers, fft=fft, state=snapshot.state)
    lock_present = lock_present or lock_path.exists()
    lines = [f'ArcTree status: "{destination}"']
    if lock_present:
        lines.append("[LOCK_PRESENT] Backup may be running or interrupted; report can change")
    lines.extend(f"[{code}] {message}" for code, message in snapshot.issues)
    for problem in problems:
        codes = ", ".join(dict.fromkeys(code for code, _ in problem.issues))
        lines.append(f'[{codes}] "{destination / problem.name}"')
        lines.extend(f"  {message}" for _, message in problem.issues)
        if problem.artifacts:
            lines.append("  Files: " + ", ".join(problem.artifacts))
    lines.append(f"Problem archives: {len(problems)}")
    report = "\n".join(lines) + "\n"
    if report_path is not None:
        try:
            # A tracked custom extension may no longer be present in the current config.
            state = snapshot.state
            tracked_names = {file_name_key(name) for entries in state["sources"].values()
                             for entry in entries.values()
                             for name in (entry["archive"], *entry.get("artifacts", {}))}
            tracked_extensions = {Path(entry["archive"]).suffix for entries in state["sources"].values()
                                  for entry in entries.values()}
            if (file_name_key(report_path.name) in tracked_names
                    or archive_family_name(report_path.name, tracked_extensions) is not None):
                raise ArcTreeError("Report must not overwrite an archive", ExitCode.INVALID_ARGUMENTS)
            report_path.write_text(report, encoding="utf-8")
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise ArcTreeError(f'Cannot write status report "{report_path}": {error}', ExitCode.BACKUP_STATE_ERROR) from error
    print(report, end="")
    return int(ExitCode.STATUS_PROBLEMS) if problems or lock_present or snapshot.issues else 0


@dataclass(frozen=True)
class CleanupAction:
    scope: str
    relative: str
    archive: str
    kind: str
    archive_names: tuple[str, ...]
    observed: dict
    keep_files: tuple[Path, ...]
    move_files: tuple[Path, ...]
    work_paths: tuple[Path, ...]
    work_files: tuple[Path, ...]


def cleanup_path_stat(path: Path):
    """Inspect owned paths without following symlinks or Windows junctions."""
    value = path.lstat()
    if (stat_module.S_ISLNK(value.st_mode)
            or getattr(value, "st_file_attributes", 0) & getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ValueError(f'Cleanup refuses a linked path: "{path}"')
    return value


def cleanup_artifacts(destination: Path, names: Sequence[str]) -> dict:
    artifacts = {}
    for path in sorted(destination.iterdir(), key=lambda item: file_name_key(item.name)):
        if any(is_archive_artifact(name, path.name) for name in names):
            value = cleanup_path_stat(path)
            if not stat_module.S_ISREG(value.st_mode):
                raise ValueError(f'Cleanup refuses a non-file archive: "{path}"')
            artifacts[path.name] = {"size": value.st_size, "mtime_ns": value.st_mtime_ns}
    return artifacts


def cleanup_work_files(directory: Path) -> list[Path]:
    """List a moved directory for review, never traversing links inside it."""
    files = []
    pending = [directory]
    while pending:
        for path in sorted(pending.pop().iterdir(), key=lambda item: file_name_key(item.name)):
            value = path.lstat()
            linked = (stat_module.S_ISLNK(value.st_mode)
                      or getattr(value, "st_file_attributes", 0) & getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
            if stat_module.S_ISDIR(value.st_mode) and not linked:
                pending.append(path)
            else:
                files.append(path)
    return files


def plan_archive_cleanup(destination: Path, state: dict) -> tuple[list[CleanupAction], list[str]]:
    """Select unfinished owned records; ambiguous ownership leaves the affected records untouched."""
    records = [(scope, relative, entry) for scope, entries in state["sources"].items()
               for relative, entry in entries.items()]
    archive_owners: dict[str, set[tuple[str, str]]] = {}
    work_owners: dict[str, set[tuple[str, str]]] = {}
    for scope, relative, entry in records:
        owner = (scope, relative)
        for name in (entry["archive"], *(operation["archive"]
                     for operation in entry.get("work_directories", {}).values())):
            archive_owners.setdefault(file_name_key(name), set()).add(owner)
        for name in entry.get("work_directories", {}):
            work_owners.setdefault(file_name_key(name), set()).add(owner)
    actions, warnings = [], []
    for scope, relative, entry in records:
        work = entry.get("work_directories", {})
        if not entry.get("pending") and not work:
            continue
        owner = (scope, relative)
        names = tuple(dict.fromkeys((entry["archive"], *(operation["archive"] for operation in work.values()))))
        conflict = any(owners != {owner} and any(
            is_archive_artifact(name, other) or is_archive_artifact(other, name) for name in names)
            for other, owners in archive_owners.items())
        conflict = conflict or any(work_owners[file_name_key(name)] != {owner} for name in work)
        if conflict:
            warnings.append(f'Conflicting ownership; archive and state left unchanged: "{destination / entry["archive"]}"')
            continue
        observed = cleanup_artifacts(destination, names)
        primary = {name: value for name, value in observed.items() if is_archive_artifact(entry["archive"], name)}
        expected = entry.get("artifacts", {})
        primary_metadata = {file_name_key(name): value for name, value in primary.items()}
        expected_metadata = {file_name_key(name): value for name, value in expected.items()}
        verified = bool(expected) and all(primary_metadata.get(name) == value for name, value in expected_metadata.items())
        keep_files = tuple(destination / name for name in observed
                           if not entry.get("pending") or verified and file_name_key(name) in expected_metadata)
        move_files = tuple(destination / name for name in observed if destination / name not in keep_files)
        work_paths, work_files = [], []
        for name in work:
            path = destination / name
            try:
                value = cleanup_path_stat(path)
            except FileNotFoundError:
                continue
            if not stat_module.S_ISDIR(value.st_mode) or path.resolve().parent != destination.resolve():
                raise ValueError(f'Invalid owned working directory: "{path}"')
            work_paths.append(path)
            work_files.extend(cleanup_work_files(path))
        kind = ("KEEP" if verified else "QUARANTINE" if observed else "FORGET") if entry.get("pending") else "WORK"
        actions.append(CleanupAction(scope, relative, entry["archive"], kind, names, observed,
                                     keep_files, move_files, tuple(work_paths), tuple(work_files)))
    for path in sorted(destination.iterdir(), key=lambda item: file_name_key(item.name)):
        if (file_name_key(path.name).startswith(WORK_PREFIX) and file_name_key(path.name) not in work_owners
                and not path.is_file()):
            warnings.append(f'Working path has no saved operation association; left unchanged: "{path}"')
    return actions, warnings


def cleanup_quarantine_target(root: Path, destination: Path, path: Path, *, work: bool = False) -> Path:
    relative = path.relative_to(destination)
    return root / ("work" if work else "archives") / relative


def run_archive_cleanup(destination: Path, *, dry_run: bool = False, force: bool = False) -> int:
    """Quarantine uncertain files and clear unfinished records under the backup lock; never delete archives."""
    state_path = destination / STATE_FILENAME
    quarantine = destination / f"{QUARANTINE_PREFIX}{uuid.uuid4().hex}"
    try:
        with backup_session(destination, incremental=True, dry_run=dry_run, force=force):
            snapshot = read_backup_state(state_path)
            state = snapshot.state
            actions, warnings = plan_archive_cleanup(destination, state)
            print(f'ArcTree archive cleanup{" dry run" if dry_run else ""}: "{destination}"')
            for code, message in snapshot.issues:
                print(f"[{code}] {message}")
            if snapshot.issues:
                print(f'[REPAIR_STATE] "{state_path}" and "{state_backup_path(state_path)}"')
            for action in actions:
                print(f'[{action.kind}] "{destination / action.archive}"')
                reason = {"FORGET": "No archive files found", "KEEP": "Keep the last successful files matching saved metadata",
                          "QUARANTINE": "No complete previous archive matches saved metadata; preserve found files in quarantine",
                          "WORK": "Clean working-directory associations; published archive is retained"}[action.kind]
                print(f"  {reason}")
                change = ("remove record" if action.kind in {"FORGET", "QUARANTINE"}
                          else "remove working-directory associations" if action.kind == "WORK"
                          else "clear PENDING and working-directory associations")
                print(f"  State: sources[{action.scope!r}][{action.relative!r}]: {change}")
                for path in action.keep_files:
                    print(f'  KEEP_FILE "{path}"')
                for path in (*action.move_files, *action.work_paths):
                    print(f'  MOVE "{path}" -> "{cleanup_quarantine_target(quarantine, destination, path, work=path in action.work_paths)}"')
                for path in action.work_files:
                    print(f'    FILE "{path}" -> "{cleanup_quarantine_target(quarantine, destination, path, work=True)}"')
            for warning in warnings:
                print(f"[LEAVE] {warning}")
            moving = any(action.move_files or action.work_paths for action in actions)
            if moving:
                print(f'[MANIFEST] "{quarantine / "manifest.json"}"; includes original state and planned moves')
            if not dry_run:
                if snapshot.issues:
                    save_backup_state(state_path, state)
                if moving:
                    quarantine.mkdir(mode=0o777 if os.name == "nt" else 0o700)
                    (quarantine / "archives").mkdir()
                    (quarantine / "work").mkdir()
                    manifest = {"version": 1, "destination": str(destination), "state": state,
                                "actions": [{"scope": action.scope, "relative": action.relative,
                                             "archive": action.archive, "kind": action.kind,
                                             "observed": action.observed,
                                             "moves": [{"from": str(path), "to": str(cleanup_quarantine_target(quarantine, destination, path, work=path in action.work_paths))}
                                                       for path in (*action.move_files, *action.work_paths)]}
                                            for action in actions]}
                    manifest["sha256"] = state_checksum(manifest)
                    write_state_copy(quarantine / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
                for action in actions:
                    if cleanup_artifacts(destination, action.archive_names) != action.observed:
                        raise ValueError(f'Archive files changed after cleanup planning: "{action.archive}"')
                    for path in (*action.move_files, *action.work_paths):
                        cleanup_path_stat(path)
                        target = cleanup_quarantine_target(quarantine, destination, path, work=path in action.work_paths)
                        if backup_marker_exists(target):
                            raise ValueError(f'Quarantine target already exists: "{target}"')
                        path.rename(target)
                    entries = state["sources"][action.scope]
                    if action.kind in {"FORGET", "QUARANTINE"}:
                        del entries[action.relative]
                    else:
                        entries[action.relative] = {key: value for key, value in entries[action.relative].items()
                                                    if key not in {"pending", "work_directories"}}
                    save_backup_state(state_path, state)
            else:
                validate_backup_destination(destination, incremental=True, force=force)
            print(f'Cleanup {"planned" if dry_run else "finished"}: records={len(actions)}, left={len(warnings)}')
            return int(ExitCode.STATUS_PROBLEMS) if warnings else 0
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ArcTreeError(f'Archive cleanup failed: {error}; quarantine: "{quarantine}"', ExitCode.BACKUP_STATE_ERROR) from error


def archive_size(value: str) -> int:
    """Parse positive byte counts, with decimal or binary size suffixes."""
    match = re.fullmatch(r"(\d+)\s*(B|KB|MB|GB|KIB|MIB|GIB)?", value.strip(), re.IGNORECASE)
    if match is None or int(match[1]) == 0:
        raise argparse.ArgumentTypeError("size must be positive, e.g. 100MB, 100MiB or 104857600")
    factors = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3,
               "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3}
    return int(match[1]) * factors[(match[2] or "B").upper()]


def create_argument_parser() -> argparse.ArgumentParser:
    root_parser = argparse.ArgumentParser(
        description="Back up directory trees, report problems, and clean unfinished archives",
    )
    commands = root_parser.add_subparsers(dest="command", required=True)
    parser = commands.add_parser(
        "backup",
        help="create or update archives",
        description="Compress every folder in a tree into a separate archive",
        epilog='Sources: use sourcePath or @listfile (UTF-8, one folder per line). '
               'Example: python ArcTree.py backup @backup.lst D:\\Backup',
    )
    parser.set_defaults(command_parser=parser)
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
    parser.add_argument(
        "--store-only",
        "-store-only",
        metavar="LIST",
        help='file types to store without compression, in the archiver\'s format '
             '(RAR: "jpg;mov;mp3;mp4;rar;zip;7z"); warn and ignore if unsupported',
    )
    name_style = parser.add_mutually_exclusive_group()
    name_style.add_argument(
        "-s",
        "--slash",
        dest="use_slash",
        action="store_true",
        help=f'use "{FULLWIDTH_SOLIDUS}" as the path delimiter (default)',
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
                        help="skip unchanged folders using .arctree-state.json; required when destination already has state")
    parser.add_argument("--dry-run", action="store_true",
                        help="preview backup actions without running archivers or writing archives, state, locks, or logs")
    parser.add_argument("--rebuild", action="store_true",
                        help="rebuild every archive safely; implies --incremental")
    parser.add_argument("--verify-content", action="store_true",
                        help="compare SHA-256 file hashes; implies --incremental and reads all files")
    parser.add_argument("--fft", action="store_true",
                        help="allow timestamp differences below 2 seconds between runs (FAT precision); implies --incremental")
    parser.add_argument("--group-size", type=archive_size, metavar="SIZE",
                        help="archive whole subtrees smaller than SIZE (e.g. 100MB); implies --incremental")
    parser.add_argument("--group-depth", type=int, metavar="N",
                        help="protect levels 0 through N from grouping; root is 0, default: 0; requires --group-size")
    status_parser = commands.add_parser(
        "status",
        help="report only archives with problems; leave archives and state unchanged",
        description="Inspect saved archive metadata and report only problems, without running archivers",
    )
    status_parser.set_defaults(command_parser=status_parser)
    status_parser.add_argument("destination_path", type=Path, metavar="destPath",
                               help="existing folder containing archives and optional .arctree-state.json")
    status_parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH,
                               help="configuration defining additional archive extensions")
    status_parser.add_argument("--report", type=Path, metavar="FILE",
                               help="also save the report to a UTF-8 text file")
    status_parser.add_argument("--fft", action="store_true",
                               help="allow archive timestamp differences below 2 seconds")
    archive_parser = commands.add_parser("archive", help="manage existing archives without source folders or archivers")
    archive_commands = archive_parser.add_subparsers(dest="archive_command", required=True)
    cleanup_parser = archive_commands.add_parser("cleanup", help="clear unfinished records and quarantine uncertain files")
    cleanup_parser.set_defaults(command_parser=cleanup_parser)
    cleanup_parser.add_argument("destination_path", type=Path, metavar="DESTINATION",
                                help="existing archive destination")
    cleanup_parser.add_argument("--unfinished", action="store_true", required=True,
                                help="clean only unfinished state records and associated working directories")
    cleanup_parser.add_argument("--dry-run", action="store_true",
                                help="show files and state changes without writes, moves, or a lock")
    cleanup_parser.add_argument("--force", action="store_true",
                                help="reclaim a stale lock only when its owner PID is no longer running; dry run leaves it unchanged")
    return root_parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = create_argument_parser()
    arguments = parser.parse_args(argv)
    parser = arguments.command_parser

    try:
        if arguments.command == "archive":
            return run_archive_cleanup(existing_directory(arguments.destination_path), dry_run=arguments.dry_run,
                                       force=arguments.force)
        if arguments.command == "status":
            return run_status(
                existing_directory(arguments.destination_path),
                load_archiver_configs(arguments.config),
                report_path=arguments.report,
                fft=arguments.fft,
            )
        if arguments.export_config is not None:
            if arguments.dry_run:
                raise ArcTreeError("--dry-run cannot be combined with --export-config", ExitCode.INVALID_ARGUMENTS)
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

        archiver = archivers[arguments.archiver]

        if arguments.store_only is not None and not arguments.store_only.strip():
            raise ArcTreeError(
                "--store-only requires a non-empty list of file types",
                ExitCode.INVALID_ARGUMENTS,
            )

        if arguments.group_depth is not None:
            if arguments.group_depth < 0 or arguments.group_size is None:
                raise ArcTreeError(
                    "--group-depth must be non-negative and requires --group-size",
                    ExitCode.INVALID_ARGUMENTS,
                )
        group_depth = arguments.group_depth or 0

        destination = existing_directory(arguments.destination_path)
        sources = load_source_paths(arguments.source_path)
        for source in sources:
            validate_source_and_destination(source, destination)
        validate_unique_source_namespaces(sources)
        incremental = bool(arguments.incremental or arguments.rebuild or arguments.verify_content
                           or arguments.fft or arguments.group_size is not None or archiver.backend == "tar.zst")
        validate_backup_destination(destination, incremental=incremental)

        common_rules = load_ignore_rules(arguments.exclude_from) if arguments.exclude_from else ()
        source_rules = {
            source: (*load_ignore_rules(source / ".arctreeignore", optional=True), *common_rules)
            for source in sources
        }
        if arguments.group_size is not None and archiver.recursive_arguments is None:
            raise ArcTreeError(
                f'Archiver "{archiver.name}" needs recursive_arguments in the configuration for --group-size',
                ExitCode.INVALID_ARGUMENTS,
            )
        if arguments.store_only is not None:
            if archiver.store_only is None:
                print(
                    f'{parser.prog}: Warning: archiver "{archiver.name}" does not '
                    "support --store-only; option ignored.",
                    file=sys.stderr,
                )
            else:
                archiver = replace(
                    archiver,
                    arguments=(*archiver.arguments, archiver.store_only + arguments.store_only),
                    recursive_arguments=(
                        *archiver.recursive_arguments, archiver.store_only + arguments.store_only,
                    ) if archiver.recursive_arguments is not None else None,
                )
        executable = resolve_archiver(archiver)
        invocation = [sys.argv[0], *(argv if argv is not None else sys.argv[1:])]
        highest_return_code = 0
        for source_number, source in enumerate(sources, start=1):
            if len(sources) > 1:
                print(
                    f"\n=== Source {source_number}/{len(sources)}: {source} ===\n",
                    flush=True,
                )
            backup_runner = run_incremental_backup if incremental else run_backup
            extra_options = {"rebuild": arguments.rebuild, "verify_content": arguments.verify_content, "fft": arguments.fft} if backup_runner is run_incremental_backup else {}
            if arguments.group_size is not None:
                extra_options.update(group_size=arguments.group_size, group_depth=group_depth)
            if arguments.dry_run:
                extra_options["dry_run"] = True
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
    except OSError as error:
        if arguments.command == "backup" and arguments.dry_run:
            parser.exit(int(ExitCode.BACKUP_STATE_ERROR), f"{parser.prog}: Error: Dry run failed: {error}\n")
        raise


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Handle console interrupts once, allowing existing context managers to finish cleanup."""
    previous = {}
    stopping = False

    def interrupted(signum, frame):
        nonlocal stopping
        # A second keypress must not interrupt child termination or lock removal.
        if stopping:
            return
        stopping = True
        raise KeyboardInterrupt

    try:
        for name in ("SIGINT", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                previous[signum] = signal.getsignal(signum)
                signal.signal(signum, interrupted)
        return main(argv)
    except KeyboardInterrupt:
        print("\nArcTree: Interrupted by user. [RC=130]", file=sys.stderr)
        return int(ExitCode.INTERRUPTED)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(run_cli())
