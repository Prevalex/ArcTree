"""Shared archive profiles and secret-safe native archiver operations.

This module owns no backup workflow or incremental state.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path, PureWindowsPath
from typing import Any, Literal

def default_config_path() -> Path:
    """Use the checkout JSON for source/editable runs; wheels fall back to the built-in profiles."""
    package = Path(__file__).resolve().parent
    source = package.parent
    if source.name == "src" and (source.parent / "pyproject.toml").is_file():
        return source.parent / "ArcTree.json"
    return package / "ArcTree.json"


DEFAULT_CONFIG_PATH = default_config_path()
WINDOWS_COMMAND_LINE_LIMIT = 32767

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
                                     '-ts', '-idq', '-v{volume_size_bytes}b'],
                       'file_mask': '*.*',
                       'nothing_to_do_code': 10,
                       'store_only': '-ms',
                       'recursive_arguments': ['u', '-m3', '-ma5', '-md32m', '-htc',
                                               '-ts', '-idq', '-v{volume_size_bytes}b',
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
class ArchiveEncryption:
    """Keep the resolved secret outside configuration, command arguments and state."""

    family: str
    password_input: bytes = field(repr=False)



def encryption_family(archiver: ArchiverConfig) -> str | None:
    family = PureWindowsPath(archiver.executable).stem.casefold()
    return {"rar": "rar", "7z": "7z", "7zz": "7z", "pkzipc": "zip"}.get(family)



def configure_encryption(
    archiver: ArchiverConfig, password_file: Path | None, *, fips: bool = False,
    password: str | Literal[True] | None = None,
    sources: Sequence[Path] = (), destination: Path | None = None,
) -> tuple[ArchiverConfig, ArchiveEncryption | None]:
    """Resolve one UTF-8 secret before writes; reject conflicting raw encryption options."""
    family = encryption_family(archiver) if archiver.backend == "command" else None
    patterns = {"rar": r"-(?:hp|p).*", "7z": r"-(?:p.*|mhe.*)",
                "zip": r"-(?:pass.*|crypt.*|cd(?:=.*)?|fips.*|recipient.*|sfx.*)"}
    if family and any(re.fullmatch(patterns[family], argument, re.IGNORECASE)
                      for argument in (*archiver.arguments, *(archiver.recursive_arguments or ()))):
        raise ArcTreeError("Use --password or --password-file and optional --fips for encryption",
                           ExitCode.INVALID_ARGUMENTS)
    requested = password_file is not None or password is not None
    if fips and (not requested or family != "zip"):
        raise ArcTreeError("--fips requires a password and SecureZIP (PkZipC)", ExitCode.INVALID_ARGUMENTS)
    if not requested:
        return archiver, None
    if family is None:
        raise ArcTreeError("Password encryption supports only RAR, 7z and SecureZIP (PkZipC)",
                           ExitCode.INVALID_ARGUMENTS)
    if archiver.extension.casefold() != {"rar": "rar", "7z": "7z", "zip": "zip"}[family]:
        raise ArcTreeError("Encrypted profiles must use the native .rar, .7z or .zip extension",
                           ExitCode.INVALID_ARGUMENTS)
    password_input = resolve_password(password_file, password, "Backup",
                                      excluded=(*sources, *((destination,) if destination else ())))
    return encrypt_profile(archiver, password_input, fips=fips)


def _interactive_stdin() -> bool:
    if not sys.stdin or sys.stdin.closed or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    # Windows reports isatty() for NUL too. getpass would wait on the console anyway.
    import ctypes
    import msvcrt

    try:
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_uint())))
    except (OSError, ValueError):
        return False


def resolve_password(path: Path | None, value: str | Literal[True] | None, label: str,
                     *, excluded: Sequence[Path] = ()) -> bytes | None:
    """True requests a hidden prompt. Never fall back to echoed or piped input."""
    if path is not None:
        if value is not None:
            raise ArcTreeError("Choose only one password source for each archive", ExitCode.INVALID_ARGUMENTS)
        return read_password_file(path, excluded=excluded)
    if value is None:
        return None
    if value is True:
        import getpass
        import warnings

        if not _interactive_stdin():
            raise ArcTreeError("Hidden password input requires an interactive terminal. Use a password file instead",
                               ExitCode.INVALID_ARGUMENTS)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                value = getpass.getpass(f"{label} password: ")
        except (EOFError, OSError, getpass.GetPassWarning):
            raise ArcTreeError("Cannot read a hidden password. Use a password file instead",
                               ExitCode.INVALID_ARGUMENTS) from None
    return encode_password(value)


def read_password_file(password_file: Path, *, excluded: Sequence[Path] = ()) -> bytes:
    """Read the same single UTF-8 passphrase for both CLIs; never include its value in errors."""
    try:
        path = password_file.resolve(strict=True)
        if any(candidate.is_relative_to(root) for candidate in (path, password_file.absolute()) for root in excluded):
            raise ArcTreeError("The password file must be outside every source and the archive destination",
                               ExitCode.INVALID_ARGUMENTS)
        with path.open("rb") as handle:
            data = handle.read(4097)
        if len(data) > 4096:
            raise ValueError
        password = data.decode("utf-8-sig")
        password = password[:-2] if password.endswith("\r\n") else password.removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeError, ValueError):
        raise ArcTreeError("Cannot read password file: use UTF-8 with one passphrase of 8 to 127 characters, "
                           "without control characters", ExitCode.INVALID_ARGUMENTS) from None
    return encode_password(password)


def encode_password(password: str) -> bytes:
    """Validate the exact passphrase and encode one line for the archiver's stdin."""
    if (not 8 <= len(password) <= 127
            or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in password)
            or len(password.encode("utf-16-le")) // 2 > 127):
        raise ArcTreeError("Use a passphrase of 8 to 127 characters without control characters",
                           ExitCode.INVALID_ARGUMENTS)
    if os.name == "nt" and not password.isascii():
        import ctypes

        # Redirected Unicode input differs between Windows archivers outside UTF-8 systems.
        if ctypes.windll.kernel32.GetACP() != 65001 or ctypes.windll.kernel32.GetOEMCP() != 65001:
            raise ArcTreeError("Non-ASCII passwords require UTF-8 Windows system code pages; use an ASCII passphrase",
                               ExitCode.INVALID_ARGUMENTS)
    return (password + "\n").encode("utf-8")


