"""Repack ZIP/RAR/7z without importing ArcTree or reading its backup state."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import re
import shutil
import signal
import stat
import tempfile
import warnings
import zipfile
import zlib
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
import sys

from . import archive_common as archives
from . import updates, version


def fail(message: str) -> None:
    raise archives.ArcTreeError(message, archives.ExitCode.INVALID_ARGUMENTS)


class RecoveryRequired(archives.ArcTreeError):
    """Publication could not restore a volume; keep the private rollback directory intact."""


@contextmanager
def private_workspace(parent: Path):
    """Request private permissions subject to filesystem ACLs; retain work when rollback fails."""
    if os.name == "nt" and sys.version_info < (3, 12, 10):
        fail("Private temporary directories on Windows require Python 3.12.10 or newer")
    root = Path(tempfile.mkdtemp(prefix=".arcrepack-", dir=parent))
    retain = False
    try:
        yield root
    except RecoveryRequired:
        retain = True
        raise
    finally:
        if not retain:
            shutil.rmtree(root)


@dataclass(frozen=True)
class Entry:
    name: str
    directory: bool
    size: int
    crc: int | None
    encrypted: bool = False

    @property
    def relative(self) -> str:
        return safe_relative(self.name)


def safe_relative(name: str) -> str:
    """Accept unambiguous portable relative paths, never drive paths, ADS or native selectors."""
    name = name.replace("\\", "/")
    if name.startswith("./"):
        name = name[2:]
    name = name.removesuffix("/")
    parts = name.split("/")
    if (not name or name.startswith(("/", "-", "@"))
            or any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*\u2028\u2029' for c in name)
            or any(p in ("", ".", "..") or p.endswith((" ", "."))
                   or re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", p)
                   for p in parts)):
        fail("Unsafe or unrepresentable archive path")
    return "/".join(parts)


def validate_entries(entries: Sequence[Entry]) -> dict[str, int | None]:
    """Reject duplicates and file/directory collisions before any extracted file is created."""
    explicit = {}
    tree = {}
    spellings = {}
    for entry in entries:
        path = entry.relative
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            name = "/".join(parts[:i])
            key = os.path.normcase(name)
            if key in spellings and spellings[key] != name:
                fail("Colliding archive paths")
            spellings[key] = name
            value = entry.size if i == len(parts) and not entry.directory else None
            if name in tree and (tree[name] is not None or value is not None):
                fail("Duplicate archive path or file/directory collision")
            tree[name] = value
        if path in explicit:
            fail("Duplicate archive entry")
        explicit[path] = entry
        if entry.size < 0 or (entry.directory and entry.size):
            fail("Invalid archive entry size")
    return tree


def _fields(lines: list[str], separator: str) -> dict[str, str]:
    fields = {}
    for line in lines:
        if not line:
            continue
        key, sep, value = line.partition(separator)
        key = key.strip()
        if not sep or key in fields:
            fail("Ambiguous archive listing; paths cannot be verified safely")
        fields[key] = value
    return fields


def display_integer(value: str) -> int:
    if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", value):
        fail("Unsupported SecureZIP integer format")
    return int(value.replace(",", ""))


def parse_listing(text: str, family: str) -> list[Entry]:
    """Fail closed on ambiguous native listings, links, streams and special filesystem objects."""
    text = text.replace("\r\n", "\n")
    try:
        if family == "zip":
            _, marker, body = text.partition("         File Name: ")
            count = re.search(r"^       Total Files: ([\d,]+)\s*$", text, re.MULTILINE)
            if not count:
                fail("Unsupported SecureZIP listing")
            records = (marker + body).split("-------------------\n", 1)[0]
            chunks = records.split("         File Name: ")[1:]
            if len(chunks) != display_integer(count[1]):
                fail("Incomplete SecureZIP listing")
            result = []
            for chunk in chunks:
                name, _, rest = chunk.partition("\n")
                data = _fields(rest.split("\n"), ": ")
                if any("link" in key.casefold() and value for key, value in data.items()):
                    fail("Links in input archives are not supported")
                directory = "D" in data["Attributes"] or name.endswith(("/", "\\"))
                result.append(Entry(name, directory, display_integer(data["Uncompressed Size"]),
                                    int(data["32 bit CRC value"], 16),
                                    "encrypted" in data["File Type"].casefold()))
            return result
        _, marker, body = text.partition("----------\n")
        if not marker:
            fail("Unsupported 7-Zip technical listing")
        result = []
        for block in body.strip("\n").split("\n\n"):
            if not block:
                continue
            data = _fields(block.split("\n"), " = ")
            attributes = data.get("Attributes", "")
            modes = re.findall(r"(?:^| )([bcdlps-][rwxstST-]{9})(?: |$)", attributes)
            if (any("link" in key.casefold() and value for key, value in data.items())
                    or data.get("Alternate Stream") == "+"
                    or any(mode[0] not in "-d" for mode in modes)):
                fail("Links, alternate streams and special files are not supported")
            result.append(Entry(data["Path"], data.get("Folder") == "+" or attributes.startswith("D"),
                                int(data["Size"]), int(data["CRC"], 16) if data.get("CRC") else None,
                                data["Encrypted"] == "+"))
        return result
    except (KeyError, ValueError):
        fail("Unsupported or malformed archive listing")


@dataclass(frozen=True)
class Reader:
    family: str
    executable: Path
    format: str | None = None

    def listing(self, archive: Path, password: bytes | None) -> tuple[list[Entry], bool]:
        options = ["-view=detail", "-UTF8"] if self.family == "zip" else ["l", "-slt", "-sccUTF-8"]
        with tempfile.TemporaryFile(dir=archive.parent) as output:
            result = archives.run_archiver([str(self.executable), *options, str(archive)],
                                          cwd=archive.parent, password_input=password or b"", quiet=True, stdout=output)
            if result.returncode:
                return [], False
            output.seek(0)
            data = output.read(64 * 1024 * 1024 + 1)
        if len(data) > 64 * 1024 * 1024:
            fail("Archive listing exceeds 64 MiB")
        try:
            text = data.decode("utf-8")
            if self.format in ("7z", "rar"):
                types = set(re.findall(r"^Type = (\S+)\r?$", text, re.MULTILINE))
                expected = {"7z"} if self.format == "7z" else {"Rar", "Rar5"}
                if not types & expected:
                    fail("Archive format does not match its extension or configured profile")
            return parse_listing(text, self.family), True
        except UnicodeError:
            fail("The archiver must return a UTF-8 listing")

    def inspect(self, archive: Path, password: bytes | None) -> tuple[list[Entry], bool]:
        """Validate the complete manifest and require a secret when headers or any file are encrypted."""
        raw_zip_entries = inspect_zip_directory(archive) if self.family == "zip" else None
        entries, opened = self.listing(archive, None)
        encrypted_headers = not opened
        if not opened and password is not None:
            entries, opened = self.listing(archive, password)
        if not opened:
            fail("Cannot read archive: check --input-password or --input-password-file, format and all volumes")
        encrypted = encrypted_headers or any(entry.encrypted for entry in entries)
        if encrypted and password is None:
            fail("Encrypted input requires --input-password or --input-password-file")
        validate_entries(entries)
        if raw_zip_entries is not None and validate_entries(raw_zip_entries) != validate_entries(entries):
            fail("SecureZIP changed input paths or sizes; refusing a lossy conversion")
        return entries, encrypted

    def read_file(self, archive: Path, entry: Entry, password: bytes | None, output, *, scratch: Path) -> str:
        """Only the parent writes filesystem paths; the child returns a single file on stdout."""
        options = (["-console", "-silent=normal", "-UTF8"] if self.family == "zip"
                   else ["x", "-so", "-spd", "-sccUTF-8"])
        with tempfile.TemporaryFile(dir=scratch) as stream:
            result = archives.run_archiver([str(self.executable), *options, str(archive), entry.name],
                                          cwd=scratch, password_input=password or b"", quiet=True, stdout=stream)
            if result.returncode:
                fail("File extraction failed; check the password and archive integrity")
            length = stream.tell()
            stream.seek(0)
            prefix_length = length - entry.size
            # SecureZIP writes its masked prompt to stdout even in console mode.
            # Never guess a content boundary: accept only the observed public prompt grammar.
            if self.family == "zip" and 0 < prefix_length <= 4096:
                prefix = stream.read(prefix_length)
                if not re.fullmatch(rb"(?:Passphrase\? \*+\r?\n)+", prefix):
                    fail("Unsupported SecureZIP console prompt")
            elif prefix_length:
                fail("Extracted size differs from the archive listing")
            digest = hashlib.sha256()
            crc = 0
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                crc = zlib.crc32(chunk, crc)
                if output is not None:
                    output.write(chunk)
            if entry.crc is not None and crc != entry.crc:
                fail("Extracted CRC differs from the archive listing")
            return digest.hexdigest()


def inspect_zip_directory(archive: Path) -> list[Entry] | None:
    """Inspect exposed ZIP names before SecureZIP can normalize them; encrypted directories use native listing."""
    try:
        with zipfile.ZipFile(archive) as source:
            infos = source.infolist()
    except (zipfile.BadZipFile, NotImplementedError):
        return None
    entries = []
    for info in infos:
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            fail("ZIP links and special files are not supported")
        name = info.orig_filename
        if not info.flag_bits & 0x800:
            # PKZIP -UTF8 writes UTF-8 names without always setting the ZIP UTF-8 flag.
            # Retain CP437 for names which are not valid UTF-8; compare against the native view below.
            try:
                name = name.encode("cp437").decode("utf-8")
            except UnicodeError:
                pass
        entries.append(Entry(name, info.is_dir(), info.file_size, info.CRC))
    validate_entries(entries)
    return entries


def nominal_archive(path: Path) -> Path:
    name = re.sub(r"(?i)(\.7z)\.\d+$", r"\1", path.name)
    name = re.sub(r"(?i)\.part\d+(\.rar)$", r"\1", name)
    name = re.sub(r"(?i)\.z\d+$", ".zip", name)
    name = re.sub(r"(?i)\.r\d+$", ".rar", name)
    return path.with_name(name)


def family_files(nominal: Path) -> list[Path]:
    paths = [p for p in nominal.parent.iterdir() if archives.is_archive_artifact(nominal.name, p.name)
             or (nominal.suffix.lower() == ".rar"
                 and re.fullmatch(re.escape(nominal.stem) + r"\.[rR]\d+", p.name))]
    for path in paths:
        mode = path.lstat()
        if (not stat.S_ISREG(mode.st_mode) or path.is_symlink()
                or getattr(mode, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            fail("Archive volumes must be regular files, without links or reparse points")
    return sorted(paths)


def first_volume(nominal: Path, paths: Sequence[Path]) -> Path:
    """Reject mixed families and gaps; native reads/tests also detect missing final volumes."""
    groups = {}
    for path in paths:
        suffix = path.name[len(nominal.stem):]
        pattern = re.search(r"(?i)(\.part|\.7z\.|\.z|\.r)(\d+)", suffix)
        if pattern:
            group = pattern[1].lower()
            groups.setdefault(group, []).append((int(pattern[2]), path))
    if len(groups) > 1 or (".part" in groups or ".7z." in groups) and nominal in paths:
        fail("Mixed archive volume families")
    if groups:
        group, volumes = next(iter(groups.items()))
        volumes.sort()
        start = 0 if group == ".r" else 1
        if [n for n, _ in volumes] != list(range(start, start + len(volumes))):
            fail("Missing, duplicate or non-contiguous archive volumes")
        if group in (".r", ".z"):
            if nominal not in paths:
                fail("Missing main archive volume")
            return nominal
        return volumes[0][1]
    if paths != [nominal]:
        fail("Archive not found or unsupported volume names")
    return nominal


def reader_for(family: str, profiles: dict[str, archives.ArchiverConfig]) -> Reader:
    key = "zip" if family == "zip" else "7z"
    profile = profiles.get(key)
    if profile is None or archives.encryption_family(profile) != key or profile.backend != "command":
        fail(f"Reading this archive requires the native {key} profile in ArcTree configuration")
    # Reject raw passwords even when this profile is used only for reading.
    archives.configure_encryption(profile, None)
    return Reader(key, archives.resolve_executable(profile.executable), family)


def extract(reader: Reader, archive: Path, entries: Sequence[Entry], password: bytes | None,
            root: Path) -> dict[str, str | None]:
    """Populate an empty private root with validated paths; return file hashes and implied directories."""
    tree = validate_entries(entries)
    result = {}
    for name, size in tree.items():
        if size is None:
            root.joinpath(*name.split("/")).mkdir(parents=True, exist_ok=True)
            result[name] = None
    for entry in entries:
        if not entry.directory:
            path = root.joinpath(*entry.relative.split("/"))
            with path.open("xb") as output:
                result[entry.relative] = reader.read_file(archive, entry, password, output, scratch=root.parent)
    return result


def pack(profile: archives.ArchiverConfig, executable: Path, root: Path, target: Path,
         encryption: archives.ArchiveEncryption | None) -> None:
    """Write a fresh archive from all extracted files and empty leaf directories using the shared profile."""
    if profile.recursive_arguments is None:
        fail("ArcRePack requires recursive_arguments for an exact UTF-8 file list")
    specs = []
    for directory, dirs, files in os.walk(root):
        base = Path(directory)
        specs.extend("." + os.sep + str((base / name).relative_to(root)) for name in sorted(files))
        if not dirs and not files and base != root:
            specs.append("." + os.sep + str(base.relative_to(root)))
    if not specs:
        fail("An archive with no entries cannot be repacked by the configured native writers")
    listing = target.parent / "files.lst"
    listing.write_text("\n".join(specs) + "\n", encoding="utf-8")
    # Native directory selection is needed to store empty ZIP directories; no compression settings are copied.
    extra = ["-directories"] if archives.encryption_family(profile) == "zip" else []
    command = [str(executable), *profile.recursive_arguments, *extra, str(target), "@" + str(listing)]
    password = encryption.password_input * (2 if encryption.family == "zip" else 1) if encryption else b""
    result = archives.run_archiver(command, cwd=root, password_input=password, quiet=True)
    if result.returncode:
        fail(f"Archive creation failed (code {result.returncode})")


def publish(staged: Path, target: Path, rollback: Path, *, overwrite: bool) -> list[Path]:
    """Use non-clobbering links; restore the entire old family if publication fails or is interrupted."""
    old = family_files(target)
    if old and not overwrite:
        fail("Result already exists; use --overwrite to replace its entire volume family")
    new = family_files(staged)
    if not new:
        fail("No verified result volumes to publish")
    moved, published = [], []
    try:
        for path in old:
            saved = rollback / path.name
            path.rename(saved)
            moved.append((saved, path))
        for path in new:
            final = target.parent / path.name
            os.link(path, final)
            published.append(final)
    except BaseException:
        try:
            for path in published:
                path.unlink()
            for saved, path in reversed(moved):
                saved.rename(path)
        except OSError:
            raise RecoveryRequired(f'Publication rollback failed; previous volumes are retained in "{rollback}"',
                                   archives.ExitCode.ARCHIVE_NOT_CREATED) from None
        raise
    return published


def resolve_password(path: Path | None, value: str | Literal[True] | None, label: str) -> bytes | None:
    """True requests a hidden prompt. Never fall back to echoed or piped input."""
    if path is not None:
        if value is not None:
            fail("Choose only one password source for each archive")
        return archives.read_password_file(path)
    if value is None:
        return None
    if value is True:
        if not sys.stdin or not sys.stdin.isatty():
            fail("Hidden password input requires an interactive terminal. Use a password file instead")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                value = getpass.getpass(f"{label} password: ")
        except (EOFError, OSError, getpass.GetPassWarning):
            fail("Cannot read a hidden password. Use a password file instead")
    return archives.encode_password(value)


def repack(source: Path, target: Path, *, config: Path = archives.DEFAULT_CONFIG_PATH,
           input_password_file: Path | None = None, password_file: Path | None = None,
           input_password: str | Literal[True] | None = None, password: str | Literal[True] | None = None,
           no_encryption: bool = False, overwrite: bool = False, fips: bool = False) -> list[Path]:
    """Stage input volumes, verify bytes and tree, then publish without backup state."""
    if no_encryption and (password_file or password is not None or fips):
        fail("--no-encryption cannot be combined with --password, --password-file or --fips")
    source = nominal_archive(source.absolute())
    target = target.absolute()
    if source.suffix.lower() not in (".zip", ".rar", ".7z") or target.suffix.lower() not in (".zip", ".rar", ".7z"):
        fail("Source and result must be ZIP, RAR or 7z; result must use the nominal extension")
    if nominal_archive(target) != target:
        fail("Specify the nominal result name, without a volume suffix")
    source = source.parent.resolve(strict=True) / source.name
    target = target.parent.resolve(strict=True) / target.name
    source_files = family_files(source)
    first_volume(source, source_files)
    old = family_files(target)
    if source == target or any(a.samefile(b) for a in source_files for b in old):
        fail("Source and result must be different archive families")
    if old and not overwrite:
        fail("Result already exists; use --overwrite")
    profiles = archives.load_archiver_configs(config)
    family = target.suffix.lower()[1:]
    profile = profiles.get(family)
    if (profile is None or profile.backend != "command" or archives.encryption_family(profile) != family
            or profile.extension.lower() != family):
        fail("Result requires a native profile with the corresponding extension in ArcTree configuration")
    profile, _ = archives.configure_encryption(profile, None)
    executable = archives.resolve_executable(profile.executable)
    source_reader = reader_for(source.suffix.lower()[1:], profiles)
    result_reader = reader_for(family, profiles)
    # The supplied files are never copied into the extracted tree or archive selection.
    for secret in (input_password_file, password_file):
        if secret and any(secret.resolve(strict=True) == p.resolve() for p in (*source_files, *old)):
            fail("A password file cannot be an input or result archive volume")
    input_secret = resolve_password(input_password_file, input_password, "Source archive")
    output_password = resolve_password(password_file, password, "New result archive")
    lock = target.parent / ("." + target.name + ".arcrepack.lock")
    lock.open("x", encoding="ascii").close()
    try:
        with private_workspace(target.parent) as work:
            incoming, data, outgoing, rollback = (work / name for name in ("input", "data", "output", "rollback"))
            for path in (incoming, data, outgoing, rollback):
                path.mkdir(mode=0o700)
            before = [(p.stat().st_size, p.stat().st_mtime_ns) for p in source_files]
            for path in source_files:
                shutil.copyfile(path, incoming / path.name)
            if before != [(p.stat().st_size, p.stat().st_mtime_ns) for p in source_files]:
                fail("Source volumes changed while copying")
            source_copy = first_volume(incoming / source.name, family_files(incoming / source.name))
            entries, encrypted = source_reader.inspect(source_copy, input_secret)
            if output_password is None and encrypted and not no_encryption:
                output_password = input_secret
            encryption = None
            if output_password is not None:
                profile, encryption = archives.encrypt_profile(profile, output_password, fips=fips)
            elif fips:
                fail("--fips requires encrypted SecureZIP output")
            print("Extracting and checking input", flush=True)
            expected = extract(source_reader, source_copy, entries, input_secret, data)
            staged = outgoing / target.name
            print("Creating and verifying result", flush=True)
            pack(profile, executable, data, staged, encryption)
            staged_first = first_volume(staged, family_files(staged))
            archives.test_archive(executable, family, staged_first, password_input=output_password)
            result_entries, result_encrypted = result_reader.inspect(staged_first, output_password)
            if result_encrypted != (output_password is not None):
                fail("Result encryption does not match the requested policy")
            if validate_entries(result_entries) != validate_entries(entries):
                fail("Result paths or sizes differ from the input archive")
            for entry in result_entries:
                if not entry.directory and result_reader.read_file(staged_first, entry, output_password, None, scratch=work) != expected[entry.relative]:
                    fail("Result content differs from the input archive")
            return publish(staged, target, rollback, overwrite=overwrite)
    finally:
        lock.unlink(missing_ok=True)


def create_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, epilog=version.HELP + updates.HELP)
    parser.add_argument("source", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--config", type=Path, default=archives.DEFAULT_CONFIG_PATH, help="shared ArcTree JSON configuration")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input-password-file", type=Path, help="UTF-8 passphrase for the source")
    source.add_argument("--input-password", nargs="?", const=True, action="append", metavar="TEXT",
                        help="source password (omit TEXT to prompt after paths, explicit text is visible in argv)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--password-file", type=Path, help="UTF-8 passphrase for the result")
    group.add_argument("--password", nargs="?", const=True, action="append", metavar="TEXT",
                       help="new password (omit TEXT to prompt after paths, explicit text is visible in argv)")
    group.add_argument("--no-encryption", action="store_true", help="explicitly remove input encryption")
    parser.add_argument("--fips", action="store_true", help="enable SecureZIP FIPS mode for encrypted output")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing result after verification")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if version.show_version("ArcRePack", argv):
        return 0
    update = updates.dispatch(argv)
    if update is not None:
        return update
    parser = create_argument_parser()
    args, extra = parser.parse_known_args(argv)
    # argparse normally echoes stray tokens, which could be part of a password.
    if extra:
        parser.error("unexpected arguments (use --password=TEXT for a leading dash)")
    if len(args.input_password or []) > 1 or len(args.password or []) > 1:
        parser.error("specify each password only once")
    try:
        paths = repack(args.source, args.result, config=args.config, input_password_file=args.input_password_file,
                       input_password=args.input_password[0] if args.input_password else None,
                       password=args.password[0] if args.password else None,
                       password_file=args.password_file, no_encryption=args.no_encryption, overwrite=args.overwrite, fips=args.fips)
        print(f"Published {len(paths)} archive file(s): {args.result}")
        return 0
    except archives.ArcTreeError as error:
        parser.exit(int(error.return_code), f"{parser.prog}: Error: {error}\n")
    except OSError:
        # Child/native diagnostics are intentionally suppressed: they may contain private names or echoed input.
        parser.exit(105, f"{parser.prog}: File or archiver operation failed; check paths, permissions and the result lock\n")


def run_cli(argv: Sequence[str] | None = None) -> int:
    previous = {}
    stopping = False

    def interrupted(signum, frame):
        nonlocal stopping
        if not stopping:
            stopping = True
            raise KeyboardInterrupt

    try:
        for name in ("SIGINT", "SIGBREAK"):
            if (signum := getattr(signal, name, None)) is not None:
                previous[signum] = signal.signal(signum, interrupted)
        return main(argv)
    except KeyboardInterrupt:
        return 130
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(run_cli())