def encrypt_profile(archiver: ArchiverConfig, password_input: bytes, *, fips: bool = False
                    ) -> tuple[ArchiverConfig, ArchiveEncryption]:
    """Apply managed encryption to an already validated profile and resolved secret."""
    archiver, _ = configure_encryption(archiver, None)
    family = encryption_family(archiver)
    if family is None or archiver.backend != "command" or archiver.extension.casefold() != family:
        raise ArcTreeError("Encryption requires a native RAR, 7z or SecureZIP profile", ExitCode.INVALID_ARGUMENTS)
    if fips and family != "zip":
        raise ArcTreeError("--fips requires SecureZIP", ExitCode.INVALID_ARGUMENTS)
    options = {"rar": ("-ma5", "-hp"), "7z": ("-t7z", "-p", "-mhe=on", "-sccUTF-8"),
               "zip": ("-passphrase", "-cryptalgorithm=AES,256", "-cd=encrypt")}[family]
    if fips:
        options += ("-FIPSMode=enabled",)

    def with_options(arguments):
        # Fix the encrypted format; 7-Zip also rejects duplicate type/charset switches.
        pattern = r"-(?:t.*|scc.*)" if family == "7z" else r"-ma\d+" if family == "rar" else r"(?!)"
        return (*(argument for argument in arguments if re.fullmatch(pattern, argument, re.IGNORECASE) is None), *options)

    return replace(archiver, arguments=with_options(archiver.arguments),
                   recursive_arguments=with_options(archiver.recursive_arguments)
                   if archiver.recursive_arguments is not None else None), ArchiveEncryption(
                       family, password_input)



def check_encrypted_archive(executable: Path, encryption: ArchiveEncryption, archive: Path, *,
                            headers_only: bool = False, runner=None) -> None:
    """Check access to headers or test the full result without exposing the password or file listing."""
    # Split ZIP is opened by its .zip directory, whereas split 7z/RAR starts at the first volume.
    if not archive.is_file():
        artifacts = find_archive_artifacts(archive)
        if not artifacts:
            raise ArcTreeError("No encrypted archive to check", ExitCode.ARCHIVE_NOT_CREATED)
        archive = artifacts[0]
    command = archive_check_command(executable, encryption.family, archive, headers_only=headers_only)
    result = (runner or run_archiver)(command, cwd=archive.parent, password_input=encryption.password_input, quiet=True)
    if result.returncode != 0:
        raise ArcTreeError("Encrypted archive check failed; verify the password and archive. "
                           "To change the password, repeat backup with the new password and --rebuild",
                           ExitCode.BACKUP_STATE_ERROR)


def archive_check_command(executable: Path, family: str, archive: Path, *, headers_only: bool = False) -> list[str]:
    return {
        "rar": [str(executable), "lb" if headers_only else "t", "-p", str(archive)],
        # For reading, 7-Zip treats bare -p as an empty password; omit it to read the prompt from stdin.
        "7z": [str(executable), "l" if headers_only else "t", "-sccUTF-8", str(archive)],
        "zip": [str(executable), "-view" if headers_only else "-test", "-passphrase", str(archive)],
    }[family]


def test_archive(executable: Path, family: str, archive: Path, *, password_input: bytes | None = None) -> None:
    """Require a complete native integrity test, including unencrypted archives; warnings fail closed."""
    command = archive_check_command(executable, family, archive)
    if family == "rar" and password_input is None:
        command[2] = "-p-"
    result = run_archiver(command, cwd=archive.parent, password_input=password_input or b"", quiet=True)
    if result.returncode != 0:
        raise ArcTreeError("Archive integrity check failed; verify the password, format and all volumes",
                           ExitCode.ARCHIVE_NOT_CREATED)


def is_archive_artifact(archive_name: str, file_name: str, *, platform: str | None = None) -> bool:
    if (platform or os.name) == "nt":
        archive_name, file_name = archive_name.casefold(), file_name.casefold()
    archive = Path(archive_name)
    if file_name == archive_name:
        return True
    if file_name.startswith(archive_name + ".") and file_name[len(archive_name) + 1:].isdigit():
        return True
    if archive.suffix.lower() == ".rar":
        return bool(re.fullmatch(re.escape(archive.stem) + r"\.part\d+" + re.escape(archive.suffix), file_name))
    if archive.suffix.lower() == ".zip":
        return bool(re.fullmatch(re.escape(archive.stem) + r"\.z\d+", file_name))
    return False


def find_archive_artifacts(archive: Path) -> list[Path]:
    return sorted((path for path in archive.parent.iterdir()
                   if path.is_file() and is_archive_artifact(archive.name, path.name)), key=lambda path: path.name)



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



def resolve_executable(executable: str, *, platform: str | None = None) -> Path:
    """Find an archiver beside the working directory or on PATH."""

    platform = platform or os.name
    configured_path = Path(executable).expanduser()
    explicit_path = configured_path.is_absolute() or configured_path.parent != Path(".")

    names = [executable]
    if platform != "nt" and not explicit_path:
        names.extend({"Rar": ("rar",), "PkZipC": ("pkzipc",), "7z": ("7zz",)}.get(executable, ()))
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(configured_path)
    else:
        candidates.extend(Path.cwd() / name for name in names)
        if platform == "nt" and configured_path.suffix.lower() != ".exe":
            candidates.append(Path.cwd() / f"{configured_path}.exe")

    for candidate in candidates:
        if candidate.is_file() and (platform == "nt" or os.access(candidate, os.X_OK)):
            return candidate.resolve()

    located = next((path for name in names if (path := shutil.which(name)) is not None), None)
    if located is None and platform == "nt" and not configured_path.suffix:
        located = shutil.which(f"{executable}.exe")
    if located is None:
        raise ArcTreeError(
            f'Archiver executable "{executable}" not found in the working directory or PATH',
            ExitCode.ARCHIVER_NOT_FOUND,
        )
    return Path(located).resolve()



def windows_command_length(command: Sequence[str]) -> int:
    """Count the serialized Windows command in UTF-16 units, including its final NUL."""
    # Quoting adds characters; non-BMP characters occupy two Windows WCHARs.
    return len(subprocess.list2cmdline(command).encode("utf-16-le", errors="surrogatepass")) // 2 + 1



def validate_command_length(command: Sequence[str], *, platform: str | None = None) -> None:
    length = windows_command_length(command)
    if (platform or os.name) == "nt" and length > WINDOWS_COMMAND_LINE_LIMIT:
        raise ArcTreeError(
            f"Windows command line is too long: {length} UTF-16 units including NUL; "
            f"limit is {WINDOWS_COMMAND_LINE_LIMIT}. "
            "Configure recursive_arguments for UTF-8 @file lists, or shorten paths and archiver arguments.",
            ExitCode.ARCHIVER_LAUNCH_FAILED,
        )



def run_archiver(command: Sequence[str], *, cwd: Path, password_input: bytes | None = None,
                 quiet: bool = False, stdout=None,
                 validator: Callable = validate_command_length) -> subprocess.CompletedProcess:
    """Wait for the direct child to stop before unwinding the destination lock."""
    validator(command)
    options = {"stdin": subprocess.PIPE} if password_input is not None else {}
    if quiet:
        options.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if stdout is not None:
        options["stdout"] = stdout
    with subprocess.Popen(command, cwd=cwd, **options) as process:
        try:
            if password_input is not None:
                try:
                    process.stdin.write(password_input)
                    process.stdin.close()
                except BrokenPipeError:
                    pass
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
