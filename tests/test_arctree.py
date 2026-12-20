from __future__ import annotations

import base64
import hashlib
import json
import os
import signal
import sys
import tarfile
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch

from arctree import backup as ArcTree
from arctree import rename_slash as RenameArchiveSlash


def directory_snapshot(directory: Path) -> dict:
    # Path.walk failure injection must not affect the independent before/after snapshot on Python 3.12.
    paths = [directory]
    for parent, directories, files in os.walk(directory):
        paths.extend(Path(parent) / name for name in (*directories, *files))
    return {path.relative_to(directory).as_posix():
            (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
            for path in paths}


class ConfigTests(unittest.TestCase):
    def test_internal_tar_zst_settings_are_validated_without_loading_the_dependency(self):
        raw = dict(ArcTree.DEFAULT_CONFIG["archivers"]["tar.zst"])
        with patch.dict(sys.modules, {"zstandard": None}):
            config = ArcTree.ArchiverConfig.from_mapping("tar.zst", raw, volume_size_bytes=123)
        self.assertEqual((12, -1, "tar.zst", ()),
                         (config.compression_level, config.threads, config.backend, config.recursive_arguments))
        for key, values in {"compression_level": (0, 23, True), "threads": (-2, False),
                            "backend": ("unknown",), "recursive_arguments": (None, ["-r"]),
                            "arguments": (["--level=12"],)}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    ArcTree.ArchiverConfig.from_mapping("bad", {**raw, key: value}, volume_size_bytes=123)

    def test_default_config_loads_all_archivers(self) -> None:
        archivers = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)

        self.assertEqual({"zip", "rar", "7z", "tar.zst"}, archivers.keys())
        self.assertIn("-v4294963200b", archivers["rar"].arguments)
        self.assertIsNone(archivers["7z"].nothing_to_do_code)
        self.assertEqual("Nothing to do!", archivers["zip"].exit_codes[8])
        self.assertEqual("-ms", archivers["rar"].store_only)
        self.assertIsNone(archivers["zip"].store_only)
        self.assertIsNone(archivers["7z"].store_only)
        self.assertEqual(
            ArcTree.DEFAULT_CONFIG,
            json.loads(ArcTree.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")),
        )


    def test_rar_profiles_do_not_request_ntfs_streams(self):
        profile = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"]
        for arguments in (profile.arguments, profile.recursive_arguments):
            self.assertNotIn("-os", arguments)

    def test_missing_config_uses_built_in_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archivers = ArcTree.load_archiver_configs(Path(directory) / "missing.json")
        self.assertEqual({"zip", "rar", "7z", "tar.zst"}, archivers.keys())
        self.assertIn("-v4294963200b", archivers["rar"].arguments)
        self.assertEqual("-ms", archivers["rar"].store_only)

    def test_store_only_config_is_optional_and_validated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "custom.json"
            config = json.loads(json.dumps(ArcTree.DEFAULT_CONFIG))
            rar_config = config["archivers"]["rar"]
            del rar_config["store_only"]
            config_path.write_text(json.dumps(config), encoding="utf-8")
            self.assertIsNone(ArcTree.load_archiver_configs(config_path)["rar"].store_only)
            for value in (None, "--store="):
                with self.subTest(value=value):
                    rar_config["store_only"] = value
                    config_path.write_text(json.dumps(config), encoding="utf-8")
                    self.assertEqual(value, ArcTree.load_archiver_configs(config_path)["rar"].store_only)
            for value in ("", "  ", False, 42, [], {}):
                with self.subTest(value=value):
                    rar_config["store_only"] = value
                    config_path.write_text(json.dumps(config), encoding="utf-8")
                    with self.assertRaises(ArcTree.ArcTreeError) as raised:
                        ArcTree.load_archiver_configs(config_path)
                    self.assertEqual(ArcTree.ExitCode.INVALID_ARGUMENTS, raised.exception.return_code)
                    self.assertIn("store_only", str(raised.exception))

    def test_recursive_commands_are_optional_and_validated(self) -> None:
        config = dict(ArcTree.DEFAULT_CONFIG["archivers"]["rar"])
        del config["recursive_arguments"]
        self.assertIsNone(ArcTree.ArchiverConfig.from_mapping("old", config, volume_size_bytes=123).recursive_arguments)
        config["recursive_arguments"] = ["u", "-v{volume_size_bytes}b", "-scfl"]
        self.assertEqual(("u", "-v123b", "-scfl"),
                         ArcTree.ArchiverConfig.from_mapping("custom", config, volume_size_bytes=123).recursive_arguments)
        for value in ([], "-r", [False], ["{unknown}"]):
            with self.subTest(value=value):
                config["recursive_arguments"] = value
                with self.assertRaises(ValueError):
                    ArcTree.ArchiverConfig.from_mapping("bad", config, volume_size_bytes=123)

    def test_external_config_replaces_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "custom.json"
            config = json.loads(json.dumps(ArcTree.DEFAULT_CONFIG))
            config["volume_size_bytes"] = 1234
            config["archivers"] = {"rar": config["archivers"]["rar"]}
            config_path.write_text(json.dumps(config), encoding="utf-8")
            archivers = ArcTree.load_archiver_configs(config_path)
        self.assertEqual({"rar"}, archivers.keys())
        self.assertIn("-v1234b", archivers["rar"].arguments)

    def test_invalid_existing_config_does_not_fall_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "invalid.json"
            for content in ("{", "[]", "{}"):
                with self.subTest(content=content):
                    config_path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ArcTree.ArcTreeError):
                        ArcTree.load_archiver_configs(config_path)

    def test_export_defaults_without_archiving(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "export.json"
            with patch("arctree.backup.run_backup") as backup, redirect_stdout(StringIO()):
                self.assertEqual(0, ArcTree.main(["backup", "--export-config", str(config_path)]))
            backup.assert_not_called()
            self.assertEqual(ArcTree.DEFAULT_CONFIG, json.loads(config_path.read_text(encoding="utf-8")))
            self.assertEqual(
                ArcTree.load_archiver_configs(config_path),
                ArcTree.load_archiver_configs(Path(directory) / "missing.json"),
            )

    def test_export_default_path_and_preserve_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "ArcTree.json"
            with patch("arctree.backup.DEFAULT_CONFIG_PATH", config_path), redirect_stdout(StringIO()):
                self.assertEqual(0, ArcTree.main(["backup", "--export-config"]))
            config_path.write_text("custom content", encoding="utf-8")
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.export_config(config_path)
            self.assertEqual("custom content", config_path.read_text(encoding="utf-8"))

    def test_export_write_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.export_config(Path(directory) / "missing" / "config.json")


class TarZstdTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source, self.destination = self.root / "Source", self.root / "Backup"
        self.source.mkdir()
        self.destination.mkdir()
        (self.source / "root.txt").write_bytes(b"root")
        (self.source / "Docs" / "Sub").mkdir(parents=True)
        (self.source / "Docs" / "данные без расширения").write_bytes(b"Unicode name")
        (self.source / "Docs" / "Sub" / "deep.txt").write_bytes(b"deep")
        (self.source / "Docs" / "Sub" / "drop.tmp").write_bytes(b"excluded")
        (self.source / ".arctreeignore").write_text("*.tmp\n.arctreeignore\n", encoding="utf-8")
        self.config_path = self.root / "config.json"
        self.config = {"volume_size_bytes": 123, "archivers": {
            "tar.zst": {**ArcTree.DEFAULT_CONFIG["archivers"]["tar.zst"], "threads": 0}}}
        self.save_config()

    def save_config(self):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")

    def backup(self, *options):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), \
                patch("arctree.backup.resolve_executable", side_effect=AssertionError("external executable lookup")), \
                patch("arctree.backup.subprocess.Popen", side_effect=AssertionError("external process")):
            result = ArcTree.main(["backup", str(self.source), str(self.destination),
                                   "--config", str(self.config_path), "--archiver", "tar.zst", *options])
        return result, output.getvalue()

    def read_archive(self, path):
        try:
            import zstandard
        except ImportError:
            self.skipTest("optional zstandard package is not installed")
        from io import BytesIO
        with path.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as reader:
            data = reader.read()
        with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
            return {member.name: archive.extractfile(member).read() for member in archive if member.isfile()}

    def require_zstandard(self):
        try:
            import zstandard
        except ImportError:
            self.skipTest("optional zstandard package is not installed")

    def test_missing_library_fails_before_any_destination_changes(self):
        before = directory_snapshot(self.destination)
        with patch.dict(sys.modules, {"zstandard": None}), self.assertRaises(SystemExit) as raised:
            self.backup()
        self.assertEqual(104, raised.exception.code)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_internal_writer_identity_is_portable_and_accepts_the_installed_legacy_writer(self):
        profile = ArcTree.load_archiver_configs(self.config_path)["tar.zst"]
        job = ArcTree.ArchiveJob(self.source, self.destination / "Source.tar.zst", "*")
        settings = asdict(profile)
        for field in ("recursive_arguments", "store_only"):
            del settings[field]
        settings.update(executable_path="env/zstandard/__init__.py", executable_mtime_ns=123, hashes=True)
        legacy = {key: value for key, value in settings.items() if key not in ("compression_level", "threads")}
        legacy.update(recursive=False, settings_policy="compression-independent-v1")
        old_hash = hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()
        current, accepted = ArcTree.archive_settings_fingerprints(settings, profile, job)
        self.assertIn(old_hash, accepted)
        moved = dict(settings, executable_path="other/writer", executable_mtime_ns=456)
        self.assertEqual(current, ArcTree.archive_settings_fingerprints(moved, profile, job)[0])
        self.assertNotEqual(current, ArcTree.archive_settings_fingerprints(dict(moved, hashes=False), profile, job)[0])

    def test_selected_files_and_source_paths_are_preserved_for_folders_and_groups(self):
        self.require_zstandard()
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                self.destination = self.root / f"Backup-{grouped}"
                self.destination.mkdir()
                options = ("--group-size", "1MB") if grouped else ()
                before = directory_snapshot(self.destination)
                with patch("arctree.backup.write_tar_zst", side_effect=AssertionError("writing during preview")):
                    code, output = self.backup(*options, "--dry-run")
                self.assertEqual(0, code)
                self.assertIn("[CREATE]", output)
                self.assertEqual(before, directory_snapshot(self.destination))
                self.assertEqual(0, self.backup(*options)[0])
                archives = list(self.destination.glob("*.tar.zst"))
                self.assertEqual(2 if grouped else 3, len(archives))
                files = {}
                for archive in archives:
                    contents = self.read_archive(archive)
                    self.assertFalse(files.keys() & contents.keys())
                    files.update(contents)
                self.assertEqual({"Source/root.txt": b"root", "Source/Docs/данные без расширения": b"Unicode name",
                                  "Source/Docs/Sub/deep.txt": b"deep"}, files)
                self.assertTrue((self.destination / ArcTree.STATE_FILENAME).exists())
                self.assertFalse(list(self.destination.glob(".arctree-work-*")))
                self.assertFalse(list(self.destination.glob(".arctree-list-*")))

    def test_profile_changes_skip_archives_and_file_changes_rebuild_the_exact_contents(self):
        self.require_zstandard()
        self.assertEqual(0, self.backup("--group-size", "1MB")[0])
        original = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in self.destination.glob("*.tar.zst")}
        self.config["archivers"]["tar.zst"].update(compression_level=1, threads=1)
        self.save_config()
        before = directory_snapshot(self.destination)
        code, output = self.backup("--group-size", "1MB", "--dry-run")
        self.assertEqual(0, code)
        self.assertIn("[SKIP]", output)
        self.assertNotIn("[REBUILD]", output)
        self.assertEqual(before, directory_snapshot(self.destination))
        with patch("arctree.backup.write_tar_zst", side_effect=AssertionError("unchanged archive rewritten")):
            self.assertEqual(0, self.backup("--group-size", "1MB")[0])
        self.assertEqual(original, {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                                   for path in self.destination.glob("*.tar.zst")})
        (self.source / "Docs" / "Sub" / "deep.txt").unlink()
        (self.source / "Docs" / "new.txt").write_bytes(b"added")
        code, output = self.backup("--group-size", "1MB", "--dry-run")
        self.assertEqual(0, code)
        self.assertIn("[REBUILD]", output)
        code, output = self.backup("--group-size", "1MB")
        self.assertEqual(0, code)
        self.assertIn("Rebuild:", output)
        self.assertIn("level=1, threads=1", output)
        self.assertEqual({"Source/Docs/данные без расширения": b"Unicode name", "Source/Docs/new.txt": b"added"},
                         self.read_archive(self.destination / "Source／Docs.tar.zst"))

    def test_failed_or_interrupted_write_retains_the_previous_archive_and_allows_retry(self):
        self.require_zstandard()
        self.assertEqual(0, self.backup()[0])
        archive = self.destination / "Source.tar.zst"
        original = archive.read_bytes()
        for failure in (OSError("write failed"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                (self.source / "root.txt").write_bytes(b"changed")

                def fail(config, job, **kwargs):
                    job.archive_path.write_bytes(b"partial frame")
                    raise failure

                with patch("arctree.backup.write_tar_zst", side_effect=fail):
                    if isinstance(failure, KeyboardInterrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            self.backup()
                    else:
                        self.assertEqual(108, self.backup()[0])
                self.assertEqual(original, archive.read_bytes())
                self.assertFalse((self.destination / ArcTree.LOCK_FILENAME).exists())
                state = ArcTree.load_backup_state(self.destination / ArcTree.STATE_FILENAME)
                self.assertTrue(next(iter(state["sources"].values()))["."]["pending"])
                self.assertEqual(0, self.backup()[0])
                original = archive.read_bytes()
                self.assertEqual({"Source/root.txt": b"changed"}, self.read_archive(archive))
                (self.source / "root.txt").write_bytes(b"next revision")

    def test_status_recognizes_tar_zst_without_importing_the_writer(self):
        self.require_zstandard()
        self.assertEqual(0, self.backup()[0])
        (self.destination / "untracked.tar.zst").write_bytes(b"untracked")
        output = StringIO()
        with patch.dict(sys.modules, {"zstandard": None}), redirect_stdout(output):
            self.assertEqual(1, ArcTree.main(["status", str(self.destination)]))
        self.assertIn("untracked.tar.zst", output.getvalue())
        self.assertNotIn("[MISSING]", output.getvalue())

    def test_archive_is_readable_by_external_7zip(self):
        import shutil
        from io import BytesIO

        self.require_zstandard()
        executable = shutil.which("7z")
        if executable is None:
            self.skipTest("7-Zip is not installed")
        self.assertEqual(0, self.backup()[0])
        result = subprocess.run([executable, "x", "-so", str(self.destination / "Source.tar.zst")],
                                capture_output=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        with tarfile.open(fileobj=BytesIO(result.stdout), mode="r:") as archive:
            self.assertEqual(["Source/root.txt"], archive.getnames())
            self.assertEqual(b"root", archive.extractfile("Source/root.txt").read())

    def test_store_only_warns_and_keeps_the_selected_content(self):
        self.require_zstandard()
        code, output = self.backup("--store-only", "txt")
        self.assertEqual(0, code)
        self.assertIn("option ignored", output)
        self.assertEqual({"Source/root.txt": b"root"}, self.read_archive(self.destination / "Source.tar.zst"))


class IgnoreTests(unittest.TestCase):
    def test_patterns_are_relative_to_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ignore"
            path.write_text("# comment\n\n*.tmp\n/cache/\n.git/\nbuild/**/x?.txt\n", encoding="utf-8")
            rules = ArcTree.load_ignore_rules(path)
        def matches(name, is_directory=False):
            return any(rule.matches(Path(name), is_directory=is_directory) for rule in rules)
        self.assertTrue(matches("nested/file.tmp"))
        self.assertFalse(matches("file.tmp/keep.txt"))
        self.assertTrue(matches("cache", True))
        self.assertFalse(matches("nested/cache", True))
        self.assertFalse(matches("cache"))
        self.assertTrue(matches("nested/.git", True))
        self.assertTrue(matches("build/x1.txt"))
        self.assertTrue(matches("build/a/b/x2.txt"))
        self.assertFalse(matches("other/build/x1.txt"))

    def test_pruning_and_command_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "Source"
            (source / "cache" / "nested").mkdir(parents=True)
            (source / "empty").mkdir()
            (source / "keep.txt").write_text("keep", encoding="utf-8")
            (source / "omit.tmp").touch()
            (source / "empty" / "omit.tmp").touch()
            (source / "cache" / "nested" / "hidden.txt").touch()
            ignore = source / ".arctreeignore"
            ignore.write_text("cache/\n*.tmp\n.arctreeignore\n", encoding="utf-8")
            archiver = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"]
            entries = list(ArcTree.iter_archive_jobs(source, Path(directory), archiver,
                use_slash=True, ignore_rules=ArcTree.load_ignore_rules(ignore)))
            jobs = [job for job, _ in entries if job is not None]
            self.assertEqual(1, len(jobs))
            command = ArcTree.command_for_job(Path("rar"), archiver, jobs[0])
            self.assertEqual(".\\Source\\keep.txt" if sys.platform == "win32" else "./Source/keep.txt", command[-1])
            self.assertFalse(any("omit.tmp" in argument for argument in command))
            self.assertTrue(any("all files excluded" in message for _, message in entries))
            self.assertFalse(any("nested" in message for _, message in entries))

    def test_missing_and_unsupported_rules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ignore"
            self.assertEqual((), ArcTree.load_ignore_rules(path, optional=True))
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.load_ignore_rules(path)
            path.write_text("!keep.txt", encoding="utf-8")
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.load_ignore_rules(path)

    def test_main_combines_local_and_common_rules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Source"
            destination = root / "Backup"
            source.mkdir()
            destination.mkdir()
            (source / ".arctreeignore").write_text("*.tmp", encoding="utf-8")
            common = root / "common.ignore"
            common.write_text("cache/", encoding="utf-8")
            with patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)), patch("arctree.backup.run_backup", return_value=0) as backup:
                self.assertEqual(0, ArcTree.main(["backup", str(source), str(destination), "--exclude-from", str(common)]))
            self.assertEqual(2, len(backup.call_args.kwargs["ignore_rules"]))

    def test_help_describes_source_lists(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            ArcTree.main(["backup", "-h"])
        self.assertEqual(0, raised.exception.code)
        help_text = output.getvalue()
        self.assertIn("@listfile", help_text)
        self.assertIn("@backup.lst", help_text)


class ArgumentParserTests(unittest.TestCase):
    def test_modes_have_separate_help_and_require_an_explicit_command(self) -> None:
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            ArcTree.main(["-h"])
        self.assertEqual(0, raised.exception.code)
        self.assertIn("backup", output.getvalue())
        self.assertIn("status", output.getvalue())
        self.assertIn("archive", output.getvalue())
        self.assertNotIn("--group-size", output.getvalue())
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            ArcTree.main(["status", "-h"])
        self.assertEqual(0, raised.exception.code)
        self.assertIn("--report", output.getvalue())
        self.assertNotIn("--incremental", output.getvalue())
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            ArcTree.main(["archive", "cleanup", "-h"])
        self.assertEqual(0, raised.exception.code)
        self.assertIn("--unfinished", output.getvalue())
        self.assertIn("--dry-run", output.getvalue())
        for arguments in ([], ["Source", "Backup"], ["--export-config"], ["status", "Backup", "--group-size", "100MB"],
                          ["archive"], ["archive", "cleanup", "Backup"], ["archive", "cleanup", "Backup", "--unfinished", "--incremental"]):
            with self.subTest(arguments=arguments), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                ArcTree.main(arguments)
            self.assertEqual(2, raised.exception.code)

    def test_slash_naming_is_the_default(self) -> None:
        arguments = ArcTree.create_argument_parser().parse_args(["backup", "Source", "Backup"])

        self.assertTrue(arguments.use_slash)

    def test_square_naming_options(self) -> None:
        parser = ArcTree.create_argument_parser()

        for option in ("-b", "--square", "--square-brackets", "--square_brackets"):
            with self.subTest(option=option):
                arguments = parser.parse_args(["backup", "Source", "Backup", option])
                self.assertFalse(arguments.use_slash)

    def test_legacy_slash_options_remain_accepted(self) -> None:
        parser = ArcTree.create_argument_parser()

        for option in ("-s", "--slash"):
            with self.subTest(option=option):
                arguments = parser.parse_args(["backup", "Source", "Backup", option])
                self.assertTrue(arguments.use_slash)


class InterruptTests(unittest.TestCase):
    def test_console_interrupts_return_130_and_ignore_repeated_keys_until_cleanup_finishes(self):
        signals = [signal.SIGINT]
        if hasattr(signal, "SIGBREAK"):
            signals.append(signal.SIGBREAK)
        previous = {signum: signal.getsignal(signum) for signum in signals}
        for signum in signals:
            def interrupted_command(argv):
                installed = {registered: signal.getsignal(registered) for registered in signals}
                try:
                    signal.raise_signal(signum)
                finally:
                    self.assertEqual(installed, {registered: signal.getsignal(registered) for registered in signals})
                    signal.raise_signal(signum)
            errors = StringIO()
            with self.subTest(signum=signum), patch("arctree.backup.main", interrupted_command), redirect_stderr(errors):
                self.assertEqual(130, ArcTree.run_cli([]))
            self.assertIn("Interrupted by user", errors.getvalue())
            self.assertNotIn("Traceback", errors.getvalue())
            self.assertEqual(previous, {registered: signal.getsignal(registered) for registered in signals})

    def test_normal_and_argument_error_exits_restore_existing_signal_handlers(self):
        signals = [signal.SIGINT] + ([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])
        previous = {signum: signal.getsignal(signum) for signum in signals}
        with patch("arctree.backup.main", return_value=17):
            self.assertEqual(17, ArcTree.run_cli([]))
        with patch("arctree.backup.main", side_effect=SystemExit(2)), self.assertRaises(SystemExit) as raised:
            ArcTree.run_cli([])
        self.assertEqual(2, raised.exception.code)
        self.assertEqual(previous, {signum: signal.getsignal(signum) for signum in signals})

    def test_interrupted_archiver_is_killed_and_waited_for_before_unlocking_destination(self):
        with tempfile.TemporaryDirectory() as directory, patch("arctree.backup.subprocess.Popen") as launch:
            destination = Path(directory)
            lock = destination / ".arctree-state.lock"
            process = launch.return_value.__enter__.return_value
            attempts = 0

            def wait(*, timeout=None):
                nonlocal attempts
                self.assertTrue(lock.is_file())
                attempts += 1
                if attempts == 1:
                    raise subprocess.TimeoutExpired("archiver", 0.25)
                if attempts == 2:
                    raise KeyboardInterrupt
                process.kill.assert_called_once()
                return 0

            process.wait.side_effect = wait
            with self.assertRaises(KeyboardInterrupt), ArcTree.backup_session(destination, incremental=True, dry_run=False):
                ArcTree.run_archiver(["archiver"], cwd=destination)
            self.assertEqual(3, attempts)
            self.assertFalse(lock.exists())


class StatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.destination = Path(self.temporary.name) / "Backup"
        self.destination.mkdir()
        self.state = {"version": 1, "sources": {}}
        self.state_path = self.destination / ".arctree-state.json"
        self.archivers = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)

    def archive(self, name: str, data: bytes = b"archive") -> Path:
        path = self.destination / name
        path.write_bytes(data)
        return path

    def record(self, name: str, *artifacts: str, scope: str = "Source", pending: bool = False) -> None:
        metadata = {}
        for artifact in artifacts or (name,):
            stat = (self.destination / artifact).stat()
            metadata[artifact] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        entry = {"archive": name, "files": {}, "artifacts": metadata}
        if pending:
            entry["pending"] = True
        self.state["sources"].setdefault(scope, {})[name] = entry
        ArcTree.save_backup_state(self.state_path, self.state)

    def status(self, *options: str):
        output = StringIO()
        with redirect_stdout(output):
            result = ArcTree.main(["status", str(self.destination), *options])
        return result, output.getvalue()

    def test_untracked_archives_and_volumes_are_grouped_without_changing_files(self) -> None:
        names = ("old.rar", "split.part1.rar", "split.part2.rar", "seven.7z.001", "seven.7z.002", "zip.zip", "zip.z01")
        for name in names:
            self.archive(name)
        self.archive("notes.txt")
        temporary = self.destination / ".arctree-work-old"
        temporary.mkdir()
        (temporary / "ignored.rar").touch()
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                  for path in self.destination.iterdir() if path.is_file()}
        result, report = self.status()
        self.assertEqual(1, result)
        self.assertEqual(4, report.count("[UNTRACKED]"))
        self.assertIn("split.part1.rar, split.part2.rar", report)
        self.assertIn("seven.7z.001, seven.7z.002", report)
        self.assertNotIn("notes.txt", report)
        self.assertNotIn("ignored.rar", report)
        self.assertIn("Problem archives: 4", report)
        self.assertEqual(before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                                 for path in self.destination.iterdir() if path.is_file()})
        self.assertFalse(self.state_path.exists())

    def test_healthy_archives_from_all_scopes_are_omitted_including_custom_extensions(self) -> None:
        for name, artifacts, scope in (
            ("healthy.rar", ("healthy.rar",), "First"),
            ("parts.7z", ("parts.7z.001", "parts.7z.002"), "Second"),
            ("custom.arc", ("custom.arc",), "Third"),
            ("folder.part1.rar", ("folder.part1.rar",), "Fourth"),
            ("custom.json", ("custom.json",), "Fifth"),
            ("custom.bak", ("custom.bak",), "Sixth"),
        ):
            for artifact in artifacts:
                self.archive(artifact)
            self.record(name, *artifacts, scope=scope)
        result, report = self.status()
        self.assertEqual(0, result)
        self.assertIn("Problem archives: 0", report)
        for name in ("healthy.rar", "parts.7z", "custom.arc", "folder.part1.rar", "custom.json", "custom.bak"):
            self.assertNotIn(name, report)

    def test_state_failover_is_reported_without_mislabeling_or_modifying_healthy_archives(self):
        self.archive("healthy.rar")
        self.record("healthy.rar")
        self.state_path.write_text("{broken", encoding="utf-8")
        before = directory_snapshot(self.destination)
        result, report = self.status()
        self.assertEqual(1, result)
        self.assertIn("[STATE_RECOVERED]", report)
        self.assertIn("[STATE_COPY_INVALID]", report)
        self.assertNotIn("UNTRACKED", report)
        self.assertIn("Problem archives: 0", report)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_missing_or_damaged_duplicate_is_reported_without_writing(self):
        self.archive("healthy.rar")
        self.record("healthy.rar")
        backup = ArcTree.state_backup_path(self.state_path)
        for contents, expected in ((None, "STATE_COPY_MISSING"), ("{broken", "STATE_COPY_INVALID")):
            with self.subTest(contents=contents):
                if contents is None:
                    backup.unlink()
                else:
                    backup.write_text(contents, encoding="utf-8")
                before = directory_snapshot(self.destination)
                result, report = self.status()
                self.assertEqual(1, result)
                self.assertIn(f"[{expected}]", report)
                self.assertNotIn("STATE_RECOVERED", report)
                self.assertEqual(before, directory_snapshot(self.destination))

    def test_missing_changed_extra_and_pending_are_reported_but_healthy_archives_are_hidden(self) -> None:
        for name in ("healthy.rar", "changed.rar", "missing.rar", "pending.rar"):
            self.archive(name)
            self.record(name, pending=name == "pending.rar")
        (self.destination / "changed.rar").write_bytes(b"changed archive data")
        (self.destination / "missing.rar").unlink()
        for name in ("split.zip", "split.z01"):
            self.archive(name)
        self.record("split.zip", "split.zip", "split.z01")
        (self.destination / "split.z01").unlink()
        self.archive("split.z02")
        result, report = self.status()
        self.assertEqual(1, result)
        self.assertNotIn("healthy.rar", report)
        for code in ("CHANGED", "MISSING", "PENDING", "EXTRA"):
            self.assertIn(code, report)
        self.assertNotIn("UNTRACKED", report)
        self.assertIn("Missing recorded files: split.z01", report)
        self.assertIn("Unrecorded archive files: split.z02", report)
        self.assertIn("Problem archives: 4", report)

    def test_metadata_report_needs_no_sources_or_archiver_and_can_be_saved_as_utf8(self) -> None:
        self.archive("\u0430\u0440\u0445\u0438\u0432.rar")
        report_path = self.destination / "report.txt"
        with patch("arctree.backup.resolve_executable") as resolve, patch("arctree.backup.run_archiver") as launch, patch.object(Path, "walk") as walk:
            result, report = self.status("--report", str(report_path))
        self.assertEqual(1, result)
        self.assertEqual(report, report_path.read_text(encoding="utf-8"))
        self.assertIn("\u0430\u0440\u0445\u0438\u0432.rar", report)
        resolve.assert_not_called()
        launch.assert_not_called()
        walk.assert_not_called()

    def test_corrupt_state_is_an_error_and_does_not_mislabel_archives_untracked(self) -> None:
        self.archive("safe.rar")
        invalid_metadata = {"version": 1, "sources": {"Source": {".": {
            "archive": "safe.rar", "artifacts": {"safe.rar": {"size": "wrong", "mtime_ns": 1}},
        }}}}
        for contents in ("{", json.dumps(invalid_metadata)):
            with self.subTest(contents=contents):
                self.state_path.write_text(contents, encoding="utf-8")
                report_path = self.destination / "report.txt"
                output = StringIO()
                errors = StringIO()
                with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                    ArcTree.main(["status", str(self.destination), "--report", str(report_path)])
                self.assertEqual(108, raised.exception.code)
                self.assertEqual("", output.getvalue())
                self.assertIn("Cannot inspect backup state", errors.getvalue())
                self.assertFalse(report_path.exists())
                self.assertEqual(b"archive", (self.destination / "safe.rar").read_bytes())

    def test_report_cannot_overwrite_state_or_tracked_custom_archive(self) -> None:
        self.archive("healthy.arc")
        self.record("healthy.arc")
        self.archive("healthy.arc.001")
        for path in (self.state_path, ArcTree.state_backup_path(self.state_path),
                     self.destination / "healthy.arc", self.destination / "healthy.arc.001", self.destination / "new.zip"):
            original = path.read_bytes() if path.exists() else None
            with self.subTest(path=path), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                ArcTree.main(["status", str(self.destination), "--report", str(path)])
            self.assertEqual(101, raised.exception.code)
            self.assertEqual(original, path.read_bytes() if path.exists() else None)

    def test_fft_tolerates_only_small_archive_timestamp_rounding(self) -> None:
        import os
        path = self.archive("rounded.rar")
        self.record("rounded.rar")
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_999_999_999))
        self.assertEqual(1, self.status()[0])
        self.assertEqual(0, self.status("--fft")[0])
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        self.assertEqual(1, self.status("--fft")[0])

    def test_lock_and_conflicting_records_are_visible_and_never_removed(self) -> None:
        path = self.archive("conflict.rar")
        self.record(path.name, scope="First")
        self.record(path.name, scope="Second")
        lock = self.destination / ".arctree-state.lock"
        lock.write_text("pid=123")
        result, report = self.status()
        self.assertEqual(1, result)
        self.assertIn("[LOCK_PRESENT]", report)
        self.assertIn("[CONFLICT]", report)
        self.assertEqual("pid=123", lock.read_text())

    def test_custom_untracked_format_and_unreadable_archive_are_reported(self) -> None:
        path = self.archive("unreadable.rar")
        self.archive("custom.pkg")
        custom = replace(self.archivers["rar"], name="custom", extension="pkg")
        real_stat = Path.stat
        def fail_stat(candidate, *args, **kwargs):
            if candidate == path:
                raise PermissionError("access denied")
            return real_stat(candidate, *args, **kwargs)
        with patch.object(Path, "stat", fail_stat):
            problems = ArcTree.collect_archive_problems(self.destination, {"custom": custom})
        self.assertEqual({"unreadable.rar", "custom.pkg"}, {problem.name for problem in problems})
        unreadable = next(problem for problem in problems if problem.name == "unreadable.rar")
        self.assertIn("UNREADABLE", {code for code, _ in unreadable.issues})


class ArchiveCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.destination = Path(temporary.name).resolve() / "Backup"
        self.destination.mkdir()
        self.state_path = self.destination / ArcTree.STATE_FILENAME
        self.state = {"version": 1, "sources": {"Source": {}}}

    def archive(self, name, data=b"archive"):
        path = self.destination / name
        path.write_bytes(data)
        return path

    def record(self, name, *, verified=False, pending=True, work=None, scope="Source"):
        entry = {"archive": name, "files": {}, "artifacts": {}}
        if verified:
            entry["artifacts"] = ArcTree.artifact_snapshot(self.destination / name)
        if pending:
            entry["pending"] = True
        if work:
            entry["work_directories"] = work
        self.state["sources"].setdefault(scope, {})[name] = entry
        ArcTree.save_backup_state(self.state_path, self.state)

    def cleanup(self, *, dry_run=False, force=False):
        output = StringIO()
        with redirect_stdout(output), patch("arctree.backup.resolve_executable", side_effect=AssertionError("native tools are unnecessary")), \
                patch("arctree.backup.load_archiver_configs", side_effect=AssertionError("cleanup needs no config")), \
                patch("arctree.backup.run_archiver", side_effect=AssertionError("archiver launched")):
            code = ArcTree.main(["archive", "cleanup", str(self.destination), "--unfinished",
                                 *(["--dry-run"] if dry_run else []), *(["--force"] if force else [])])
        return code, output.getvalue()

    def preview(self, *, force=False):
        before = directory_snapshot(self.destination)
        real_open = Path.open

        def read_only(path, mode="r", *args, **kwargs):
            if any(flag in mode for flag in "wax+"):
                raise AssertionError(f"Write during cleanup preview: {path}")
            return real_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", read_only), \
                patch.object(Path, "mkdir", side_effect=AssertionError("directory created")), \
                patch.object(Path, "rename", side_effect=AssertionError("file moved")), \
                patch.object(Path, "unlink", side_effect=AssertionError("file deleted")), \
                patch("arctree.backup.save_backup_state", side_effect=AssertionError("state saved")):
            result = self.cleanup(dry_run=True, force=force)
        self.assertEqual(before, directory_snapshot(self.destination))
        return result

    def test_missing_records_are_forgotten_verified_archives_are_kept_and_uncertain_volumes_are_quarantined(self):
        healthy = self.archive("healthy.rar")
        self.record("healthy.rar", verified=True, pending=False)
        previous = self.archive("previous.rar", b"successful")
        self.record("previous.rar", verified=True)
        self.record("missing.rar")
        first = self.archive(".arctree-work-uncertain.7z.001", b"first volume")
        second = self.archive(".arctree-work-uncertain.7z.002", b"second volume")
        self.record(".arctree-work-uncertain.7z")
        before_state = json.loads(self.state_path.read_text(encoding="utf-8"))
        before_healthy = (healthy.read_bytes(), healthy.stat().st_mtime_ns)
        before_previous = (previous.read_bytes(), previous.stat().st_mtime_ns)
        code, report = self.preview()
        self.assertEqual(0, code)
        for marker in ("[FORGET]", "[KEEP]", "[QUARANTINE]"):
            self.assertIn(marker, report)
        for path in (first, second, previous):
            self.assertIn(str(path), report)
        self.assertIn("remove record", report)
        self.assertEqual(0, self.cleanup()[0])
        entries = ArcTree.load_backup_state(self.state_path)["sources"]["Source"]
        self.assertEqual({"healthy.rar", "previous.rar"}, entries.keys())
        self.assertNotIn("pending", entries["previous.rar"])
        self.assertEqual(before_healthy, (healthy.read_bytes(), healthy.stat().st_mtime_ns))
        self.assertEqual(before_previous, (previous.read_bytes(), previous.stat().st_mtime_ns))
        quarantine, = self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertEqual(b"first volume", (quarantine / "archives" / first.name).read_bytes())
        self.assertEqual(b"second volume", (quarantine / "archives" / second.name).read_bytes())
        manifest = json.loads((quarantine / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(before_state, manifest["state"])
        self.assertEqual(ArcTree.state_checksum(manifest), manifest["sha256"])
        self.assertEqual(self.state_path.read_bytes(), ArcTree.state_backup_path(self.state_path).read_bytes())
        generation = ArcTree.load_backup_state(self.state_path)["generation"]
        self.assertEqual(0, self.cleanup()[0])
        self.assertEqual(generation, ArcTree.load_backup_state(self.state_path)["generation"])

    def test_verified_previous_archive_is_preserved_while_extra_volumes_and_linked_work_are_quarantined(self):
        previous = self.archive("previous.rar", b"last successful")
        work = self.destination / ".arctree-work-linked"
        (work / "previous").mkdir(parents=True)
        (work / "previous" / "previous.rar").write_bytes(b"rollback copy")
        (work / "new.part1.rar").write_bytes(b"unfinished staged archive")
        self.record("previous.rar", verified=True, work={work.name: {"archive": "previous.rar"}})
        extra = self.archive("previous.part1.rar", b"uncommitted extra volume")
        code, report = self.preview()
        self.assertEqual(0, code)
        self.assertIn("[KEEP]", report)
        self.assertIn(str(work / "previous" / "previous.rar"), report)
        self.assertIn(str(extra), report)
        self.assertEqual(0, self.cleanup()[0])
        quarantine, = self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")
        self.assertEqual(b"last successful", previous.read_bytes())
        self.assertEqual(b"uncommitted extra volume", (quarantine / "archives" / extra.name).read_bytes())
        self.assertEqual(b"rollback copy", (quarantine / "work" / work.name / "previous" / "previous.rar").read_bytes())
        self.assertFalse(work.exists())
        self.assertNotIn("work_directories", ArcTree.load_backup_state(self.state_path)["sources"]["Source"][previous.name])

    def test_unknown_work_and_untracked_archives_are_left_untouched(self):
        untracked = self.archive("untracked.rar")
        work = self.destination / ".arctree-work-old"
        (work / "previous").mkdir(parents=True)
        (work / "previous" / "old.rar").write_bytes(b"last good copy")
        before = directory_snapshot(self.destination)
        self.assertEqual(1, self.preview()[0])
        code, report = self.cleanup()
        self.assertEqual(1, code)
        self.assertIn("[LEAVE]", report)
        self.assertIn(str(work), report)
        self.assertEqual(b"archive", untracked.read_bytes())
        self.assertFalse(self.state_path.exists())
        # Acquiring the shared lock changes only the destination directory timestamp.
        after = directory_snapshot(self.destination)
        before.pop(".")
        after.pop(".")
        self.assertEqual(before, after)

    def test_completed_archive_with_leftover_work_keeps_archive_and_cleans_only_the_association(self):
        archive = self.archive("completed.zip")
        work = self.destination / ".arctree-work-completed"
        work.mkdir()
        (work / "recovery.zip").write_bytes(b"recovery")
        self.record(archive.name, verified=True, pending=False, work={work.name: {"archive": archive.name}})
        self.assertEqual(0, self.cleanup()[0])
        self.assertEqual(b"archive", archive.read_bytes())
        self.assertFalse(work.exists())
        entry = ArcTree.load_backup_state(self.state_path)["sources"]["Source"][archive.name]
        self.assertNotIn("work_directories", entry)
        self.assertNotIn("pending", entry)

    def test_foreign_lock_and_unrecoverable_state_prevent_cleanup(self):
        archive = self.archive("unfinished.rar")
        self.record(archive.name)
        lock = self.destination / ".arctree-state.lock"
        lock.write_text("other process", encoding="utf-8")
        before = directory_snapshot(self.destination)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                self.cleanup(dry_run=dry_run)
            self.assertEqual(108, raised.exception.code)
        self.assertEqual(before, directory_snapshot(self.destination))
        lock.unlink()
        for path in (self.state_path, ArcTree.state_backup_path(self.state_path)):
            path.write_text("{corrupt", encoding="utf-8")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(b"archive", archive.read_bytes())
        self.assertFalse(lock.exists())
        self.assertEqual([], list(self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")))

    def test_stale_lock_error_explains_owner_reboot_and_the_recovery_command(self):
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text("pid=19376\n", encoding="utf-8")
        errors = StringIO()
        with patch("arctree.backup.process_is_running", return_value=False), redirect_stderr(errors), \
                self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        for detail in (str(lock), "PID=19376", "no longer running", "crash or reboot", "--force --dry-run"):
            self.assertIn(detail, errors.getvalue())
        self.assertEqual("pid=19376\n", lock.read_text(encoding="utf-8"))

    def test_force_preview_preserves_legacy_stale_lock_and_actual_cleanup_reclaims_it(self):
        self.record("missing.rar")
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text("pid=19376\n", encoding="utf-8")
        with patch("arctree.backup.process_is_running", return_value=False):
            code, report = self.preview(force=True)
            self.assertEqual(0, code)
            self.assertIn("[UNLOCK] Would reclaim", report)
            self.assertEqual(0, self.cleanup(force=True)[0])
        self.assertFalse(lock.exists())
        self.assertEqual({}, ArcTree.load_backup_state(self.state_path)["sources"]["Source"])

    def test_force_never_overrides_a_running_owner_or_modifies_its_lock(self):
        self.record("missing.rar")
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text(f"pid={ArcTree.os.getpid()}\nhost={ArcTree.socket.gethostname()}\n", encoding="utf-8")
        before = directory_snapshot(self.destination)
        for dry_run in (True, False):
            errors = StringIO()
            with self.subTest(dry_run=dry_run), redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
                self.cleanup(force=True, dry_run=dry_run)
            self.assertEqual(108, raised.exception.code)
            self.assertIn("Owner process is still running", errors.getvalue())
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_force_preserves_unverifiable_or_remote_owners(self):
        lock = self.destination / ArcTree.LOCK_FILENAME
        remote_host = ArcTree.socket.gethostname() + "-another-host"
        for contents in ("", "owner unknown", "pid=0\n", f"pid=19376\nhost={remote_host}\n", "pid=19376\n"):
            lock.write_text(contents, encoding="utf-8")
            before = directory_snapshot(self.destination)
            with self.subTest(contents=contents), patch("arctree.backup.process_is_running", side_effect=PermissionError("access denied")), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                self.cleanup(force=True)
            self.assertEqual(108, raised.exception.code)
            self.assertEqual(before, directory_snapshot(self.destination))

    def test_force_rechecks_the_owner_after_acquiring_the_operating_system_guard(self):
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text("pid=19376\n", encoding="utf-8")
        before = directory_snapshot(self.destination)
        with patch("arctree.backup.process_is_running", side_effect=[False, True]), \
                redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup(force=True)
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_force_cannot_take_a_stale_lock_already_held_by_another_recovery(self):
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text("pid=19376\n", encoding="utf-8")
        before = directory_snapshot(self.destination)
        errors = StringIO()
        with lock.open("r+", encoding="utf-8") as holder, ArcTree.exclusive_backup_lock(holder), \
                patch("arctree.backup.process_is_running", return_value=False), redirect_stderr(errors), \
                self.assertRaises(SystemExit) as raised:
            self.cleanup(force=True)
        self.assertEqual(108, raised.exception.code)
        self.assertIn("active operating-system lock", errors.getvalue())
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_force_does_not_bypass_state_integrity_checks(self):
        archive = self.archive("unfinished.rar")
        self.record(archive.name)
        for path in (self.state_path, ArcTree.state_backup_path(self.state_path)):
            path.write_text("{corrupt", encoding="utf-8")
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text("pid=19376\n", encoding="utf-8")
        with patch("arctree.backup.process_is_running", return_value=False), redirect_stderr(StringIO()), \
                self.assertRaises(SystemExit) as raised:
            self.cleanup(force=True)
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(b"archive", archive.read_bytes())
        self.assertEqual([], list(self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")))
        self.assertFalse(lock.exists())

    def test_process_probe_detects_live_and_exited_processes_without_signalling_them(self):
        self.assertTrue(ArcTree.process_is_running(ArcTree.os.getpid()))
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            child.wait()
            self.assertFalse(ArcTree.process_is_running(child.pid))

    def test_conflicting_ownership_never_moves_archives_or_changes_records(self):
        archive = self.archive("shared.rar")
        self.record(archive.name, scope="First")
        self.record(archive.name, verified=True, pending=False, scope="Second")
        original = self.state_path.read_bytes()
        code, report = self.cleanup()
        self.assertEqual(1, code)
        self.assertIn("Conflicting ownership", report)
        self.assertEqual(original, self.state_path.read_bytes())
        self.assertEqual(b"archive", archive.read_bytes())

    def test_failed_move_preserves_the_pending_record_and_all_volumes_for_retry(self):
        first = self.archive("split.part1.rar", b"one")
        second = self.archive("split.part2.rar", b"two")
        self.record("split.rar")
        original = self.state_path.read_bytes()
        real_rename = Path.rename

        def fail_second(path, target):
            if path == second:
                raise PermissionError("volume locked")
            return real_rename(path, target)

        with patch.object(Path, "rename", fail_second), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(original, self.state_path.read_bytes())
        quarantine, = self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")
        self.assertEqual(b"one", (quarantine / "archives" / first.name).read_bytes())
        self.assertEqual(b"two", second.read_bytes())
        self.assertEqual(0, self.cleanup()[0])
        self.assertNotIn("split.rar", ArcTree.load_backup_state(self.state_path)["sources"]["Source"])
        self.assertEqual(b"one", (quarantine / "archives" / first.name).read_bytes())
        self.assertEqual(2, len(list(self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*"))))

    def test_failed_state_save_keeps_quarantined_files_and_allows_forgetting_the_missing_record(self):
        archive = self.archive("unfinished.rar")
        self.record(archive.name)
        with patch("arctree.backup.save_backup_state", side_effect=OSError("state locked")), \
                redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        self.assertTrue(ArcTree.load_backup_state(self.state_path)["sources"]["Source"][archive.name]["pending"])
        quarantine, = self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")
        self.assertEqual(b"archive", (quarantine / "archives" / archive.name).read_bytes())
        self.assertEqual(0, self.cleanup()[0])
        self.assertEqual({}, ArcTree.load_backup_state(self.state_path)["sources"]["Source"])

    def test_linked_work_directory_is_rejected_before_files_can_be_moved(self):
        import stat
        import os
        archive = self.archive("unfinished.rar")
        work = self.destination / ".arctree-work-linked"
        work.mkdir()
        self.record(archive.name, work={work.name: {"archive": archive.name}})
        real_lstat = Path.lstat

        def linked(path, *args, **kwargs):
            if path == work:
                return os.stat_result((stat.S_IFLNK | 0o777, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            return real_lstat(path, *args, **kwargs)

        with patch.object(Path, "lstat", linked), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(b"archive", archive.read_bytes())
        self.assertTrue(work.exists())
        self.assertEqual([], list(self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*")))

    def test_damaged_primary_is_repaired_only_by_real_cleanup_before_clearing_pending(self):
        archive = self.archive("previous.rar")
        self.record(archive.name, verified=True)
        self.state_path.write_text("{corrupt", encoding="utf-8")
        code, report = self.preview()
        self.assertEqual(0, code)
        self.assertIn("[REPAIR_STATE]", report)
        self.assertIn("[STATE_RECOVERED]", report)
        self.assertEqual(0, self.cleanup()[0])
        self.assertEqual((), ArcTree.read_backup_state(self.state_path).issues)
        self.assertNotIn("pending", ArcTree.load_backup_state(self.state_path)["sources"]["Source"][archive.name])

    def test_archive_changes_after_planning_prevent_moves_and_state_changes(self):
        archive = self.archive("unfinished.rar")
        self.record(archive.name)
        original_state = self.state_path.read_bytes()
        real_plan = ArcTree.plan_archive_cleanup

        def change_archive(*args):
            plan = real_plan(*args)
            archive.write_bytes(b"changed during planning")
            return plan

        with patch("arctree.backup.plan_archive_cleanup", change_archive), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.cleanup()
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(b"changed during planning", archive.read_bytes())
        self.assertEqual(original_state, self.state_path.read_bytes())


class StoreOnlyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "Source"
        self.destination = self.root / "Backup"
        self.source.mkdir()
        self.destination.mkdir()
        (self.source / "data.jpg").write_text("data", encoding="utf-8")

    def run_main(self, *options: str, source_specification: str | None = None):
        def archive(command, **kwargs):
            Path(command[-2]).write_text("archive", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0)

        stderr = StringIO()
        stdout = StringIO()
        with (
            patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)),
            patch("arctree.backup.run_archiver", side_effect=archive) as launch,
            redirect_stderr(stderr),
            redirect_stdout(stdout),
        ):
            result = ArcTree.main(["backup",
                source_specification or str(self.source), str(self.destination), *options,
            ])
        return result, [call.args[0] for call in launch.call_args_list], stderr.getvalue(), stdout.getvalue()

    def test_rar_passes_list_as_one_argument_for_both_cli_spellings(self) -> None:
        for option in ("--store-only", "-store-only"):
            for file_types in ("jpg;mov;mp3;mp4;rar;zip;7z", "*.jpg;*.mp4;*.zip"):
                with self.subTest(option=option, file_types=file_types):
                    result, commands, stderr, stdout = self.run_main(option, file_types)
                    self.assertEqual(0, result)
                    self.assertEqual("", stderr)
                    self.assertEqual(1, len(commands))
                    self.assertEqual("-ms" + file_types, commands[0][-3])
                    self.assertIn("-m3", commands[0])
                    self.assertIn("-ms" + file_types, stdout)

    def test_unsupported_archiver_warns_once_for_multiple_sources(self) -> None:
        other = self.root / "Other"
        other.mkdir()
        (other / "data.txt").touch()
        sources = self.root / "sources.lst"
        sources.write_text(f"{self.source}\n{other}\n", encoding="utf-8")
        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        for archiver in ("zip", "7z"):
            with self.subTest(archiver=archiver):
                result, commands, stderr, _ = self.run_main(
                    "--archiver", archiver, "--store-only", "jpg;zip",
                    source_specification=f"@{sources}",
                )
                self.assertEqual(0, result)
                self.assertEqual(2, len(commands))
                self.assertEqual(1, stderr.count("Warning:"))
                self.assertIn(f'archiver "{archiver}"', stderr)
                self.assertIn("option ignored", stderr)
                for command in commands:
                    self.assertEqual(list(configs[archiver].recursive_arguments), command[1:-2])

    def test_no_option_keeps_existing_command_and_silence(self) -> None:
        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        for archiver in configs:
            if configs[archiver].backend != "command":
                continue
            with self.subTest(archiver=archiver):
                result, commands, stderr, _ = self.run_main("--archiver", archiver)
                self.assertEqual(0, result)
                self.assertEqual("", stderr)
                self.assertEqual(list(configs[archiver].recursive_arguments), commands[0][1:-2])

    def test_empty_list_is_rejected_before_archiving(self) -> None:
        for file_types in ("", "  "):
            with self.subTest(file_types=file_types), patch("arctree.backup.run_backup") as backup:
                with self.assertRaises(SystemExit) as raised, redirect_stderr(StringIO()):
                    self.run_main("--store-only", file_types)
                self.assertEqual(ArcTree.ExitCode.INVALID_ARGUMENTS, raised.exception.code)
                backup.assert_not_called()

    def test_custom_prefix_from_configuration(self) -> None:
        config = json.loads(json.dumps(ArcTree.DEFAULT_CONFIG))
        custom = config["archivers"]["rar"]
        custom["store_only"] = "--store="
        config["archivers"] = {"custom": custom}
        config_path = self.root / "custom.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result, commands, stderr, _ = self.run_main(
            "--config", str(config_path), "--archiver", "custom",
            "--store-only", "*.jpg *.zip",
        )
        self.assertEqual(0, result)
        self.assertEqual("", stderr)
        self.assertEqual("--store=*.jpg *.zip", commands[0][-3])

    def test_incremental_list_changes_rebuild_and_repeats_skip(self) -> None:
        for file_types in (None, "jpg;zip", "mp4;rar", None):
            options = ["--incremental"]
            if file_types is not None:
                options.extend(("--store-only", file_types))
            with self.subTest(file_types=file_types):
                result, commands, stderr, stdout = self.run_main(*options)
                self.assertEqual(0, result)
                self.assertEqual("", stderr)
                self.assertEqual(1, len(commands))
                self.assertIn("Rebuild:", stdout)
                if file_types is not None:
                    self.assertEqual("-ms" + file_types, commands[0][-3])
                result, commands, _, _ = self.run_main(*options)
                self.assertEqual(0, result)
                self.assertEqual([], commands)

    def test_incremental_unsupported_list_does_not_force_rebuild(self) -> None:
        self.assertEqual(0, self.run_main("--archiver", "7z", "--incremental")[0])
        result, commands, stderr, _ = self.run_main(
            "--archiver", "7z", "--incremental", "--store-only", "jpg;zip",
        )
        self.assertEqual(0, result)
        self.assertEqual([], commands)
        self.assertIn("Warning:", stderr)


class EncryptionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "Source"
        self.destination = self.root / "Backup"
        self.source.mkdir()
        self.destination.mkdir()
        self.data = self.source / "data.txt"
        self.data.write_text("first", encoding="utf-8")
        self.password = " Public test passphrase! "
        self.password_file = self.root / "password.txt"
        self.password_file.write_text(self.password + "\n", encoding="utf-8-sig")
        self.commands = []
        self.check_return_code = 0
        self.create_return_code = 0
        self.archive = self.destination / "Source.rar"

    def fake_run(self, command, *, cwd, password_input=None, quiet=False):
        self.assertNotIn(self.password, " ".join(command))
        self.commands.append((list(command), password_input, quiet))
        if quiet:
            self.assertTrue(Path(command[-1]).is_file())
            return subprocess.CompletedProcess(command, self.check_return_code)
        if self.create_return_code == 0:
            Path(command[-2]).write_bytes(self.data.read_bytes())
        return subprocess.CompletedProcess(command, self.create_return_code)

    def backup(self, *options, encrypted=True, archiver="rar"):
        arguments = ["backup", str(self.source), str(self.destination), "--archiver", archiver, *options]
        if encrypted:
            arguments += ["--password-file", str(self.password_file)]
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), \
                patch("arctree.backup.resolve_archiver", return_value=Path(sys.executable)), \
                patch("arctree.backup.run_archiver", side_effect=self.fake_run):
            result = ArcTree.main(arguments)
        return result, output.getvalue()

    def test_password_is_only_sent_through_stdin_and_state_keeps_the_existing_schema(self):
        result, output = self.backup()
        self.assertEqual(0, result)
        self.assertEqual(2, len(self.commands))
        self.assertIn("-hp", self.commands[0][0])
        self.assertTrue(self.commands[1][2])
        self.assertTrue(all(data == (self.password + "\n").encode() for _, data, _ in self.commands))
        state = ArcTree.load_backup_state(self.destination / ArcTree.STATE_FILENAME)
        self.assertEqual(2, state["version"])
        entry = next(iter(next(iter(state["sources"].values())).values()))
        self.assertEqual({"archive", "files", "settings", "artifacts", "work_directories"}, set(entry))
        self.assertTrue(entry["settings"].startswith(ArcTree.ENCRYPTED_SETTINGS_PREFIX))
        self.assertEqual("Source.rar", entry["archive"])
        self.assertNotIn(self.password, repr(ArcTree.configure_encryption(
            ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"], self.password_file)[1]))
        self.assertNotIn(self.password, output)
        for path in self.destination.iterdir():
            if path.suffix in (".Log", ".json", ".bak"):
                self.assertNotIn(self.password, path.read_text(encoding="utf-8"))

    def test_literal_password_is_redacted_before_formatting_logs_state_and_dry_run(self):
        self.password = ' Demo="private-token" '
        for options in (("--password", self.password), ("--password=" + self.password,)):
            with self.subTest(joined=len(options) == 1):
                code, output = self.backup(*options, encrypted=False)
                self.assertEqual(0, code)
                self.assertIn("[hidden]", output)
                self.assertNotIn("private-token", output)
                self.assertTrue(self.commands)
                for command, password_input, _ in self.commands:
                    self.assertNotIn("private-token", repr(command))
                    self.assertEqual((self.password + "\n").encode(), password_input)
                self.commands.clear()
                logs = list(self.destination.glob("*.Log"))
                self.assertTrue(logs)
                for path in logs:
                    self.assertIn("[hidden]", path.read_text(encoding="utf-8"))
                before = directory_snapshot(self.destination)
                self.assertNotIn("private-token", repr(before))
                code, output = self.backup(*options, "--dry-run", encrypted=False)
                self.assertEqual(0, code)
                self.assertNotIn("private-token", output)
                self.assertEqual([], self.commands)
                self.assertEqual(before, directory_snapshot(self.destination))

    def test_one_hidden_prompt_per_source_list_and_file_password_can_resume(self):
        other = self.root / "Other"
        other.mkdir()
        (other / "file.txt").write_text("test", encoding="utf-8")
        sources = self.root / "sources.lst"
        sources.write_text(f"{self.source}\n{other}\n", encoding="utf-8")
        with patch.object(self, "source", "@" + str(sources)), \
                patch.object(ArcTree.archive_common, "_interactive_stdin", return_value=True), \
                patch("getpass.getpass", return_value=self.password) as prompt:
            code, output = self.backup("--password", encrypted=False)
            self.assertEqual(0, code)
            prompt.assert_called_once_with("Backup password: ")
            self.assertNotIn(self.password, output)
        self.assertEqual(2, len(ArcTree.load_backup_state(self.destination / ArcTree.STATE_FILENAME)["sources"]))
        self.assertIn("Unchanged:", self.backup()[1])

    def test_password_conflicts_empty_and_noninteractive_input_fail_before_writes(self):
        before = directory_snapshot(self.destination)
        with open(os.devnull) as null, patch.object(sys, "stdin", null), patch("getpass.getpass") as prompt:
            for options, expected in (
                (("--password", "--password-file", str(self.password_file)), 2),
                (("--password", "private-token", "--no-encryption", "--rebuild"), 2),
                (("--password", "--password=private-token"), 2),
                (("--password", "--export-config", str(self.destination / "bad.json")), 101),
                (("--password=",), 101),
                (("--password",), 101),
            ):
                with self.subTest(options=options), self.assertRaises(SystemExit) as error:
                    self.backup(*options, encrypted=False)
                self.assertEqual(expected, error.exception.code)
            prompt.assert_not_called()
        self.assertEqual([], self.commands)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_repeat_checks_headers_and_skips_but_wrong_password_requires_explicit_rebuild(self):
        self.backup()
        self.commands.clear()
        previous = directory_snapshot(self.destination)
        self.assertEqual(0, self.backup()[0])
        self.assertEqual(1, len(self.commands))
        self.assertEqual("lb", self.commands[0][0][1])
        self.commands.clear()
        self.check_return_code = 11
        with self.assertRaises(SystemExit) as raised:
            self.backup()
        self.assertEqual(108, raised.exception.code)
        self.assertEqual(previous[self.archive.name], directory_snapshot(self.destination)[self.archive.name])
        self.check_return_code = 0
        self.password_file.write_text("Replacement public password", encoding="utf-8")
        self.commands.clear()
        self.assertEqual(0, self.backup("--rebuild")[0])
        self.assertEqual(2, len(self.commands))
        self.assertTrue(all(data == b"Replacement public password\n" for _, data, _ in self.commands))

    def test_missing_password_never_removes_protection_even_for_empty_sources(self):
        self.backup()
        self.data.unlink()
        previous = directory_snapshot(self.destination)
        for options in (("--incremental",), ("--rebuild",), ("--incremental", "--dry-run")):
            with self.subTest(options=options), self.assertRaises(SystemExit) as raised:
                self.backup(*options, encrypted=False)
            self.assertEqual(101, raised.exception.code)
            self.assertEqual(previous, directory_snapshot(self.destination))

    def test_all_sources_are_checked_before_an_unencrypted_source_can_be_written(self):
        self.backup()
        other = self.root / "Other"
        other.mkdir()
        (other / "data.txt").write_text("new unencrypted source")
        sources = self.root / "sources.lst"
        sources.write_text(str(other) + "\n" + str(self.source), encoding="utf-8")
        previous = directory_snapshot(self.destination)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), \
                patch("arctree.backup.resolve_archiver") as resolve, self.assertRaises(SystemExit) as raised:
            ArcTree.main(["backup", "@" + str(sources), str(self.destination), "--incremental"])
        self.assertEqual(101, raised.exception.code)
        resolve.assert_not_called()
        self.assertEqual(previous, directory_snapshot(self.destination))

    def test_enabling_and_explicitly_disabling_encryption_rebuild_the_whole_archive(self):
        self.assertEqual(0, self.backup("--incremental", encrypted=False)[0])
        self.commands.clear()
        self.assertEqual(0, self.backup()[0])
        self.assertEqual(2, len(self.commands))
        self.commands.clear()
        self.assertEqual(0, self.backup("--no-encryption", "--rebuild", encrypted=False)[0])
        self.assertEqual(1, len(self.commands))
        self.assertIsNone(self.commands[0][1])
        self.assertNotIn("-hp", self.commands[0][0])
        state = ArcTree.load_backup_state(self.destination / ArcTree.STATE_FILENAME)
        entry = next(iter(next(iter(state["sources"].values())).values()))
        self.assertFalse(entry["settings"].startswith(ArcTree.ENCRYPTED_SETTINGS_PREFIX))

    def test_changed_encrypted_archives_are_built_fresh_instead_of_updating_a_copy(self):
        self.backup()
        self.data.write_text("a longer changed file", encoding="utf-8")
        original_run = self.fake_run

        def require_fresh_archive(command, **options):
            if not options.get("quiet"):
                self.assertFalse(Path(command[-2]).exists())
            return original_run(command, **options)

        with patch.object(self, "fake_run", side_effect=require_fresh_archive):
            self.assertEqual(0, self.backup()[0])

    def test_failed_archive_check_preserves_previous_archive_and_persists_encryption_intent(self):
        self.backup("--incremental", encrypted=False)
        previous = self.archive.read_bytes()
        self.data.write_text("changed data", encoding="utf-8")
        self.check_return_code = 2
        result, _ = self.backup()
        self.assertEqual(108, result)
        self.assertEqual(previous, self.archive.read_bytes())
        with self.assertRaises(SystemExit) as raised:
            self.backup("--incremental", encrypted=False)
        self.assertEqual(101, raised.exception.code)
        self.check_return_code = 0
        self.assertEqual(0, self.backup()[0])
        self.assertEqual(self.data.read_bytes(), self.archive.read_bytes())

    def test_preview_checks_policy_without_processes_or_any_writes(self):
        before = directory_snapshot(self.destination)
        result, output = self.backup("--dry-run")
        self.assertEqual(0, result)
        self.assertIn("CREATE", output)
        self.assertEqual([], self.commands)
        self.assertEqual(before, directory_snapshot(self.destination))
        self.backup()
        before = directory_snapshot(self.destination)
        self.commands.clear()
        self.assertEqual(0, self.backup("--dry-run")[0])
        self.assertEqual([], self.commands)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_unsupported_backend_fips_and_invalid_passwords_fail_before_writes(self):
        before = directory_snapshot(self.destination)
        for archiver, options in (("tar.zst", ()), ("rar", ("--fips",))):
            with self.subTest(archiver=archiver), self.assertRaises(SystemExit) as raised:
                self.backup(*options, archiver=archiver)
            self.assertEqual(101, raised.exception.code)
        for value in (b"short", b"one password\nsecond password\n", b"a" * 128, b"abc\0defghi", b"\xff" * 9,
                      ("\U0001f600" * 64).encode("utf-8")):
            self.password_file.write_bytes(value)
            with self.subTest(value=value), self.assertRaises(SystemExit) as raised:
                self.backup()
            self.assertEqual(101, raised.exception.code)
        self.assertEqual([], self.commands)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_decryption_fips_and_export_require_explicit_compatible_options(self):
        before = directory_snapshot(self.destination)
        for options, encrypted in ((("--no-encryption",), False), (("--fips",), False),
                                   (("--export-config", str(self.root / "export.json")), True)):
            with self.subTest(options=options), self.assertRaises(SystemExit) as raised:
                self.backup(*options, encrypted=encrypted)
            self.assertEqual(101, raised.exception.code)
        self.assertEqual([], self.commands)
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_managed_options_apply_to_exact_lists_and_never_include_the_secret(self):
        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        for name, required in (("rar", {"-hp"}), ("7z", {"-p", "-mhe=on"}),
                               ("zip", {"-passphrase", "-cryptalgorithm=AES,256", "-cd=encrypt", "-FIPSMode=enabled"})):
            with self.subTest(name=name):
                config, encryption = ArcTree.configure_encryption(configs[name], self.password_file, fips=name == "zip")
                self.assertTrue(required.issubset(config.arguments))
                self.assertTrue(required.issubset(config.recursive_arguments))
                if name == "7z":
                    self.assertEqual(1, config.arguments.count("-t7z"))
                    self.assertEqual(1, config.arguments.count("-sccUTF-8"))
                    self.assertEqual(1, config.recursive_arguments.count("-sccUTF-8"))
                self.assertEqual((self.password + "\n").encode(), encryption.password_input)
                with self.assertRaises(ArcTree.ArcTreeError) as raised:
                    ArcTree.configure_encryption(replace(configs[name], arguments=("-p" + self.password,)
                        if name != "zip" else ("-passphrase=" + self.password,)), self.password_file)
                self.assertNotIn(self.password, str(raised.exception))

    def test_custom_profiles_cannot_downgrade_the_encrypted_format(self):
        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        for name, old, required in (("rar", "-ma4", "-ma5"), ("7z", "-tzip", "-t7z")):
            with self.subTest(name=name):
                config, _ = ArcTree.configure_encryption(
                    replace(configs[name], arguments=(old,), recursive_arguments=(old,)), self.password_file)
                self.assertIn(required, config.arguments)
                self.assertIn(required, config.recursive_arguments)
                self.assertNotIn(old, config.arguments)
                with self.assertRaises(ArcTree.ArcTreeError):
                    ArcTree.configure_encryption(replace(configs[name], extension="other"), self.password_file)

    def test_password_file_cannot_be_archived_or_kept_beside_the_archives(self):
        config = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"]
        for parent in (self.source, self.destination):
            path = parent / "password.txt"
            path.write_text(self.password)
            with self.subTest(parent=parent), self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.configure_encryption(config, path, sources=[self.source], destination=self.destination)

    def test_secret_pipe_closes_and_the_child_returns_only_its_public_command(self):
        script = "import sys; assert sys.stdin.buffer.read() == b'public test password\\n'"
        command = [sys.executable, "-c", script]
        result = ArcTree.run_archiver(command, cwd=self.root, password_input=b"public test password\n", quiet=True)
        self.assertEqual(0, result.returncode)
        self.assertEqual(command, result.args)

    @unittest.skipUnless(sys.platform == "win32", "Windows archiver commands")
    def test_real_archivers_restore_split_encrypted_archives_and_reject_wrong_passwords(self):
        import shutil

        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        raw = json.loads(json.dumps(ArcTree.DEFAULT_CONFIG))
        raw["volume_size_bytes"] = 65536
        config_path = self.root / "small-volumes.json"
        config_path.write_text(json.dumps(raw), encoding="utf-8")
        payload = b"".join(hashlib.sha256(str(index).encode()).digest() for index in range(8192))
        self.data.write_bytes(payload)
        actual_run = ArcTree.run_archiver

        def quiet_run(command, **options):
            return actual_run(command, **{**options, "quiet": True})

        tested = 0
        for name in ("rar", "7z", "zip"):
            executable = shutil.which(configs[name].executable)
            if executable is None:
                continue
            tested += 1
            with self.subTest(archiver=name):
                destination = self.root / name
                destination.mkdir()
                arguments = ["backup", str(self.source), str(destination), "--archiver", name,
                             "--config", str(config_path), "--password-file", str(self.password_file)]
                with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=quiet_run):
                    self.assertEqual(0, ArcTree.main(arguments))
                    self.assertEqual(0, ArcTree.main(arguments))
                archive = destination / ("Source." + configs[name].extension)
                artifacts = ArcTree.find_archive_artifacts(archive)
                self.assertGreater(len(artifacts), 1)
                checked_state = ArcTree.load_backup_state(destination / ArcTree.STATE_FILENAME)
                self.password_file.write_text("An incorrect public password", encoding="utf-8")
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()), \
                        patch("arctree.backup.run_archiver", side_effect=quiet_run), self.assertRaises(SystemExit) as raised:
                    ArcTree.main(arguments)
                self.assertEqual(108, raised.exception.code)
                self.assertEqual(checked_state, ArcTree.load_backup_state(destination / ArcTree.STATE_FILENAME))
                self.password_file.write_text(self.password + "\n", encoding="utf-8")
                restored = self.root / (name + "-restored")
                restored.mkdir()
                first = archive if archive.exists() else artifacts[0]
                options = ["-extract", "-passphrase", "-directories"] if name == "zip" else \
                    ["x", "-p"] if name == "rar" else ["x", "-sccUTF-8"]
                result = subprocess.run([executable, *options, str(first)], cwd=restored,
                                        input=(self.password + "\n").encode(), capture_output=True, timeout=30)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertEqual(payload, (restored / "Source" / "data.txt").read_bytes())
        if not tested:
            self.skipTest("No supported archiver installed")


class CommandLineTests(unittest.TestCase):
    def test_windows_length_counts_quoting_escapes_and_surrogate_pairs(self):
        self.assertEqual(19, ArcTree.windows_command_length(["tool", "a b", 'a"b', "\U0001f600"]))

    def test_windows_limit_includes_the_final_nul_and_prevents_process_creation(self):
        with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system, patch("arctree.backup.subprocess.Popen") as launch:
            operating_system.name = "nt"
            ArcTree.validate_command_length(["x" * 32766])
            for argument, length in (("x" * 32767, 32768), ("\U0001f600" * 16384, 32769)):
                with self.subTest(length=length), self.assertRaises(ArcTree.ArcTreeError) as raised:
                    ArcTree.run_archiver([argument], cwd=Path.cwd())
                self.assertEqual(107, raised.exception.return_code)
                self.assertIn(str(length), str(raised.exception))
                self.assertIn("32767", str(raised.exception))
            launch.assert_not_called()

    def test_legacy_commands_keep_short_explicit_arguments_but_reject_oversized_input(self):
        archiver = ArcTree.ArchiverConfig("custom", "tool", "arc", ("update",), "*", None, {})
        job = ArcTree.ArchiveJob(Path.cwd(), Path("test.arc"), "*", (".\\one.txt",))
        with patch("arctree.backup.create_work_directory") as create, patch("arctree.backup.os", wraps=ArcTree.os) as operating_system:
            operating_system.name = "nt"
            with ArcTree.prepared_command(Path("tool"), archiver, job) as command:
                self.assertEqual(["tool", "update", "test.arc", ".\\one.txt"], command)
            job = replace(job, file_specs=tuple(f".\\long file {index:05d}.txt" for index in range(2000)))
            with self.assertRaisesRegex(ArcTree.ArcTreeError, "recursive_arguments"):
                with ArcTree.prepared_command(Path("tool"), archiver, job):
                    self.fail("Oversized command was accepted")
            create.assert_not_called()


class GroupingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "Source"
        self.destination = self.root / "Backup"
        self.source.mkdir()
        self.destination.mkdir()
        self.archiver = ArcTree.ArchiverConfig(
            "fake", sys.executable, "arc", ("normal",), "*", None, {},
            store_only="-ms", recursive_arguments=("tree",),
        )

    def write(self, relative: str, data: str = "x") -> Path:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
        return path

    def jobs(self, size: int, depth: int = 0, rules=()):
        return [job for job, _ in ArcTree.iter_archive_jobs(
            self.source, self.destination, self.archiver, use_slash=False,
            ignore_rules=rules, group_size=size, group_depth=depth,
        ) if job is not None]

    def fake_run(self, command, *, cwd):
        archive_index = next(index for index, value in enumerate(command) if value.endswith(".arc"))
        archive = Path(command[archive_index])
        data = json.loads(archive.read_text(encoding="utf-8")) if archive.exists() else {}
        specs = command[archive_index + 1:]
        if specs[0].startswith("@"):
            specs = Path(specs[0][1:]).read_text(encoding="utf-8-sig").splitlines()
        for spec in specs:
            for path in Path(cwd).glob(spec):
                if path.is_file():
                    data[path.relative_to(cwd).as_posix()] = path.read_text(encoding="utf-8")
        archive.write_text(json.dumps(data), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    def backup(self, **options):
        with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=self.fake_run):
            return ArcTree.run_incremental_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"], **options,
            )

    def test_depth_and_size_boundaries_choose_disjoint_highest_subtrees(self) -> None:
        self.write("one/two/three/direct.txt")
        leaf = self.write("one/two/three/four/leaf/data.txt", "x" * 100)
        exact = self.jobs(100, 3)
        self.assertFalse(any(job.recursive for job in exact))
        grouped = self.jobs(101, 3)
        self.assertEqual(2, len(grouped))
        self.assertFalse(grouped[0].recursive)
        self.assertEqual(self.source / "one/two/three/four", grouped[1].directory)
        self.assertTrue(grouped[1].recursive)
        self.assertEqual((ArcTree.relative_file_spec(self.source.parent, leaf.parent, leaf.name),), grouped[1].file_specs)
        self.assertEqual({"leaf/data.txt"}, ArcTree.file_snapshot(
            grouped[1], self.archiver, (), self.source, hashes=True).keys())

    def test_excluded_and_unmatched_files_do_not_inflate_group_size_or_enter_archive(self) -> None:
        self.write("Small/keep.txt")
        self.write("Small/Child/keep.txt")
        self.write("Small/Child/drop.tmp", "x" * 100)
        self.write("Small/cache/secret.txt", "x" * 100)
        self.write("Small/.tmp.driveupload/secret.txt", "x" * 100)
        self.write("Small/Junk/thumbs.db", "x" * 100)
        rules_path = self.root / "rules.ignore"
        rules_path.write_text("cache/\n*.tmp\n", encoding="utf-8")
        rules = ArcTree.load_ignore_rules(rules_path)
        self.archiver = replace(self.archiver, file_mask="*.txt")
        jobs = self.jobs(3, rules=rules)
        self.assertEqual(1, len(jobs))
        self.assertTrue(jobs[0].recursive)
        self.assertEqual({"keep.txt", "Child/keep.txt"}, ArcTree.file_snapshot(
            jobs[0], self.archiver, rules, self.source, hashes=False).keys())
        self.assertEqual(0, self.backup(group_size=3, ignore_rules=rules))
        data = json.loads((self.destination / "[Source][Small].arc").read_text())
        self.assertEqual({"Source/Small/keep.txt", "Source/Small/Child/keep.txt"}, data.keys())

    def test_zero_byte_files_can_group_under_an_empty_parent(self) -> None:
        self.write("EmptyParent/Child/zero.txt", "")
        jobs = self.jobs(1)
        self.assertEqual(1, len(jobs))
        self.assertEqual(self.source / "EmptyParent", jobs[0].directory)
        self.assertTrue(jobs[0].recursive)

    def test_incremental_ordinary_files_track_the_effective_list_arguments(self) -> None:
        self.write("Small/keep.txt")
        with patch.object(self, "fake_run", wraps=self.fake_run) as launch:
            self.assertEqual(0, self.backup())
            self.assertEqual(1, launch.call_count)
            launch.reset_mock()
            self.archiver = replace(self.archiver, arguments=("unused mask arguments",))
            self.assertEqual(0, self.backup())
            launch.assert_not_called()
            self.archiver = replace(self.archiver, recursive_arguments=("tree", "changed option"))
            self.assertEqual(0, self.backup())
            self.assertEqual(1, launch.call_count)
            launch.reset_mock()
            self.assertEqual(0, self.backup())
            launch.assert_not_called()

    def test_compression_profiles_skip_unchanged_archives_and_apply_on_updates(self):
        self.write("Small/keep.txt")
        profiles = {
            "rar": {"-m3": "-m5", "-md32m": "-md128m"},
            "zip": {"-level=5": "-level=9"},
            "7z": {"-mx5": "-mx9", "-md=32m": "-md=256m", "-mfb=32": "-mfb=64",
                   "-ms=8g": "-ms=16g", "-mmt=on": "-mmt=2"},
        }
        for name, normal in ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH).items():
            if normal.backend != "command":
                continue
            normal = replace(normal, extension="arc")
            changes = profiles[name]
            normal_flag = next(iter(changes))
            for grouped in (False, True):
                with self.subTest(archiver=name, grouped=grouped):
                    self.destination = self.root / f"{name}-{grouped}"
                    self.destination.mkdir()
                    self.archiver = replace(normal,
                        arguments=tuple(changes.get(arg, arg) for arg in normal.arguments),
                        recursive_arguments=tuple(changes.get(arg, arg) for arg in normal.recursive_arguments))
                    options = {"group_size": 1000} if grouped else {}
                    self.assertEqual(0, self.backup(**options))
                    archive = self.destination / "[Source][Small].arc"
                    original = (archive.read_bytes(), archive.stat().st_mtime_ns)
                    state = (self.destination / ArcTree.STATE_FILENAME).read_bytes()
                    self.archiver = normal
                    before = directory_snapshot(self.destination)
                    with patch.object(self, "fake_run", wraps=self.fake_run) as launch:
                        self.assertEqual(0, self.backup(dry_run=True, **options))
                        self.assertEqual(before, directory_snapshot(self.destination))
                        self.assertEqual(0, self.backup(**options))
                        launch.assert_not_called()
                    self.assertEqual(original, (archive.read_bytes(), archive.stat().st_mtime_ns))
                    self.assertEqual(state, (self.destination / ArcTree.STATE_FILENAME).read_bytes())
                    added = self.write("Small/added.txt", name)
                    native = self.fake_run

                    def update(command, *, cwd):
                        self.assertTrue(Path(command[-2]).exists(), "update must use a copy of the old archive")
                        self.assertIn(normal_flag, command)
                        return native(command, cwd=cwd)

                    with patch.object(self, "fake_run", side_effect=update) as launch:
                        self.assertEqual(0, self.backup(**options))
                        self.assertEqual(1, launch.call_count)
                    self.assertIn("Source/Small/added.txt", json.loads(archive.read_text()))
                    added.unlink()

    def test_removing_the_legacy_rar_stream_switch_keeps_unchanged_archives(self):
        self.write("Small/keep.txt")
        profile = replace(ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"], extension="arc")
        self.archiver = replace(profile, arguments=(*profile.arguments, "-os"),
                                recursive_arguments=(*profile.recursive_arguments, "-os"))
        self.assertEqual(0, self.backup())
        archive = self.destination / "[Source][Small].arc"
        previous = (archive.read_bytes(), archive.stat().st_mtime_ns)
        self.archiver = profile
        with patch.object(self, "fake_run", wraps=self.fake_run) as launch:
            self.assertEqual(0, self.backup())
            launch.assert_not_called()
        self.assertEqual(previous, (archive.read_bytes(), archive.stat().st_mtime_ns))

    def test_known_legacy_defaults_migrate_but_7z_masks_require_new_paths(self):
        self.write("Small/keep.txt")
        old_arguments = {
            "zip": ("-add=update", "-span=4294963200", "-max", "-deflate64",
                    "-silent=progress,banner", "-UTF8", "-path=current"),
            "rar": ("u", "-m5", "-v4294963200b"),
            "7z": ("u", "-v4294963200b", "-t7z", "-r-", "-mx9", "-x!*\\", "-scsUTF-8"),
        }
        configs = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)
        for name, store_only in (("zip", ""), ("rar", ""), ("rar", "-msjpg;zip"), ("7z", "")):
            normal = replace(configs[name], extension="arc")
            if store_only:
                normal = replace(normal, arguments=(*normal.arguments, store_only),
                                 recursive_arguments=(*normal.recursive_arguments, store_only))
            for grouped in (False, True):
                with self.subTest(archiver=name, grouped=grouped, store_only=store_only):
                    self.destination = self.root / f"legacy-{name}-{grouped}-{bool(store_only)}"
                    self.destination.mkdir()
                    listed = old_arguments[name]
                    if name == "rar":
                        listed += ("-r-", "-scfl")
                    elif name == "7z":
                        listed = tuple(arg for arg in listed if arg != "-x!*\\") + ("-spf",)
                    ordinary = old_arguments[name]
                    if store_only:
                        ordinary, listed = (*ordinary, store_only), (*listed, store_only)
                    self.archiver = replace(normal, arguments=ordinary, recursive_arguments=listed)
                    options = {"group_size": 1000} if grouped else {}
                    self.assertEqual(0, self.backup(**options))
                    settings = asdict(self.archiver)
                    settings.pop("store_only")
                    settings.pop("recursive_arguments")
                    for field in ("backend", "compression_level", "threads"):
                        settings.pop(field)
                    settings.update(executable_path=str(Path(sys.executable)),
                                    executable_mtime_ns=Path(sys.executable).stat().st_mtime_ns, hashes=False)
                    if grouped:
                        settings.update(arguments=listed, recursive=True)
                    state_path = self.destination / ArcTree.STATE_FILENAME
                    state = ArcTree.load_backup_state(state_path)
                    entry, = next(iter(state["sources"].values())).values()
                    entry["settings"] = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
                    ArcTree.save_backup_state(state_path, state)
                    self.archiver = normal
                    before = directory_snapshot(self.destination)
                    self.assertEqual(0, self.backup(dry_run=True, **options))
                    self.assertEqual(before, directory_snapshot(self.destination))
                    with patch.object(self, "fake_run", wraps=self.fake_run) as launch:
                        self.assertEqual(0, self.backup(**options))
                        self.assertEqual(int(name == "7z" and not grouped), launch.call_count)
                        launch.reset_mock()
                        self.assertEqual(0, self.backup(**options))
                        launch.assert_not_called()

    def test_large_unicode_file_list_stays_out_of_command_line_and_is_cleaned_on_failure(self) -> None:
        specs = tuple(f".\\Source\\Group\\\u0442\u0435\u0441\u0442 space {index:05d}.txt" for index in range(2000))
        self.assertGreater(ArcTree.windows_command_length(specs), ArcTree.WINDOWS_COMMAND_LINE_LIMIT)
        for archiver in ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH).values():
            if archiver.backend != "command":
                continue
            for recursive in (False, True):
                with self.subTest(archiver=archiver.name, recursive=recursive):
                    job = ArcTree.ArchiveJob(self.source, self.destination / "test.arc", "*", specs, recursive=recursive)
                    with self.assertRaisesRegex(RuntimeError, "archiver failure"):
                        with ArcTree.prepared_command(Path(sys.executable), archiver, job) as command:
                            self.assertLess(ArcTree.windows_command_length(command), 1000)
                            self.assertEqual(archiver.recursive_arguments, tuple(command[1:-2]))
                            file_list = Path(command[-1][1:])
                            self.assertTrue(file_list.read_bytes().startswith(specs[0].encode("utf-8")))
                            self.assertEqual(specs, tuple(file_list.read_text(encoding="utf-8").splitlines()))
                            self.assertFalse(file_list.is_relative_to(self.source))
                            raise RuntimeError("archiver failure")
                    self.assertFalse(file_list.parent.exists())

    def test_pkzip_exact_lists_include_nested_files_without_searching_excluded_descendants(self):
        import shutil
        import zipfile

        executable = shutil.which("PkZipC")
        if executable is None:
            self.skipTest("PKZIP is not installed")
        self.write("Small/keep.txt")
        self.write("Small/Child/deep.txt")
        self.write("Small/Child/keep.txt", "excluded file")
        self.write("Small/Ignored/keep.txt", "excluded subtree")
        archiver = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["zip"]
        for recursive in (False, True):
            with self.subTest(recursive=recursive):
                selected = ["Source/Small/keep.txt"]
                if recursive:
                    selected.append("Source/Small/Child/deep.txt")
                archive = self.destination / f"exact-{recursive}.zip"
                job = ArcTree.ArchiveJob(self.source / "Small", archive, "*.*",
                    tuple(".\\" + name.replace("/", "\\") for name in selected), recursive=recursive)
                with ArcTree.prepared_command(Path(executable), archiver, job) as command:
                    result = subprocess.run(command, cwd=self.source.parent, capture_output=True, timeout=30)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                with zipfile.ZipFile(archive) as zipped:
                    self.assertEqual(set(selected), set(zipped.namelist()))

    @unittest.skipUnless(sys.platform == "win32", "Windows archiver commands")
    def test_default_profiles_restore_selected_files_with_source_relative_paths(self):
        import shutil

        extractor = shutil.which("7z")
        if extractor is None:
            self.skipTest("7-Zip is not installed")
        self.write("Small/keep.txt", "keep\n" * 100)
        self.write("Small/данные без расширения", "Unicode data\n" * 100)
        self.write("Small/Child/deep.txt", "deep\n" * 100)
        self.write("Small/Child/keep.txt", "excluded file")
        self.write("Small/Ignored/keep.txt", "excluded subtree")
        immediate = {"Source/Small/keep.txt", "Source/Small/данные без расширения"}
        for archiver in ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH).values():
            if archiver.backend != "command":
                continue
            executable = shutil.which(archiver.executable)
            for mode in ("ordinary", "filtered", "group"):
                with self.subTest(archiver=archiver.name, mode=mode):
                    if executable is None:
                        self.skipTest(f"{archiver.executable} is not installed")
                    selected = ({"Source/Small/keep.txt"} if mode == "filtered" else immediate.copy())
                    if mode == "group":
                        selected.add("Source/Small/Child/deep.txt")
                    specs = tuple(".\\" + name.replace("/", "\\") for name in sorted(selected))
                    archive = self.destination / f"{archiver.name}-{mode}.{archiver.extension}"
                    if mode == "ordinary":
                        job = next(job for _, job, _ in ArcTree.iter_directory_jobs(
                            self.source, self.destination, archiver, use_slash=True,
                        ) if job is not None and job.directory == self.source / "Small")
                        job = replace(job, archive_path=archive)
                    else:
                        job = ArcTree.ArchiveJob(self.source / "Small", archive, archiver.file_mask,
                                                 specs, recursive=mode == "group")
                    with ArcTree.prepared_command(Path(executable), archiver, job) as command:
                        result = subprocess.run(command, cwd=self.source.parent, capture_output=True, timeout=30)
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    artifacts = ArcTree.find_archive_artifacts(archive)
                    self.assertTrue(artifacts)
                    restored = self.root / f"restored-{archiver.name}-{mode}"
                    result = subprocess.run(
                        [extractor, "x", "-y", f"-o{restored}", str(artifacts[0])],
                        capture_output=True, timeout=30,
                    )
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    files = {path.relative_to(restored).as_posix(): path.read_bytes()
                             for path in restored.rglob("*") if path.is_file()}
                    self.assertEqual({name: (self.source.parent / name).read_bytes() for name in selected}, files)

    @unittest.skipUnless(sys.platform == "win32", "Windows archiver commands")
    def test_7z_profiles_skip_unchanged_archives_and_handle_solid_and_volumes(self):
        import os
        import shutil

        executable = shutil.which("7z")
        if executable is None:
            self.skipTest("7-Zip is not installed")
        def backup(**options):
            with redirect_stdout(StringIO()):
                return ArcTree.run_incremental_backup(self.source, self.destination, self.archiver,
                    Path(executable), use_slash=False, invocation=["ArcTree.py"], **options)

        for split in (False, True):
            with self.subTest(split=split):
                self.destination = self.root / f"7z-{split}"
                self.destination.mkdir()
                normal = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["7z"]
                if not split:
                    normal = replace(normal,
                        arguments=tuple(arg for arg in normal.arguments if not arg.startswith("-v")),
                        recursive_arguments=tuple(arg for arg in normal.recursive_arguments if not arg.startswith("-v")))
                self.archiver = replace(normal,
                    recursive_arguments=tuple("-mx9" if arg == "-mx5" else arg for arg in normal.recursive_arguments))
                changed = self.write("Small/changed.txt", "old content\n" * 100)
                self.write("Small/keep.txt", "retained content\n" * 100)
                copies = []

                def run(command, *, cwd):
                    copies.append(Path(command[-2]).exists())
                    return subprocess.run(command, cwd=cwd, capture_output=True, timeout=30)

                with patch("arctree.backup.run_archiver", side_effect=run) as launch:
                    self.assertEqual(0, backup())
                    self.assertEqual(1, launch.call_count)
                    launch.reset_mock()
                    self.archiver = normal
                    self.assertEqual(0, backup())
                    launch.assert_not_called()
                    old_time = changed.stat().st_mtime_ns
                    changed.write_text("new content is longer\n" * 100, encoding="utf-8")
                    os.utime(changed, ns=(old_time + 3_000_000_000, old_time + 3_000_000_000))
                    self.assertEqual(0, backup())
                    self.assertEqual(1, launch.call_count)
                    self.assertIn("-mx5", launch.call_args.args[0])
                self.assertEqual([False, not split], copies)
                archive, = ArcTree.find_archive_artifacts(self.destination / "[Source][Small].7z")
                self.assertEqual(split, archive.name.endswith(".001"))
                restored = self.root / f"Restored-{split}"
                result = subprocess.run([executable, "x", "-y", f"-o{restored}", str(archive)],
                                        capture_output=True, timeout=30)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                files = {path.relative_to(restored).as_posix(): path.read_bytes()
                         for path in restored.rglob("*") if path.is_file()}
                self.assertEqual({f"Source/Small/{name}": (self.source / "Small" / name).read_bytes()
                                  for name in ("changed.txt", "keep.txt")}, files)

    def test_ordinary_folder_with_many_filtered_files_uses_a_list_in_both_backup_modes(self):
        names = [f"фото space {index:05d}_{'x' * 48}.jpg" for index in range(749)]
        for name in names:
            self.write("Photos/" + name)
        self.write("Photos/ignored.tmp", "excluded")
        ignore = self.root / "ignore"
        ignore.write_text("*.tmp\n", encoding="utf-8")
        rules = ArcTree.load_ignore_rules(ignore)
        for incremental in (False, True):
            with self.subTest(incremental=incremental):
                destination = self.root / ("Incremental" if incremental else "Normal")
                destination.mkdir()
                runner = ArcTree.run_incremental_backup if incremental else ArcTree.run_backup
                with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=self.fake_run) as launch:
                    self.assertEqual(0, runner(self.source, destination, self.archiver, Path(sys.executable),
                        use_slash=False, invocation=["ArcTree.py"], ignore_rules=rules))
                self.assertEqual(1, launch.call_count)
                self.assertTrue(launch.call_args.args[0][-1].startswith("@"))
                archive = destination / "[Source][Photos].arc"
                self.assertEqual({"Source/Photos/" + name for name in names}, json.loads(archive.read_text()).keys())
                journal = next(destination.glob("*.Log")).read_text(encoding="utf-8")
                self.assertIn("input=list-file, files=749, command_length=", journal)
                self.assertNotIn(names[0], journal)
                self.assertLess(max(map(len, journal.splitlines())), 2000)
                self.assertFalse(list(destination.rglob(ArcTree.FILE_LIST_PREFIX + "*")))
                before = directory_snapshot(destination)
                with redirect_stdout(StringIO()) as output, patch("arctree.backup.run_archiver") as launch, \
                        patch("arctree.backup.create_work_directory", side_effect=AssertionError("write during dry run")):
                    self.assertEqual(0, runner(self.source, destination, self.archiver, Path(sys.executable),
                        use_slash=False, invocation=["ArcTree.py"], ignore_rules=rules, dry_run=True,
                        **({"rebuild": True} if incremental else {})))
                launch.assert_not_called()
                self.assertIn("input=list-file, files=749", output.getvalue())
                self.assertEqual(before, directory_snapshot(destination))

    def test_switching_ordinary_files_to_list_arguments_rebuilds_once_then_skips(self):
        self.write("Small/keep.txt")
        self.write("Small/ignored.tmp")
        ignore = self.root / "ignore"
        ignore.write_text("*.tmp\n", encoding="utf-8")
        rules = ArcTree.load_ignore_rules(ignore)
        with patch("arctree.backup.uses_file_list", return_value=False):
            self.assertEqual(0, self.backup(ignore_rules=rules))
        with patch.object(self, "fake_run", wraps=self.fake_run) as launch:
            self.assertEqual(0, self.backup(ignore_rules=rules))
            self.assertEqual(1, launch.call_count)
            self.assertIn("tree", launch.call_args.args[0])
            self.assertTrue(launch.call_args.args[0][-1].startswith("@"))
            launch.reset_mock()
            self.assertEqual(0, self.backup(ignore_rules=rules))
            launch.assert_not_called()

    def test_oversized_remaining_arguments_remove_the_list_and_fail_in_read_only_preview(self):
        archiver = replace(self.archiver, recursive_arguments=("tree", "x" * 32767))
        job = ArcTree.ArchiveJob(self.source, self.destination / "test.arc", "*", (".\\Source\\keep.txt",))
        before = directory_snapshot(self.destination)
        with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system:
            operating_system.name = "nt"
            with self.assertRaises(ArcTree.ArcTreeError) as raised:
                ArcTree.preview_command(Path(sys.executable), archiver, job, staged=True)
            self.assertEqual(107, raised.exception.return_code)
            self.assertEqual(before, directory_snapshot(self.destination))
            with self.assertRaises(ArcTree.ArcTreeError) as raised:
                with ArcTree.prepared_command(Path(sys.executable), archiver, job):
                    self.fail("Oversized command was accepted after list conversion")
            self.assertEqual(107, raised.exception.return_code)
        self.assertFalse(list(self.destination.iterdir()))

    def test_merge_split_and_deletion_remove_only_obsolete_owned_archives(self) -> None:
        self.write("Small/a.txt")
        child = self.write("Small/Nested/b.txt")
        parent_archive = self.destination / "[Source][Small].arc"
        child_archive = self.destination / "[Source][Small][Nested].arc"
        unrelated = self.destination / "unrelated.arc"
        unrelated.write_text("keep")
        self.assertEqual(0, self.backup())
        self.assertTrue(child_archive.exists())
        self.assertEqual(0, self.backup(group_size=3))
        self.assertFalse(child_archive.exists())
        self.assertEqual(2, len(json.loads(parent_archive.read_text())))
        with patch("arctree.backup.run_archiver") as launch, redirect_stdout(StringIO()):
            self.assertEqual(0, ArcTree.run_incremental_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"], group_size=3))
        launch.assert_not_called()
        child.write_text("larger")
        self.assertEqual(0, self.backup(group_size=3))
        self.assertTrue(child_archive.exists())
        self.assertEqual({"Source/Small/a.txt"}, json.loads(parent_archive.read_text()).keys())
        child.write_text("x")
        self.assertEqual(0, self.backup(group_size=3))
        child.unlink()
        self.assertEqual(0, self.backup(group_size=3))
        self.assertEqual({"Source/Small/a.txt"}, json.loads(parent_archive.read_text()).keys())
        self.assertEqual("keep", unrelated.read_text())

    def test_failed_merge_retains_both_previous_archives(self) -> None:
        self.write("Small/a.txt")
        self.write("Small/Nested/b.txt")
        self.assertEqual(0, self.backup())
        previous = {path: path.read_bytes() for path in self.destination.glob("*.arc")}
        with patch("arctree.backup.run_archiver", return_value=subprocess.CompletedProcess([], 2)), redirect_stdout(StringIO()):
            self.assertEqual(2, ArcTree.run_incremental_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"], group_size=3))
        self.assertEqual(previous, {path: path.read_bytes() for path in self.destination.glob("*.arc")})
        self.assertEqual(0, self.backup(group_size=3))
        self.assertEqual(1, len(list(self.destination.glob("*.arc"))))

    def test_dry_run_previews_merge_and_split_without_file_lists_or_state_changes(self) -> None:
        self.write("Small/a.txt")
        self.write("Small/Nested/b.txt")
        self.assertEqual(0, self.backup())
        parent = self.destination / "[Source][Small].arc"
        child = self.destination / "[Source][Small][Nested].arc"
        for size, expected in ((3, (("REBUILD", parent), ("REMOVE", child))),
                               (1, (("REBUILD", parent), ("CREATE", child)))):
            before = directory_snapshot(self.destination)
            output = StringIO()
            with redirect_stdout(output), patch("arctree.backup.run_archiver") as launch, \
                    patch("arctree.backup.prepared_command", side_effect=AssertionError("file list during dry run")), \
                    patch("arctree.backup.create_work_directory", side_effect=AssertionError("staging during dry run")), \
                    patch("arctree.backup.save_backup_state", side_effect=AssertionError("checkpoint during dry run")):
                self.assertEqual(0, ArcTree.run_incremental_backup(
                    self.source, self.destination, self.archiver, Path(sys.executable),
                    use_slash=False, invocation=["ArcTree.py"], group_size=size, dry_run=True))
            launch.assert_not_called()
            self.assertEqual(before, directory_snapshot(self.destination))
            for action, path in expected:
                self.assertIn(f'[{action}] "{path}"', output.getvalue())
            if size == 3:
                self.assertIn("whole subtree (2 files)", output.getvalue())
                self.assertEqual(0, self.backup(group_size=size))

    def test_nested_changes_during_grouping_keep_previous_archive(self) -> None:
        self.write("Small/a.txt")
        nested = self.write("Small/Nested/b.txt")
        self.assertEqual(0, self.backup(group_size=1000))
        archive = self.destination / "[Source][Small].arc"
        old = archive.read_bytes()
        nested.write_text("before")
        def mutate(command, **kwargs):
            result = self.fake_run(command, **kwargs)
            nested.write_text("after")
            return result
        with patch("arctree.backup.run_archiver", side_effect=mutate), redirect_stdout(StringIO()):
            self.assertEqual(109, ArcTree.run_incremental_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"], group_size=1000))
        self.assertEqual(old, archive.read_bytes())

    def test_cli_size_units_depth_and_implicit_incremental_mode(self) -> None:
        self.write("Small/Child/keep.txt")
        for value, expected in (("100MB", 100_000_000), ("100MiB", 104_857_600), ("123", 123)):
            with self.subTest(value=value):
                self.assertEqual(expected, ArcTree.archive_size(value))
        with patch("arctree.backup.load_archiver_configs", return_value={"fake": self.archiver}), patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)), patch("arctree.backup.run_incremental_backup", return_value=0) as backup:
            self.assertEqual(0, ArcTree.main(["backup", str(self.source), str(self.destination),
                "--archiver", "fake", "--group-size", "100MB", "--group-depth", "3", "--store-only", "jpg;zip"]))
        self.assertEqual(100_000_000, backup.call_args.kwargs["group_size"])
        self.assertEqual(3, backup.call_args.kwargs["group_depth"])
        self.assertIn("-msjpg;zip", backup.call_args.args[2].recursive_arguments)
        for options in (("--group-depth", "3"), ("--group-size", "100MB", "--group-depth", "-1")):
            with self.subTest(options=options), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                ArcTree.main(["backup", str(self.source), str(self.destination), *options])
            self.assertEqual(101, raised.exception.code)

    def test_missing_recursive_configuration_rejects_grouping_before_launch(self) -> None:
        self.archiver = replace(self.archiver, recursive_arguments=None)
        with patch("arctree.backup.load_archiver_configs", return_value={"fake": self.archiver}), patch("arctree.backup.run_archiver") as launch, redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            ArcTree.main(["backup", str(self.source), str(self.destination), "--archiver", "fake", "--group-size", "100MB"])
        self.assertEqual(101, raised.exception.code)
        launch.assert_not_called()


class RenameArchiveSlashTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.destination = Path(temporary.name)
        self.old_archive = "Source\N{DIVISION SLASH}Nested.rar"
        self.volumes = [self.destination / f"Source\N{DIVISION SLASH}Nested.part{number}.rar"
                        for number in (1, 2)]
        for number, path in enumerate(self.volumes):
            path.write_bytes(f"volume {number}".encode())
        self.work = self.destination / ".arctree-work-conversion"
        self.work.mkdir()
        (self.work / self.old_archive).write_bytes(b"old working archive")
        self.scope = json.dumps(["D:\\Source\N{DIVISION SLASH}Original", "rar", True])
        self.relative = "Folder\N{DIVISION SLASH}original"
        self.entry = {"archive": self.old_archive, "pending": True,
                      "files": {"data\N{DIVISION SLASH}original.txt": {"size": 7, "mtime_ns": 10}},
                      "artifacts": ArcTree.artifact_snapshot(self.destination / self.old_archive),
                      "work_directories": {self.work.name: {"archive": self.old_archive}}}
        self.state_path = self.destination / ArcTree.STATE_FILENAME
        ArcTree.save_backup_state(self.state_path, {"version": 1, "sources": {self.scope: {self.relative: self.entry}}})

    def convert(self, **options):
        with redirect_stdout(StringIO()):
            return RenameArchiveSlash.rename_archive_slash(self.destination, **options)

    def test_conversion_preserves_volumes_metadata_source_names_and_recovery_files(self):
        untracked = self.destination / "notes\N{DIVISION SLASH}old.txt"
        untracked.write_text("untracked", encoding="utf-8")
        self.assertEqual(0, self.convert())
        snapshot = ArcTree.read_backup_state(self.state_path)
        self.assertEqual((), snapshot.issues)
        entry = snapshot.state["sources"][self.scope][self.relative]
        self.assertEqual("Source\N{FULLWIDTH SOLIDUS}Nested.rar", entry["archive"])
        self.assertEqual(self.entry["files"], entry["files"])
        self.assertEqual(self.entry["work_directories"], entry["work_directories"])
        self.assertTrue(entry["pending"])
        for number, path in enumerate(self.volumes):
            target = path.with_name(RenameArchiveSlash.converted_name(path.name))
            self.assertFalse(path.exists())
            self.assertEqual(f"volume {number}".encode(), target.read_bytes())
            self.assertEqual(self.entry["artifacts"][path.name], entry["artifacts"][target.name])
            self.assertEqual(entry["artifacts"][target.name]["mtime_ns"], target.stat().st_mtime_ns)
        self.assertEqual(b"old working archive", (self.work / self.old_archive).read_bytes())
        self.assertTrue((self.destination / "notes\N{FULLWIDTH SOLIDUS}old.txt").is_file())
        self.assertEqual(self.state_path.read_bytes(), ArcTree.state_backup_path(self.state_path).read_bytes())

    def test_conversion_preview_leaves_names_and_both_state_copies_unchanged(self):
        before = directory_snapshot(self.destination)
        with patch.object(Path, "rename", side_effect=AssertionError("rename during preview")), \
                patch("arctree.backup.save_backup_state", side_effect=AssertionError("state written during preview")):
            self.assertEqual(0, self.convert(dry_run=True))
        self.assertEqual(before, directory_snapshot(self.destination))

    def test_name_collision_prevents_all_renames_and_state_updates(self):
        target = self.volumes[1].with_name(RenameArchiveSlash.converted_name(self.volumes[1].name))
        target.write_bytes(b"already exists")
        before = directory_snapshot(self.destination)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.convert()
        after = directory_snapshot(self.destination)
        before.pop(".")
        after.pop(".")
        self.assertEqual(before, after)

    def test_rerunning_after_partial_rename_completes_conversion_and_repairs_state_names(self):
        old_state = self.state_path.read_bytes()
        real_rename = Path.rename

        def fail_second(path, target):
            if path == self.volumes[1]:
                raise PermissionError("second volume is busy")
            return real_rename(path, target)

        with patch.object(Path, "rename", fail_second), self.assertRaises(PermissionError):
            self.convert()
        self.assertEqual(old_state, self.state_path.read_bytes())
        self.assertFalse(self.volumes[0].exists())
        self.assertTrue(self.volumes[1].exists())
        self.assertEqual(0, self.convert())
        self.assertEqual((), ArcTree.read_backup_state(self.state_path).issues)
        for path in self.volumes:
            self.assertFalse(path.exists())
            self.assertTrue(path.with_name(RenameArchiveSlash.converted_name(path.name)).exists())

    def test_conversion_cannot_claim_a_target_owned_by_another_working_operation(self):
        state = ArcTree.load_backup_state(self.state_path)
        state["sources"]["Other"] = {"other": {"archive": "other.rar", "files": {}, "artifacts": {},
            "work_directories": {".arctree-work-other": {"archive": RenameArchiveSlash.converted_name(self.old_archive)}}}}
        ArcTree.save_backup_state(self.state_path, state)
        before = self.state_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "collide in state"):
            self.convert()
        self.assertEqual(before, self.state_path.read_bytes())
        self.assertTrue(all(path.is_file() for path in self.volumes))

    def test_active_lock_and_invalid_state_prevent_conversion_even_with_force(self):
        lock = self.destination / ArcTree.LOCK_FILENAME
        lock.write_text(f"pid={ArcTree.os.getpid()}\n", encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError):
            self.convert(force=True)
        lock.unlink()
        for path in (self.state_path, ArcTree.state_backup_path(self.state_path)):
            path.write_text("{invalid", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "No valid backup state copy"):
            self.convert(force=True)
        self.assertTrue(all(path.is_file() for path in self.volumes))


class NativePathTests(unittest.TestCase):
    def test_relative_paths_use_host_separators_and_preserve_posix_filename_characters(self):
        with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system:
            operating_system.name = "posix"
            source = PurePosixPath("/home/user/Source")
            self.assertEqual("./Source/Docs/file\\name.txt",
                             ArcTree.relative_file_spec(source.parent, source / "Docs", "file\\name.txt"))
            self.assertEqual("./Source/Sub/data.txt",
                             ArcTree.relative_file_spec(source.parent, source, "Sub/data.txt"))
            operating_system.name = "nt"
            source = PureWindowsPath("D:/Data/Source")
            self.assertEqual(".\\Source\\Sub\\data.txt",
                             ArcTree.relative_file_spec(source.parent, source, "Sub/data.txt"))

    def test_case_distinct_archive_names_and_source_roots_follow_host_rules(self):
        roots = (PurePosixPath("/one/Docs"), PurePosixPath("/two/docs"))
        with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system:
            operating_system.name = "posix"
            ArcTree.validate_unique_source_namespaces(roots)
            for nominal, other in (("Docs.tar.zst", "docs.tar.zst"), ("Docs.rar", "docs.part1.rar"),
                                   ("Docs.7z", "docs.7z.001"), ("Docs.zip", "docs.z01")):
                with self.subTest(nominal=nominal):
                    self.assertFalse(ArcTree.is_archive_artifact(nominal, other))
            operating_system.name = "nt"
            self.assertTrue(ArcTree.is_archive_artifact("Docs.rar", "docs.PART1.RAR"))
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.validate_unique_source_namespaces(roots)

    def test_unix_executable_aliases_do_not_use_exe_fallback_or_change_explicit_paths(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("arctree.backup.os", wraps=ArcTree.os) as operating_system, \
                patch("arctree.backup.Path.cwd", return_value=Path(directory)):
            operating_system.name = "posix"
            for configured, alias in (("Rar", "rar"), ("PkZipC", "pkzipc"), ("7z", "7zz")):
                with self.subTest(configured=configured), patch("arctree.backup.shutil.which",
                        side_effect=lambda name: sys.executable if name == alias else None) as which:
                    self.assertEqual(Path(sys.executable).resolve(), ArcTree.resolve_executable(configured))
                    self.assertEqual([configured, alias], [call.args[0] for call in which.call_args_list])
            explicit = str(Path(directory) / "Rar")
            with patch("arctree.backup.shutil.which", return_value=None) as which, self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.resolve_executable(explicit)
            which.assert_called_once_with(explicit)

    def test_ignore_rules_and_file_masks_follow_host_case_rules(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Source"
            source.mkdir()
            (source / "upper.TXT").touch()
            (source / "lower.txt").touch()
            rules_path = root / "ignore"
            rules_path.write_text("*.TXT\n", encoding="utf-8")
            config = ArcTree.ArchiverConfig("fake", "fake", "arc", (), "*.txt", None, {}, recursive_arguments=("list",))
            jobs = [job for _, job, _ in ArcTree.iter_directory_jobs(source, root, config, use_slash=True)
                    if job is not None]
            names = ArcTree.file_snapshot(jobs[0], config, (), source, hashes=False).keys()
            self.assertEqual({"upper.TXT", "lower.txt"} if sys.platform == "win32" else {"lower.txt"}, set(names))
            rules = ArcTree.load_ignore_rules(rules_path)
            self.assertTrue(rules[0].matches(Path("upper.TXT"), is_directory=False))
            self.assertEqual(sys.platform == "win32", rules[0].matches(Path("lower.txt"), is_directory=False))

    def test_posix_case_insensitive_destination_aliases_fail_before_replacing_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = root / "Docs.arc"
            old.write_bytes(b"original")
            staging = root / "staging"
            staging.mkdir()
            rollback = staging / "previous"
            rollback.mkdir()
            staged = staging / "docs.arc"
            staged.write_bytes(b"new")
            exists = ArcTree.backup_marker_exists

            def case_insensitive_exists(path):
                return True if path.parent == root and path.name == "docs.arc" else exists(path)

            with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system, \
                    patch("arctree.backup.backup_marker_exists", side_effect=case_insensitive_exists):
                operating_system.name = "posix"
                with self.assertRaisesRegex(ArcTree.ArcTreeError, "Filename conflict"):
                    ArcTree.find_archive_artifacts(root / "docs.arc")
                with self.assertRaisesRegex(ArcTree.ArcTreeError, "Filename conflict"):
                    ArcTree.promote_archive(staged, root / "docs.arc", rollback)
            self.assertEqual(b"original", old.read_bytes())
            self.assertEqual(b"new", staged.read_bytes())
            self.assertEqual([], list(rollback.iterdir()))

    def test_line_breaks_in_external_file_lists_fail_before_writes_and_launches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"]
            job = ArcTree.ArchiveJob(root, root / "test.rar", "*", ("./Source/line\nbreak.txt",))
            with patch("arctree.backup.create_work_directory", side_effect=AssertionError("creating list")):
                with self.assertRaisesRegex(ArcTree.ArcTreeError, "line breaks"):
                    ArcTree.preview_command(Path("rar"), config, job)
                with self.assertRaisesRegex(ArcTree.ArcTreeError, "line breaks"):
                    with ArcTree.prepared_command(Path("rar"), config, job):
                        self.fail("invalid list accepted")
            self.assertEqual([], list(root.iterdir()))


@unittest.skipIf(sys.platform == "win32", "POSIX names")
class PosixNameTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def case_distinct_archives(self):
        upper, lower = self.root / "Docs.arc", self.root / "docs.arc"
        upper.write_bytes(b"upper archive")
        lower.write_bytes(b"lower archive")
        if upper.samefile(lower):
            self.skipTest("requires a case-sensitive filesystem")
        return upper, lower

    def test_publication_replaces_only_the_exact_archive_name(self):
        upper, lower = self.case_distinct_archives()
        staging = self.root / "staging"
        staging.mkdir()
        rollback = staging / "previous"
        rollback.mkdir()
        staged = staging / upper.name
        staged.write_bytes(b"replacement")
        self.assertEqual([upper], ArcTree.find_archive_artifacts(upper))
        ArcTree.promote_archive(staged, upper, rollback)
        self.assertEqual(b"replacement", upper.read_bytes())
        self.assertEqual(b"lower archive", lower.read_bytes())
        self.assertEqual(["Docs.arc"], [path.name for path in rollback.iterdir()])

    def test_status_and_cleanup_keep_case_distinct_records_separate_without_mutating_state(self):
        upper, lower = self.case_distinct_archives()
        state = {"version": 1, "sources": {"scope": {
            "upper": {"archive": upper.name, "artifacts": ArcTree.artifact_snapshot(upper), "pending": True},
            "lower": {"archive": lower.name, "artifacts": ArcTree.artifact_snapshot(lower)},
        }}}
        before = json.dumps(state, sort_keys=True)
        problems = ArcTree.collect_archive_problems(self.root, {}, state=state)
        self.assertEqual([("Docs.arc", (("PENDING", "The last update did not finish successfully"),))],
                         [(problem.name, problem.issues) for problem in problems])
        actions, warnings = ArcTree.plan_archive_cleanup(self.root, state)
        self.assertEqual([], warnings)
        self.assertEqual(1, len(actions))
        self.assertEqual((upper,), actions[0].keep_files)
        self.assertEqual((), actions[0].move_files)
        self.assertEqual(before, json.dumps(state, sort_keys=True))

    def test_tar_preserves_literal_backslashes_colons_and_line_breaks_in_file_names(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        source = self.root / "Source"
        source.mkdir()
        names = ("file\\name.txt", "name:part.txt", "line\nbreak.txt")
        for name in names:
            (source / name).write_bytes(name.encode())
        config = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["tar.zst"]
        job = next(job for _, job, _ in ArcTree.iter_directory_jobs(source, self.root, config, use_slash=True)
                   if job is not None)
        job = replace(job, archive_path=self.root / "raw.tar")
        passthrough = SimpleNamespace(ZstdError=RuntimeError,
            ZstdCompressor=lambda **kwargs: SimpleNamespace(stream_writer=lambda output: nullcontext(output)))
        with patch("arctree.backup.load_zstandard", return_value=passthrough):
            ArcTree.write_tar_zst(config, job, source_parent=self.root)
        with tarfile.open(job.archive_path, "r:") as archive:
            contents = {member.name: archive.extractfile(member).read() for member in archive}
        self.assertEqual({"Source/" + name: name.encode() for name in names}, contents)

    def test_slash_renaming_keeps_case_distinct_targets_separate(self):
        upper, lower = self.case_distinct_archives()
        upper.unlink()
        lower.unlink()
        (self.root / "Source∕Docs.arc").write_bytes(b"upper")
        (self.root / "Source∕docs.arc").write_bytes(b"lower")
        with redirect_stdout(StringIO()):
            self.assertEqual(0, RenameArchiveSlash.rename_archive_slash(self.root))
        self.assertEqual(b"upper", (self.root / "Source／Docs.arc").read_bytes())
        self.assertEqual(b"lower", (self.root / "Source／docs.arc").read_bytes())
        self.assertFalse((self.root / ArcTree.STATE_FILENAME).exists())


class PathAndNamingTests(unittest.TestCase):
    def test_archive_names_support_both_delimiters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "Source"
            nested = source / "One" / "Two"
            nested.mkdir(parents=True)

            self.assertEqual(
                "[Source][One][Two]",
                ArcTree.archive_name(source, nested, use_slash=False),
            )
            self.assertEqual(
                "Source\N{FULLWIDTH SOLIDUS}One\N{FULLWIDTH SOLIDUS}Two",
                ArcTree.archive_name(source, nested, use_slash=True),
            )

    def test_skip_markers_keep_legacy_meaning(self) -> None:
        directory = Path("example")

        self.assertEqual("[:._]", ArcTree.directory_skip_marker(directory, []))
        self.assertEqual(
            "[:..]",
            ArcTree.directory_skip_marker(directory, ["desktop.ini", "thumbs.db"]),
        )
        self.assertEqual(
            "",
            ArcTree.directory_skip_marker(directory, ["desktop.ini", "document.txt"]),
        )
        self.assertEqual(
            "[:..]",
            ArcTree.directory_skip_marker(Path(".tmp.driveupload"), ["payload.bin"]),
        )

    def test_split_archive_artifacts_are_detected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            destination = Path(temporary_directory)
            archive_path = destination / "[Source][One].7z"
            first_part = destination / "[Source][One].7z.001"
            second_part = destination / "[Source][One].7z.002"
            first_part.touch()
            second_part.touch()

            artifacts = ArcTree.find_archive_artifacts(archive_path)

            self.assertEqual([first_part, second_part], artifacts)

    def test_index_preserves_volume_matching_for_dotted_and_overlapping_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for suffix in ("7z.002", "7z.001", "7z.tmp", "part1.rar", "part2.rar",
                           "part1.rar.001", "Z01", "z02", "zip", "tar.zst"):
                (folder / f"[a.b].{suffix}").touch()
            (folder / "[a.b].7z.003").mkdir()
            index = ArcTree.ArchiveIndex(folder)
            for extension in ("7z", "rar", "part1.rar", "zip", "tar.zst", "missing"):
                archive = folder / f"[a.b].{extension}"
                with self.subTest(extension=extension):
                    self.assertEqual(ArcTree.find_archive_artifacts(archive),
                                     ArcTree.find_archive_artifacts(archive, index))

    def test_destination_inside_source_is_rejected(self) -> None:
        source = Path("source").resolve()

        with self.assertRaises(ArcTree.ArcTreeError) as context:
            ArcTree.validate_source_and_destination(source, source / "backup")

        self.assertEqual(
            ArcTree.ExitCode.INVALID_ARGUMENTS,
            context.exception.return_code,
        )


class SourceListTests(unittest.TestCase):
    def test_list_supports_comments_blanks_relative_paths_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first = root / "First Source"
            second = root / "Second"
            first.mkdir()
            second.mkdir()
            source_list = root / "backup.lst"
            source_list.write_text(
                "\ufeff  # full-line comment\n"
                "\n"
                "First Source\n"
                f"  {second}  \n"
                "First Source\n",
                encoding="utf-8",
            )

            sources = ArcTree.load_source_paths(f"@{source_list}")

            self.assertEqual([first.resolve(), second.resolve()], sources)

    def test_all_invalid_entries_are_reported_together(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            regular_file = root / "not-a-folder.txt"
            regular_file.write_text("data", encoding="utf-8")
            source_list = root / "backup.lst"
            source_list.write_text(
                "missing-one\nnot-a-folder.txt\nmissing-two\n",
                encoding="utf-8",
            )

            with self.assertRaises(ArcTree.ArcTreeError) as context:
                ArcTree.load_source_paths(f"@{source_list}")

            message = str(context.exception)
            self.assertIn("line 1", message)
            self.assertIn("line 2", message)
            self.assertIn("line 3", message)

    def test_colliding_root_names_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first = root / "One" / "Data"
            second = root / "Two" / "Data"
            first.mkdir(parents=True)
            second.mkdir(parents=True)

            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.validate_unique_source_namespaces(
                    [first.resolve(), second.resolve()]
                )

    def test_invalid_list_prevents_any_archiver_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "Source"
            destination = root / "Backup"
            source.mkdir()
            destination.mkdir()
            source_list = root / "backup.lst"
            source_list.write_text(
                f"{source}\n{root / 'Missing'}\n",
                encoding="utf-8",
            )

            with (
                patch("arctree.backup.resolve_executable") as resolve_executable,
                patch("arctree.backup.run_backup") as run_backup,
                self.assertRaises(SystemExit) as context,
                redirect_stdout(StringIO()),
                patch("sys.stderr", StringIO()),
            ):
                ArcTree.main(["backup", f"@{source_list}", str(destination)])

            self.assertEqual(ArcTree.ExitCode.INVALID_ARGUMENTS, context.exception.code)
            resolve_executable.assert_not_called()
            run_backup.assert_not_called()

    def test_main_archives_each_listed_source_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            first = root / "First"
            second = root / "Second"
            destination = root / "Backup"
            first.mkdir()
            second.mkdir()
            destination.mkdir()
            source_list = root / "backup.lst"
            source_list.write_text(f"{first}\n{second}\n", encoding="utf-8")

            with (
                patch(
                    "arctree.backup.resolve_executable",
                    return_value=Path(sys.executable),
                ),
                patch("arctree.backup.run_backup", side_effect=[0, 7]) as run_backup,
                redirect_stdout(StringIO()),
            ):
                return_code = ArcTree.main(["backup", f"@{source_list}", str(destination)])

            self.assertEqual(7, return_code)
            self.assertEqual(2, run_backup.call_count)
            archived_sources = [call.args[0] for call in run_backup.call_args_list]
            self.assertEqual([first.resolve(), second.resolve()], archived_sources)


class BackupIntegrationTests(unittest.TestCase):
    def test_each_non_empty_directory_gets_its_own_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "Source"
            destination = root / "Backup"
            nested = source / "Nested"
            nested.mkdir(parents=True)
            destination.mkdir()
            (source / "root.txt").write_text("root", encoding="utf-8")
            (nested / "nested.txt").write_text("nested", encoding="utf-8")

            fake_archiver = ArcTree.ArchiverConfig(
                name="fake",
                executable=Path(sys.executable).name,
                extension="arc",
                arguments=(
                    "-c",
                    (
                        "from pathlib import Path; import sys; "
                        "Path(sys.argv[1]).write_text('archive', encoding='utf-8')"
                    ),
                ),
                file_mask="*",
                nothing_to_do_code=None,
                exit_codes={},
            )

            with redirect_stdout(StringIO()):
                return_code = ArcTree.run_backup(
                    source.resolve(),
                    destination.resolve(),
                    fake_archiver,
                    Path(sys.executable),
                    use_slash=False,
                    invocation=[
                        "ArcTree.py",
                        str(source),
                        str(destination),
                        "-a",
                        "fake",
                    ],
                )

            self.assertEqual(0, return_code)
            self.assertTrue((destination / "[Source].arc").is_file())
            self.assertTrue((destination / "[Source][Nested].arc").is_file())

            logs = list(destination.glob("*Tree.Log"))
            self.assertEqual(1, len(logs))
            log_text = logs[0].read_text(encoding="utf-8")
            self.assertIn("[:=0]", log_text)
            self.assertIn("[:<<]", log_text)
            self.assertNotIn("[!<<]", log_text)


class TimestampComparisonTests(unittest.TestCase):
    def test_fft_boundary_and_exact_comparison(self):
        before = {"file": {"size": 10, "mtime_ns": 10_000_000_000}}
        for delta in (0, 1, -1, 1_999_999_999, -1_999_999_999,
                      2_000_000_000, -2_000_000_000, 2_000_000_001):
            after = {"file": {"size": 10, "mtime_ns": 10_000_000_000 + delta}}
            with self.subTest(delta=delta):
                self.assertEqual(abs(delta) < 2_000_000_000,
                                 ArcTree.snapshots_match(before, after, fft=True))
                self.assertEqual(delta == 0, ArcTree.snapshots_match(before, after, fft=False))

    def test_fft_requires_exact_names_sizes_and_hashes(self):
        before = {"file": {"size": 10, "mtime_ns": 10_000_000_000, "sha256": "abc"}}
        for after in (
            {"renamed": before["file"]}, {},
            {"file": {**before["file"], "size": 11}},
            {"file": {**before["file"], "sha256": "def"}},
            {"file": {"size": 10, "mtime_ns": 10_000_000_000}},
        ):
            with self.subTest(after=after):
                self.assertFalse(ArcTree.snapshots_match(before, after, fft=True))


class WorkDirectoryTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows ACL inheritance")
    def test_staging_lists_and_published_volumes_inherit_destination_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # Give the fixture an inheritable ACL like a real backup destination;
            # TemporaryDirectory itself installs the private ACL being regressed.
            subprocess.run(["icacls", str(root), "/reset"], check=True, capture_output=True)
            destination = root / "Backup"
            destination.mkdir()
            staging = ArcTree.create_work_directory(destination, prefix=".arctree-work-")
            rollback = staging / "previous"
            rollback.mkdir()
            for name in ("test.part1.rar", "test.part2.rar"):
                (staging / name).write_bytes(b"archive")
            archiver = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)["rar"]
            job = ArcTree.ArchiveJob(root, staging / "test.rar", "*", (".\\file.txt",), recursive=True)
            with ArcTree.prepared_command(Path(sys.executable), archiver, job) as command:
                file_list = Path(command[-1][1:])
                ArcTree.promote_archive(job.archive_path, destination / "test.rar", rollback)
                state_path = destination / ".arctree-state.json"
                ArcTree.save_backup_state(state_path, {"version": 1, "sources": {}})
                paths = [staging, rollback, file_list.parent, file_list, state_path, ArcTree.state_backup_path(state_path),
                         destination / "test.part1.rar", destination / "test.part2.rar"]
                literals = ",".join("'" + str(path).replace("'", "''") + "'" for path in paths)
                script = (
                    "$ErrorActionPreference = 'Stop'; "
                    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                    f"$taskResults = foreach ($taskPath in @({literals})) {{ "
                    "$taskAcl = if ([System.IO.Directory]::Exists($taskPath)) { "
                    "[System.IO.Directory]::GetAccessControl($taskPath) } else { "
                    "[System.IO.File]::GetAccessControl($taskPath) }; "
                    "[PSCustomObject]@{ path=$taskPath; protected=$taskAcl.AreAccessRulesProtected; "
                    "inherited=@($taskAcl.GetAccessRules($true, $true, "
                    "[System.Security.Principal.SecurityIdentifier]) | "
                    "ForEach-Object { $_.IsInherited }) } }; "
                    "ConvertTo-Json -InputObject @($taskResults) -Compress"
                )
                encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                                         "-EncodedCommand", encoded], check=True,
                                        capture_output=True, encoding="utf-8", timeout=30)
                permissions = json.loads(result.stdout)
                self.assertEqual(len(paths), len(permissions))
                for value in permissions:
                    with self.subTest(path=value["path"]):
                        self.assertFalse(value["protected"])
                        self.assertTrue(value["inherited"])
                        self.assertTrue(all(value["inherited"]))
            self.assertFalse(file_list.parent.exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows work directory names")
    def test_name_collision_keeps_the_existing_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first_id, second_id = ArcTree.uuid.uuid4(), ArcTree.uuid.uuid4()
            first = root / f".arctree-work-{first_id.hex}"
            first.mkdir()
            marker = first / "keep.txt"
            marker.write_text("keep", encoding="utf-8")
            with patch("arctree.backup.uuid.uuid4", side_effect=[first_id, second_id]):
                created = ArcTree.create_work_directory(root, prefix=".arctree-work-")
            self.assertEqual(root / f".arctree-work-{second_id.hex}", created)
            self.assertEqual("keep", marker.read_text(encoding="utf-8"))

    @unittest.skipIf(sys.platform == "win32", "POSIX private work directories")
    def test_posix_work_directory_remains_private(self):
        with tempfile.TemporaryDirectory() as temporary:
            created = ArcTree.create_work_directory(Path(temporary), prefix=".arctree-work-")
            self.assertEqual(0o700, created.stat().st_mode & 0o777)


class StateWriteTests(unittest.TestCase):
    def test_transient_windows_locks_are_retried(self):
        for code in (32, 33):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "state.json"
                path.write_text('{"version": 1, "sources": {}}', encoding="utf-8")
                error = OSError("locked")
                error.winerror = code
                real_replace = Path.replace
                attempts = 0

                def briefly_locked(source, destination):
                    nonlocal attempts
                    attempts += 1
                    if attempts <= 2:
                        raise error
                    return real_replace(source, destination)

                with patch.object(Path, "replace", briefly_locked), patch("arctree.backup.time.sleep") as sleep:
                    ArcTree.save_backup_state(path, {"version": 1, "sources": {}})
                self.assertEqual(4, attempts)
                self.assertEqual(2, sleep.call_count)
                self.assertEqual({}, ArcTree.load_backup_state(path)["sources"])
                self.assertEqual(path.read_bytes(), ArcTree.state_backup_path(path).read_bytes())
                self.assertEqual({path, ArcTree.state_backup_path(path)}, set(Path(directory).iterdir()))

    def test_persistent_lock_is_bounded_and_keeps_old_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            old = '{"version": 1, "sources": {}}'
            path.write_text(old, encoding="utf-8")
            error = OSError("locked")
            error.winerror = 32
            with patch.object(Path, "replace", side_effect=error) as replace, patch("arctree.backup.time.sleep") as sleep:
                with self.assertRaises(OSError):
                    ArcTree.save_backup_state(path, {"version": 1, "sources": {}})
            self.assertEqual(8, replace.call_count)
            self.assertEqual(7, sleep.call_count)
            self.assertEqual(old, path.read_text())
            self.assertEqual([path], list(Path(directory).iterdir()))

    def test_other_errors_are_not_retried(self):
        with patch.object(Path, "replace", side_effect=PermissionError("denied")), patch("arctree.backup.time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                ArcTree.replace_with_retry(Path("source"), Path("destination"))
        sleep.assert_not_called()


class StateIntegrityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / ".arctree-state.json"
        self.backup = ArcTree.state_backup_path(self.path)
        self.state = {"version": 1, "sources": {"Source": {".": {
            "archive": "safe.rar", "files": {}, "artifacts": {}, "pending": False}}}}
        ArcTree.save_backup_state(self.path, self.state)

    def test_both_copies_contain_the_same_independently_verifiable_snapshot(self):
        self.assertEqual(self.path.read_bytes(), self.backup.read_bytes())
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        digest = stored.pop("sha256")
        canonical = json.dumps(stored, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), digest)
        self.assertEqual(2, stored["version"])
        self.assertEqual(1, stored["generation"])
        self.assertEqual((), ArcTree.read_backup_state(self.path).issues)
        self.state["sources"]["Source"]["."]["pending"] = True
        ArcTree.save_backup_state(self.path, self.state)
        self.assertEqual(2, ArcTree.load_backup_state(self.path)["generation"])
        self.assertEqual(self.path.read_bytes(), self.backup.read_bytes())

    def test_corrupt_or_missing_primary_uses_the_verified_copy_without_writing(self):
        original = self.path.read_bytes()
        altered = json.loads(original)
        altered["sources"]["Source"]["."]["pending"] = True
        downgraded = json.loads(original)
        downgraded["version"] = 1
        for corruption in (b"{truncated", b"\xff", json.dumps(altered).encode(),
                           json.dumps(downgraded).encode(), None):
            with self.subTest(corruption=corruption):
                if corruption is None:
                    self.path.unlink()
                else:
                    self.path.write_bytes(corruption)
                before = directory_snapshot(self.root)
                selected = ArcTree.read_backup_state(self.path)
                self.assertFalse(selected.state["sources"]["Source"]["."]["pending"])
                self.assertIn("STATE_RECOVERED", {code for code, _ in selected.issues})
                self.assertEqual(before, directory_snapshot(self.root))
                self.path.write_bytes(original)

    def test_damaged_checksum_is_not_treated_as_absent_state(self):
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        stored.pop("sha256")
        self.path.write_text(json.dumps(stored), encoding="utf-8")
        self.backup.write_text("{invalid", encoding="utf-8")
        before = directory_snapshot(self.root)
        with self.assertRaisesRegex(ValueError, "No valid backup state copy"):
            ArcTree.load_backup_state(self.path)
        self.assertEqual(before, directory_snapshot(self.root))

    def test_interrupted_primary_replacement_keeps_the_newest_pending_checkpoint(self):
        previous = self.path.read_bytes()
        self.state["sources"]["Source"]["."]["pending"] = True
        real_replace = Path.replace

        def fail_primary(source, destination):
            if destination == self.path:
                raise PermissionError("primary in use")
            return real_replace(source, destination)

        with patch.object(Path, "replace", fail_primary), self.assertRaises(PermissionError):
            ArcTree.save_backup_state(self.path, self.state)
        self.assertEqual(previous, self.path.read_bytes())
        selected = ArcTree.read_backup_state(self.path)
        self.assertTrue(selected.state["sources"]["Source"]["."]["pending"])
        self.assertEqual(2, selected.state["generation"])
        self.assertIn("STATE_COPY_STALE", {code for code, _ in selected.issues})
        self.assertEqual({self.path, self.backup}, set(self.root.iterdir()))
        ArcTree.save_backup_state(self.path, selected.state)
        self.assertEqual((), ArcTree.read_backup_state(self.path).issues)

    def test_flush_failure_keeps_both_previous_copies_and_cleans_the_temporary_file(self):
        previous = self.path.read_bytes()
        with patch("arctree.backup.os.fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            ArcTree.save_backup_state(self.path, self.state)
        self.assertEqual(previous, self.path.read_bytes())
        self.assertEqual(previous, self.backup.read_bytes())
        self.assertEqual({self.path, self.backup}, set(self.root.iterdir()))

    def test_valid_but_conflicting_copies_of_the_same_generation_are_rejected(self):
        other = self.root / "other.json"
        state = {"version": 1, "sources": {}}
        ArcTree.save_backup_state(other, state)
        self.backup.write_bytes(other.read_bytes())
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            ArcTree.read_backup_state(self.path)

    def test_unreadable_primary_recovers_and_a_backup_marker_protects_the_mode(self):
        real_read = Path.read_text

        def deny_primary(path, *args, **kwargs):
            if path == self.path:
                raise PermissionError("denied")
            return real_read(path, *args, **kwargs)

        with patch.object(Path, "read_text", deny_primary):
            self.assertIn("STATE_RECOVERED", {code for code, _ in ArcTree.read_backup_state(self.path).issues})
        self.path.unlink()
        with self.assertRaises(ArcTree.ArcTreeError) as raised:
            ArcTree.validate_backup_destination(self.root, incremental=False)
        self.assertEqual(101, raised.exception.return_code)


class IncrementalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "Source"
        self.destination = self.root / "Backup"
        self.source.mkdir()
        self.destination.mkdir()
        self.file = self.source / "data.txt"
        self.file.write_text("first", encoding="utf-8")
        script = (
            "import glob,json,sys; from pathlib import Path; "
            "archive=Path(sys.argv[1]); "
            "data=json.loads(archive.read_text()) if archive.exists() else {}; "
            "files=[Path(f) for pattern in sys.argv[2:] for f in glob.glob(pattern.replace(chr(92), '/'))]; "
            "data.update({str(f):f.read_text() for f in files if f.is_file()}); "
            "archive.write_text(json.dumps(data))"
        )
        self.archiver = ArcTree.ArchiverConfig("fake", sys.executable, "arc",
            ("-c", script), "*", None, {})
        self.archive = self.destination / "[Source].arc"

    def run_backup(self, **options):
        with redirect_stdout(StringIO()):
            return ArcTree.run_incremental_backup(self.source, self.destination,
                self.archiver, Path(sys.executable), use_slash=False,
                invocation=["ArcTree.py"], **options)

    def contents(self):
        return json.loads(self.archive.read_text())

    def test_unchanged_jobs_share_one_destination_scan_and_leave_both_state_copies_intact(self):
        (self.source / "sub").mkdir()
        (self.source / "sub" / "file.txt").write_text("second")
        self.assertEqual(0, self.run_backup())
        state = self.destination / ArcTree.STATE_FILENAME
        expected = state.read_bytes()
        iterdir = Path.iterdir
        scans = []

        def counted(path):
            if path == self.destination:
                scans.append(path)
            return iterdir(path)

        with patch.object(Path, "iterdir", counted), patch("arctree.backup.execute_archive_job") as launch:
            self.assertEqual(0, self.run_backup())
            launch.assert_not_called()
        self.assertEqual([self.destination], scans)
        self.assertEqual(expected, state.read_bytes())
        self.assertEqual(expected, ArcTree.state_backup_path(state).read_bytes())

    def test_command_limit_failure_keeps_the_previous_archive_and_dry_run_changes_nothing(self):
        self.assertEqual(0, self.run_backup())
        old_archive = self.archive.read_bytes()
        self.archiver = replace(self.archiver, arguments=(*self.archiver.arguments, "x" * 32767))
        before = directory_snapshot(self.destination)
        validate = ArcTree.validate_command_length

        def windows_limit(command):
            with patch("arctree.backup.os", wraps=ArcTree.os) as operating_system:
                operating_system.name = "nt"
                validate(command)

        with patch("arctree.backup.validate_command_length", side_effect=windows_limit), patch("arctree.backup.subprocess.Popen") as launch:
            with self.assertRaises(ArcTree.ArcTreeError) as raised:
                self.run_backup(dry_run=True)
            self.assertEqual(107, raised.exception.return_code)
            self.assertEqual(before, directory_snapshot(self.destination))
            self.assertEqual(107, self.run_backup())
            launch.assert_not_called()
        self.assertEqual(old_archive, self.archive.read_bytes())
        self.assertFalse((self.destination / ArcTree.LOCK_FILENAME).exists())
        entry, = next(iter(ArcTree.load_backup_state(self.destination / ArcTree.STATE_FILENAME)["sources"].values())).values()
        self.assertTrue(entry["pending"])
        self.assertTrue(any("Windows command line is too long" in path.read_text(encoding="utf-8")
                            for path in self.destination.glob("*.Log")))

    def test_slash_conversion_keeps_unchanged_archives_skippable_without_rebuilding(self):
        nested = self.source / "Nested"
        nested.mkdir()
        (nested / "data.txt").write_text("nested", encoding="utf-8")

        def backup():
            return ArcTree.run_incremental_backup(self.source, self.destination, self.archiver,
                                                  Path(sys.executable), use_slash=True, invocation=["ArcTree.py"])

        with redirect_stdout(StringIO()), patch("arctree.backup.FULLWIDTH_SOLIDUS", "\N{DIVISION SLASH}"):
            self.assertEqual(0, backup())
        with redirect_stdout(StringIO()):
            self.assertEqual(0, RenameArchiveSlash.rename_archive_slash(self.destination))
        with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=AssertionError("unchanged archive rebuilt")):
            self.assertEqual(0, backup())
        self.assertTrue((self.destination / "Source\N{FULLWIDTH SOLIDUS}Nested.arc").exists())

    def test_legacy_state_is_upgraded_even_when_all_archives_are_skipped(self):
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        state = ArcTree.load_backup_state(state_path)
        state_path.write_text(json.dumps({"version": 1, "sources": state["sources"]}), encoding="utf-8")
        ArcTree.state_backup_path(state_path).unlink()
        warnings = StringIO()
        with redirect_stderr(warnings):
            code, report = self.preview()
        self.assertEqual(0, code)
        self.assertIn("[SKIP]", report)
        self.assertIn("STATE_UNPROTECTED", warnings.getvalue())
        with redirect_stderr(StringIO()), patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()
        self.assertEqual(2, ArcTree.load_backup_state(state_path)["version"])
        self.assertEqual(state_path.read_bytes(), ArcTree.state_backup_path(state_path).read_bytes())
        self.assertEqual((), ArcTree.read_backup_state(state_path).issues)

    def test_corrupt_primary_is_read_only_in_dry_run_and_repaired_by_backup(self):
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        damaged = json.loads(state_path.read_text(encoding="utf-8"))
        damaged["sources"] = {}
        state_path.write_text(json.dumps(damaged), encoding="utf-8")
        warnings = StringIO()
        with redirect_stderr(warnings):
            code, report = self.preview()
        self.assertEqual(0, code)
        self.assertIn("[SKIP]", report)
        self.assertIn("SHA-256 mismatch", warnings.getvalue())
        with redirect_stderr(StringIO()), patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()
        self.assertEqual((), ArcTree.read_backup_state(state_path).issues)
        self.assertEqual(state_path.read_bytes(), ArcTree.state_backup_path(state_path).read_bytes())

    def test_pending_state_is_checked_and_duplicated_before_the_archiver_starts(self):
        real_run = ArcTree.run_archiver

        def check_checkpoint(*args, **kwargs):
            state_path = self.destination / ".arctree-state.json"
            self.assertEqual(state_path.read_bytes(), ArcTree.state_backup_path(state_path).read_bytes())
            snapshot = ArcTree.read_backup_state(state_path)
            self.assertEqual((), snapshot.issues)
            entry = next(iter(next(iter(snapshot.state["sources"].values())).values()))
            self.assertTrue(entry["pending"])
            work = entry["work_directories"]
            directory, operation = next(reversed(work.items()))
            self.assertTrue((self.destination / directory).is_dir())
            self.assertEqual(self.archive.name, operation["archive"])
            return real_run(*args, **kwargs)

        with patch("arctree.backup.run_archiver", check_checkpoint):
            self.assertEqual(0, self.run_backup())

    def test_cleanup_preserves_the_last_successful_archive_and_allows_resuming_after_a_failed_update(self):
        self.assertEqual(0, self.run_backup())
        previous = self.archive.read_bytes()
        self.file.write_text("updated after failure", encoding="utf-8")
        with patch("arctree.backup.run_archiver", side_effect=OSError("archiver interrupted")):
            self.assertEqual(108, self.run_backup())
        state_path = self.destination / ArcTree.STATE_FILENAME
        entry = next(iter(next(iter(ArcTree.load_backup_state(state_path)["sources"].values())).values()))
        self.assertTrue(entry["pending"])
        self.assertTrue(any((self.destination / name).is_dir() for name in entry["work_directories"]))
        with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=AssertionError("native cleanup")):
            self.assertEqual(0, ArcTree.run_archive_cleanup(self.destination))
        self.assertEqual(previous, self.archive.read_bytes())
        self.assertEqual([], list(self.destination.glob(ArcTree.WORK_PREFIX + "*")))
        self.assertEqual(1, len(list(self.destination.glob(ArcTree.QUARANTINE_PREFIX + "*"))))
        self.assertEqual(0, self.run_backup())
        self.assertEqual(["updated after failure"], list(self.contents().values()))

    def test_obsolete_archive_removal_retains_work_ownership_until_cleanup(self):
        self.assertEqual(0, self.run_backup())
        self.file.write_text("updated after failure", encoding="utf-8")
        with patch("arctree.backup.run_archiver", side_effect=OSError("archiver interrupted")):
            self.assertEqual(108, self.run_backup())
        self.file.unlink()
        code, preview = self.preview()
        self.assertEqual(0, code)
        self.assertIn("retain PENDING state", preview)
        self.assertEqual(0, self.run_backup())
        self.assertFalse(self.archive.exists())
        state_path = self.destination / ArcTree.STATE_FILENAME
        entries = next(iter(ArcTree.load_backup_state(state_path)["sources"].values()))
        self.assertTrue(entries["."]["pending"])
        self.assertTrue(entries["."]["work_directories"])
        with redirect_stdout(StringIO()):
            self.assertEqual(0, ArcTree.run_archive_cleanup(self.destination))
        self.assertEqual({}, next(iter(ArcTree.load_backup_state(state_path)["sources"].values())))

    def test_unrecoverable_state_never_launches_archiver_or_deletes_archives(self):
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        for path in (state_path, ArcTree.state_backup_path(state_path)):
            path.write_text("{corrupt", encoding="utf-8")
        before = self.archive.read_bytes()
        with patch("arctree.backup.run_archiver") as launch, self.assertRaises(ArcTree.ArcTreeError) as raised:
            self.run_backup()
        self.assertEqual(108, raised.exception.return_code)
        launch.assert_not_called()
        self.assertEqual(before, self.archive.read_bytes())
        self.assertFalse((self.destination / ".arctree-state.lock").exists())
        self.assertEqual([], list(self.destination.glob(".arctree-work-*")))

    def test_failure_to_duplicate_pending_state_prevents_archiver_launch_and_forces_rebuild(self):
        self.assertEqual(0, self.run_backup())
        self.file.write_text("new data", encoding="utf-8")
        state_path = self.destination / ".arctree-state.json"
        real_replace = Path.replace

        def fail_primary(source, destination):
            if destination == state_path:
                raise PermissionError("primary locked")
            return real_replace(source, destination)

        old_archive = self.archive.read_bytes()
        with patch.object(Path, "replace", fail_primary), patch("arctree.backup.run_archiver") as launch, \
                self.assertRaises(ArcTree.ArcTreeError) as raised:
            self.run_backup()
        self.assertEqual(108, raised.exception.return_code)
        launch.assert_not_called()
        self.assertEqual(old_archive, self.archive.read_bytes())
        with redirect_stderr(StringIO()):
            code, report = self.preview()
        self.assertEqual(0, code)
        self.assertIn("[REBUILD]", report)
        self.assertIn("unfinished previous update", report)

    def preview(self, *, runner=None, **options):
        before = directory_snapshot(self.destination)
        output = StringIO()
        real_open = Path.open

        def read_only(path, mode="r", *args, **kwargs):
            if any(flag in mode for flag in "wax+"):
                raise AssertionError(f"Write during dry run: {path} ({mode})")
            return real_open(path, mode, *args, **kwargs)

        try:
            with redirect_stdout(output), patch.object(Path, "open", read_only), \
                    patch("arctree.backup.run_archiver") as launch, \
                    patch("arctree.backup.create_work_directory", side_effect=AssertionError("staging during dry run")), \
                    patch("arctree.backup.save_backup_state", side_effect=AssertionError("checkpoint during dry run")), \
                    patch.object(Path, "unlink", side_effect=AssertionError("deletion during dry run")):
                code = runner() if runner else ArcTree.run_incremental_backup(
                    self.source, self.destination, self.archiver, Path(sys.executable),
                    use_slash=False, invocation=["ArcTree.py", "--dry-run"], dry_run=True, **options)
        finally:
            launch.assert_not_called()
            self.assertEqual(before, directory_snapshot(self.destination))
        return code, output.getvalue()

    def test_dry_run_predicts_all_incremental_actions_and_preserves_untracked_archives(self):
        for name in ("Skip", "Update", "Rebuild", "Missing", "Pending", "Removed"):
            directory = self.source / name
            directory.mkdir()
            (directory / "data.txt").write_text("old", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        (self.source / "Update" / "added.txt").write_text("new", encoding="utf-8")
        (self.source / "Rebuild" / "data.txt").rename(self.source / "Rebuild" / "renamed.txt")
        (self.destination / "[Source][Missing].arc").unlink()
        (self.source / "Removed" / "data.txt").unlink()
        (self.source / "Removed").rmdir()
        (self.source / "New").mkdir()
        (self.source / "New" / "data.txt").write_text("new", encoding="utf-8")
        state_path = self.destination / ".arctree-state.json"
        state = ArcTree.load_backup_state(state_path)
        next(iter(state["sources"].values()))["Pending"]["pending"] = True
        ArcTree.save_backup_state(state_path, state)
        untracked = self.destination / "untracked.arc"
        untracked.write_bytes(b"keep")
        code, output = self.preview()
        self.assertEqual(0, code)
        for action, name in (("SKIP", "Skip"), ("UPDATE", "Update"), ("REBUILD", "Rebuild"),
                             ("CREATE", "Missing"), ("REBUILD", "Pending"), ("REMOVE", "Removed"),
                             ("CREATE", "New")):
            self.assertIn(f'[{action}] "{self.destination / f"[Source][{name}].arc"}"', output)
        self.assertIn("unfinished previous update", output)
        self.assertIn("added=1, changed=0, removed=0", output)
        self.assertIn("CREATE=2, UPDATE=1, REBUILD=2, SKIP=2, REMOVE=1; RC=0", output)
        self.assertNotIn(untracked.name, output)
        real_run = subprocess.run
        with patch("arctree.backup.run_archiver", wraps=real_run) as launch:
            self.assertEqual(0, self.run_backup())
        self.assertEqual(5, launch.call_count)
        self.assertFalse((self.destination / "[Source][Removed].arc").exists())
        self.assertEqual(b"keep", untracked.read_bytes())

    def test_dry_run_without_state_and_without_selected_files_creates_nothing(self):
        self.assertEqual([], list(self.destination.iterdir()))
        code, output = self.preview()
        self.assertEqual(0, code)
        self.assertIn(f'[CREATE] "{self.archive}"', output)
        self.file.unlink()
        code, output = self.preview()
        self.assertEqual(0, code)
        self.assertIn("CREATE=0, UPDATE=0, REBUILD=0, SKIP=0, REMOVE=0; RC=0", output)

    def test_normal_dry_run_previews_unmanaged_archives_without_enabling_state(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(0, ArcTree.run_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"]))
        self.assertFalse((self.destination / ".arctree-state.json").exists())
        code, output = self.preview(runner=lambda: ArcTree.run_backup(
            self.source, self.destination, self.archiver, Path(sys.executable),
            use_slash=False, invocation=["ArcTree.py"], dry_run=True))
        self.assertEqual(0, code)
        self.assertIn("dry run (normal)", output)
        self.assertIn(f'[UPDATE] "{self.archive}"', output)
        self.assertNotIn("[SKIP]", output)
        self.file.unlink()
        code, output = self.preview(runner=lambda: ArcTree.run_backup(
            self.source, self.destination, self.archiver, Path(sys.executable),
            use_slash=False, invocation=["ArcTree.py"], dry_run=True))
        self.assertEqual(0, code)
        self.assertIn("UPDATE=0", output)

    def test_mode_guard_rejects_normal_backup_and_preview_without_any_writes(self):
        self.assertEqual(0, self.run_backup())
        self.file.write_text("changed source", encoding="utf-8")
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), self.assertRaises(ArcTree.ArcTreeError) as raised:
                self.preview(runner=lambda: ArcTree.run_backup(
                    self.source, self.destination, self.archiver, Path(sys.executable),
                    use_slash=False, invocation=["ArcTree.py"], dry_run=dry_run))
            self.assertEqual(101, raised.exception.return_code)
            self.assertIn("--incremental", str(raised.exception))

    def test_mode_guard_applies_to_all_sources_and_formats_before_resolving_archiver(self):
        self.assertEqual(0, self.run_backup())
        other = self.root / "Other"
        other.mkdir()
        (other / "data.txt").write_text("other", encoding="utf-8")
        sources = self.root / "sources.lst"
        sources.write_text("Other\nSource\n", encoding="utf-8")
        another_format = replace(self.archiver, extension="another")
        for extra_options in ([], ["--dry-run"]):
            with self.subTest(options=extra_options), \
                    patch("arctree.backup.load_archiver_configs", return_value={"fake": another_format}), \
                    patch("arctree.backup.resolve_executable", side_effect=AssertionError("mode must be checked first")), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
                self.preview(runner=lambda: ArcTree.main([
                    "backup", f"@{sources}", str(self.destination), "--archiver", "fake", *extra_options]))
            self.assertEqual(101, raised.exception.code)

    def test_mode_guard_does_not_allow_empty_corrupt_or_unreadable_state_to_bypass_protection(self):
        state_path = self.destination / ".arctree-state.json"
        for contents in ('{"version": 1, "sources": {}}', "{invalid", ""):
            state_path.write_text(contents, encoding="utf-8")
            with self.subTest(contents=contents), \
                    patch("arctree.backup.load_backup_state", side_effect=AssertionError("mode check must not parse state")), \
                    self.assertRaises(ArcTree.ArcTreeError) as raised:
                self.preview(runner=lambda: ArcTree.run_backup(
                    self.source, self.destination, self.archiver, Path(sys.executable),
                    use_slash=False, invocation=["ArcTree.py"]))
            self.assertEqual(101, raised.exception.return_code)
        real_lstat = Path.lstat

        def unreadable_marker(path, *args, **kwargs):
            if path == state_path:
                raise PermissionError("unreadable marker")
            return real_lstat(path, *args, **kwargs)

        with patch.object(Path, "lstat", unreadable_marker), self.assertRaises(ArcTree.ArcTreeError) as raised:
            self.preview(runner=lambda: ArcTree.run_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"], dry_run=True))
        self.assertEqual(108, raised.exception.return_code)

    def test_mode_guard_rechecks_state_after_acquiring_the_normal_backup_lock(self):
        state_path = self.destination / ".arctree-state.json"
        lock_path = self.destination / ".arctree-state.lock"
        real_open = Path.open

        def another_backup_finished(path, mode="r", *args, **kwargs):
            if path == lock_path and mode == "x":
                ArcTree.save_backup_state(state_path, {"version": 1, "sources": {}})
            return real_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", another_backup_finished), \
                patch("arctree.backup.run_archiver") as launch, self.assertRaises(ArcTree.ArcTreeError) as raised:
            ArcTree.run_backup(self.source, self.destination, self.archiver, Path(sys.executable),
                               use_slash=False, invocation=["ArcTree.py"])
        self.assertEqual(101, raised.exception.return_code)
        launch.assert_not_called()
        self.assertEqual({state_path, ArcTree.state_backup_path(state_path)}, set(self.destination.iterdir()))

    def test_normal_backup_shares_the_lock_and_can_be_adopted_by_incremental_backup(self):
        lock_path = self.destination / ".arctree-state.lock"
        real_run = subprocess.run

        def locked_launch(*args, **kwargs):
            self.assertTrue(lock_path.is_file())
            for runner in (ArcTree.run_backup, ArcTree.run_incremental_backup):
                with self.assertRaises(ArcTree.ArcTreeError) as raised:
                    runner(self.source, self.destination, self.archiver, Path(sys.executable),
                           use_slash=False, invocation=["ArcTree.py"])
                self.assertEqual(108, raised.exception.return_code)
            self.assertTrue(lock_path.is_file())
            return real_run(*args, **kwargs)

        with redirect_stdout(StringIO()), patch("arctree.backup.run_archiver", side_effect=locked_launch):
            self.assertEqual(0, ArcTree.run_backup(
                self.source, self.destination, self.archiver, Path(sys.executable),
                use_slash=False, invocation=["ArcTree.py"]))
        self.assertFalse(lock_path.exists())
        self.assertFalse((self.destination / ".arctree-state.json").exists())
        self.assertEqual(0, self.run_backup())
        self.assertTrue((self.destination / ".arctree-state.json").is_file())
        with patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()

    def test_mode_guard_preserves_an_existing_lock_when_state_does_not_exist(self):
        lock = self.destination / ".arctree-state.lock"
        lock.write_text("another backup", encoding="utf-8")
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), self.assertRaises(ArcTree.ArcTreeError) as raised:
                self.preview(runner=lambda: ArcTree.run_backup(
                    self.source, self.destination, self.archiver, Path(sys.executable),
                    use_slash=False, invocation=["ArcTree.py"], dry_run=dry_run))
            self.assertEqual(108, raised.exception.return_code)

    def test_dry_run_uses_hashes_fft_and_forced_rebuild_decisions(self):
        import os
        self.assertEqual(0, self.run_backup(verify_content=True))
        original = self.file.stat()
        self.file.write_text("other", encoding="utf-8")
        os.utime(self.file, ns=(original.st_atime_ns, original.st_mtime_ns))
        code, output = self.preview(verify_content=True)
        self.assertEqual(0, code)
        self.assertIn("[REBUILD]", output)
        self.assertIn("changed=1", output)
        self.assertEqual(0, self.run_backup())
        for path in (self.file, self.archive):
            value = path.stat()
            os.utime(path, ns=(value.st_atime_ns, value.st_mtime_ns + 1_500_000_000))
        for options, action in (({}, "REBUILD"), ({"fft": True}, "SKIP"),
                                ({"fft": True, "rebuild": True}, "REBUILD")):
            with self.subTest(options=options):
                code, output = self.preview(**options)
                self.assertEqual(0, code)
                self.assertIn(f"[{action}]", output)

    def test_dry_run_rejects_lock_invalid_state_and_ownership_conflicts_without_writes(self):
        self.assertEqual(0, self.run_backup())
        lock = self.destination / ".arctree-state.lock"
        lock.write_text("another backup", encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError) as raised:
            self.preview()
        self.assertEqual(108, raised.exception.return_code)
        lock.unlink()
        state_path = self.destination / ".arctree-state.json"
        original = state_path.read_bytes()
        state_path.write_text("{invalid", encoding="utf-8")
        ArcTree.state_backup_path(state_path).write_text("{invalid", encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError):
            self.preview()
        state_path.write_bytes(original)
        ArcTree.state_backup_path(state_path).write_bytes(original)
        state = ArcTree.load_backup_state(state_path)
        state["sources"]["another scope"] = {".": {"archive": self.archive.name}}
        ArcTree.save_backup_state(state_path, state)
        with self.assertRaises(ArcTree.ArcTreeError):
            self.preview()

    def test_dry_run_refuses_obsolete_cleanup_if_source_changes_or_cannot_be_read(self):
        self.assertEqual(0, self.run_backup())
        self.file.unlink()
        real_jobs = ArcTree.iter_archive_jobs
        scans = 0

        def change_source(*args, **kwargs):
            nonlocal scans
            scans += 1
            if scans == 2:
                # Model a file appearing after the inventory without modifying
                # the read-only fixture through the patched file APIs.
                return iter([(ArcTree.ArchiveJob(self.source, self.archive, "*"), "")])
            return real_jobs(*args, **kwargs)

        with patch("arctree.backup.iter_archive_jobs", side_effect=change_source), \
                patch("arctree.backup.file_snapshot", return_value={"new.txt": {"size": 1, "mtime_ns": 1}}):
            code, output = self.preview()
        self.assertEqual(109, code)
        self.assertNotIn("[REMOVE]", output)
        with patch.object(Path, "walk", side_effect=PermissionError("unreadable subtree")), \
                self.assertRaises(ArcTree.ArcTreeError):
            self.preview()

    def test_cli_dry_run_supports_source_lists_and_ignores_and_rejects_export(self):
        extra = self.root / "Other"
        extra.mkdir()
        (extra / "file.txt").write_text("other", encoding="utf-8")
        (self.source / "ignored.tmp").write_text("ignore", encoding="utf-8")
        ignored = self.source / "Ignored"
        ignored.mkdir()
        (ignored / "file.txt").write_text("ignore", encoding="utf-8")
        (self.source / ".arctreeignore").write_text("*.tmp\nIgnored/\n", encoding="utf-8")
        source_list = self.root / "sources.lst"
        source_list.write_text("Source\nOther\n", encoding="utf-8")
        arguments = ["backup", f"@{source_list}", str(self.destination), "--archiver", "fake",
                     "--square", "--incremental", "--dry-run"]
        with patch("arctree.backup.load_archiver_configs", return_value={"fake": self.archiver}), \
                patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)):
            code, output = self.preview(runner=lambda: ArcTree.main(arguments))
        self.assertEqual(0, code)
        self.assertIn(f'[CREATE] "{self.archive}"', output)
        self.assertIn(f'[CREATE] "{self.destination / "[Other].arc"}"', output)
        self.assertNotIn("[Source][Ignored].arc", output)
        self.assertIn("1 file", output)
        exported = self.root / "exported.json"
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.preview(runner=lambda: ArcTree.main(["backup", "--dry-run", "--export-config", str(exported)]))
        self.assertEqual(101, raised.exception.code)
        self.assertFalse(exported.exists())
        with patch("arctree.backup.load_archiver_configs", return_value={"fake": self.archiver}), \
                patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)), \
                patch.object(Path, "walk", side_effect=PermissionError("unreadable subtree")), \
                redirect_stderr(StringIO()), self.assertRaises(SystemExit) as raised:
            self.preview(runner=lambda: ArcTree.main([
                "backup", str(self.source), str(self.destination), "--archiver", "fake", "--dry-run"]))
        self.assertEqual(108, raised.exception.code)

    def test_repeat_skips_archiver_and_preserves_archive(self):
        self.assertEqual(0, self.run_backup())
        stat = self.archive.stat()
        with patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()
        self.assertEqual(stat.st_mtime_ns, self.archive.stat().st_mtime_ns)

    def test_status_reads_real_checkpoint_and_shows_only_untracked_archives(self):
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        state = state_path.read_bytes()
        with redirect_stdout(StringIO()):
            self.assertEqual(0, ArcTree.main(["status", str(self.destination)]))
        legacy = self.destination / "legacy.arc"
        legacy.write_bytes(b"old archive")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(1, ArcTree.main(["status", str(self.destination)]))
        self.assertIn("[UNTRACKED]", output.getvalue())
        self.assertIn("legacy.arc", output.getvalue())
        self.assertNotIn(self.archive.name, output.getvalue())
        self.assertEqual(state, state_path.read_bytes())

    def test_fft_skips_rounded_source_and_archive_without_resetting_state(self):
        import os
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        original_state = state_path.read_bytes()
        for path in (self.file, self.archive):
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_500_000_000))
        with patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup(fft=True))
        launch.assert_not_called()
        self.assertEqual(original_state, state_path.read_bytes())
        # Strict mode still notices the difference; enabling FFT didn't move the baseline.
        with patch("arctree.backup.run_archiver", wraps=subprocess.run) as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_called_once()

    def test_fft_does_not_hide_changes_during_archiving(self):
        import os
        real_run = ArcTree.run_archiver
        def change_timestamp(*args, **kwargs):
            result = real_run(*args, **kwargs)
            stat = self.file.stat()
            os.utime(self.file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
            return result
        with patch("arctree.backup.run_archiver", side_effect=change_timestamp):
            self.assertEqual(109, self.run_backup(fft=True))
        self.assertFalse(self.archive.exists())

    def test_state_lock_after_archive_replacement_leaves_no_work_directory(self):
        real_replace = Path.replace
        attempts = 0

        def locked_checkpoint(source, destination):
            nonlocal attempts
            if destination.name == ".arctree-state.json":
                attempts += 1
                if attempts in (2, 3):
                    error = OSError("state file in use")
                    error.winerror = 32
                    raise error
            return real_replace(source, destination)

        with patch.object(Path, "replace", locked_checkpoint), patch("arctree.backup.time.sleep"):
            self.assertEqual(0, self.run_backup())
        self.assertEqual(4, attempts)
        self.assertEqual([], list(self.destination.glob(".arctree-work-*")))
        self.assertEqual(["first"], list(self.contents().values()))
        with patch("arctree.backup.run_archiver") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()

    def test_add_modify_delete_and_rename(self):
        self.assertEqual(0, self.run_backup())
        extra = self.source / "extra.txt"
        extra.write_text("added", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        self.assertEqual(2, len(self.contents()))
        self.file.write_text("modified content", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        self.assertIn("modified content", self.contents().values())
        extra.unlink()
        self.assertEqual(0, self.run_backup())
        self.assertEqual(1, len(self.contents()))
        self.file.rename(self.source / "renamed.txt")
        self.assertEqual(0, self.run_backup())
        self.assertTrue(all("renamed.txt" in name for name in self.contents()))

    def test_empty_removed_and_excluded_directories_remove_archives(self):
        nested = self.source / "Nested"
        nested.mkdir()
        (nested / "nested.txt").write_text("nested", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        nested_archive = self.destination / "[Source][Nested].arc"
        self.assertTrue(nested_archive.exists())
        (nested / "nested.txt").unlink()
        nested.rmdir()
        self.file.unlink()
        self.assertEqual(0, self.run_backup())
        self.assertFalse(nested_archive.exists())
        self.assertFalse(self.archive.exists())

    def test_exclusion_change_rebuilds_without_excluded_files(self):
        extra = self.source / "extra.tmp"
        extra.write_text("excluded later", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        ignore = self.root / "ignore"
        ignore.write_text("*.tmp", encoding="utf-8")
        self.assertEqual(0, self.run_backup(ignore_rules=ArcTree.load_ignore_rules(ignore)))
        self.assertEqual(1, len(self.contents()))

    def test_missing_or_tampered_archive_rebuilt(self):
        self.assertEqual(0, self.run_backup())
        self.archive.unlink()
        self.assertEqual(0, self.run_backup())
        self.archive.write_text('{"unwanted": "entry"}', encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        self.assertNotIn("unwanted", self.contents())

    def test_rebuild_and_settings_change_launch_archiver(self):
        from dataclasses import replace
        self.assertEqual(0, self.run_backup())
        self.assertEqual(0, self.run_backup(rebuild=True))
        # Changing a command parameter safely replaces an existing archive.
        self.archiver = replace(self.archiver, arguments=("-c", self.archiver.arguments[1] + "; pass"))
        self.assertEqual(0, self.run_backup())

    def test_hash_detects_same_size_and_timestamp_change(self):
        import os
        self.assertEqual(0, self.run_backup(verify_content=True, fft=True))
        stat = self.file.stat()
        self.file.write_text("other", encoding="utf-8")
        os.utime(self.file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(0, self.run_backup(verify_content=True, fft=True))
        self.assertEqual(["other"], list(self.contents().values()))

    def test_archiver_failure_retains_old_archive_and_retries(self):
        self.assertEqual(0, self.run_backup())
        old = self.archive.read_bytes()
        self.file.write_text("changed", encoding="utf-8")
        with patch("arctree.backup.run_archiver", return_value=subprocess.CompletedProcess([], 2)):
            self.assertEqual(2, self.run_backup())
        self.assertEqual(old, self.archive.read_bytes())
        self.assertEqual(0, self.run_backup())
        self.assertEqual(["changed"], list(self.contents().values()))

    def test_ctrl_c_keeps_previous_archive_and_pending_recovery_state_then_releases_lock(self):
        self.assertEqual(0, self.run_backup())
        previous = self.archive.read_bytes()
        self.file.write_text("updated before interrupt", encoding="utf-8")

        def interrupt(*args, **kwargs):
            signal.raise_signal(signal.SIGINT)

        errors = StringIO()
        with patch("arctree.backup.run_archiver", interrupt), patch("arctree.backup.main", side_effect=lambda argv: self.run_backup()), \
                redirect_stderr(errors):
            self.assertEqual(130, ArcTree.run_cli([]))
        self.assertEqual(previous, self.archive.read_bytes())
        state_path = self.destination / ArcTree.STATE_FILENAME
        state = ArcTree.load_backup_state(state_path)
        entry = next(iter(state["sources"].values()))["."]
        self.assertTrue(entry["pending"])
        self.assertTrue(any((self.destination / name).is_dir() for name in entry["work_directories"]))
        self.assertEqual(state_path.read_bytes(), ArcTree.state_backup_path(state_path).read_bytes())
        self.assertFalse((self.destination / ".arctree-state.lock").exists())
        self.assertNotIn("Traceback", errors.getvalue())
        self.assertEqual(0, self.run_backup())
        self.assertEqual(["updated before interrupt"], list(self.contents().values()))

    def test_source_changes_during_archiving_retains_old_archive(self):
        self.assertEqual(0, self.run_backup())
        old = self.archive.read_bytes()
        self.file.write_text("before", encoding="utf-8")
        real_run = ArcTree.run_archiver
        def mutate(*args, **kwargs):
            result = real_run(*args, **kwargs)
            self.file.write_text("after", encoding="utf-8")
            return result
        with patch("arctree.backup.run_archiver", side_effect=mutate):
            self.assertEqual(109, self.run_backup())
        self.assertEqual(old, self.archive.read_bytes())
        self.assertEqual(0, self.run_backup())

    def test_walk_failure_does_not_delete_old_archives(self):
        self.assertEqual(0, self.run_backup())
        old = self.archive.read_bytes()
        with patch.object(Path, "walk", side_effect=PermissionError("unreadable")):
            with self.assertRaises(ArcTree.ArcTreeError):
                self.run_backup()
        self.assertEqual(old, self.archive.read_bytes())

    def test_lock_and_invalid_state_are_reported(self):
        lock = self.destination / ".arctree-state.lock"
        lock.touch()
        with self.assertRaises(ArcTree.ArcTreeError):
            self.run_backup()
        self.assertTrue(lock.exists())
        lock.unlink()
        (self.destination / ".arctree-state.json").write_text("{invalid", encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError):
            self.run_backup()
        self.assertFalse(lock.exists())

    def test_successful_folder_is_checkpointed_before_later_failure(self):
        nested = self.source / "Nested"
        nested.mkdir()
        (nested / "nested.txt").write_text("nested", encoding="utf-8")
        real_run = ArcTree.run_archiver
        calls = 0
        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                return subprocess.CompletedProcess([], 2)
            return real_run(*args, **kwargs)
        with patch("arctree.backup.run_archiver", side_effect=fail_second):
            self.assertEqual(2, self.run_backup())
        with patch("arctree.backup.run_archiver", wraps=real_run) as launch:
            self.assertEqual(0, self.run_backup())
        self.assertEqual(1, launch.call_count)
        self.assertIn("Nested", launch.call_args.args[0][-1])

    def test_no_output_is_not_marked_successful(self):
        with patch("arctree.backup.run_archiver", return_value=subprocess.CompletedProcess([], 0)):
            self.assertEqual(106, self.run_backup())
        self.assertFalse(self.archive.exists())
        self.assertEqual(0, self.run_backup())

    def test_new_tree_contents_prevent_obsolete_archive_cleanup(self):
        nested = self.source / "Nested"
        nested.mkdir()
        nested_file = nested / "nested.txt"
        nested_file.write_text("nested", encoding="utf-8")
        self.assertEqual(0, self.run_backup())
        nested_archive = self.destination / "[Source][Nested].arc"
        nested_file.unlink()
        self.file.write_text("changed", encoding="utf-8")
        real_run = ArcTree.run_archiver
        def add_file(*args, **kwargs):
            result = real_run(*args, **kwargs)
            nested_file.write_text("new content", encoding="utf-8")
            return result
        with patch("arctree.backup.run_archiver", side_effect=add_file):
            self.assertEqual(109, self.run_backup())
        self.assertTrue(nested_archive.exists())

    def test_unsafe_state_filename_is_rejected(self):
        state = {"version": 1, "sources": {"source": {".": {"archive": "../outside.rar"}}}}
        (self.destination / ".arctree-state.json").write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError):
            self.run_backup()

    def test_cli_incremental_and_implicit_modes(self):
        self.assertEqual(0, self.run_backup())
        for option in ("--incremental", "--rebuild", "--verify-content", "--fft", "--group-size"):
            with self.subTest(option=option), patch("arctree.backup.resolve_executable", return_value=Path(sys.executable)), patch("arctree.backup.run_incremental_backup", return_value=0) as backup:
                option_arguments = [option, "100MB"] if option == "--group-size" else [option]
                self.assertEqual(0, ArcTree.main(["backup", str(self.source), str(self.destination), *option_arguments]))
                backup.assert_called_once()
                self.assertEqual(option == "--rebuild", backup.call_args.kwargs["rebuild"])
                self.assertEqual(option == "--verify-content", backup.call_args.kwargs["verify_content"])
                self.assertEqual(option == "--fft", backup.call_args.kwargs["fft"])

    def test_split_volume_replacement_and_rollback(self):
        target = self.destination / "test.rar"
        old1 = self.destination / "test.part1.rar"
        old2 = self.destination / "test.part2.rar"
        old1.write_text("old1")
        old2.write_text("old2")
        unrelated = self.destination / "test.part-not-a-volume.rar"
        unrelated.write_text("keep")
        staged = self.root / "stage"
        staged.mkdir()
        rollback = self.root / "rollback"
        rollback.mkdir()
        new1 = staged / old1.name
        new1.write_text("new1")
        index = ArcTree.ArchiveIndex(self.destination)
        real_replace = Path.replace
        def fail_new(path, destination):
            if path == new1:
                raise PermissionError("promotion failed")
            return real_replace(path, destination)
        with patch.object(Path, "replace", fail_new):
            with self.assertRaises(PermissionError):
                ArcTree.promote_archive(staged / "test.rar", target, rollback, index)
        self.assertEqual([old1, old2], ArcTree.find_archive_artifacts(target, index))
        self.assertEqual("old1", old1.read_text())
        self.assertEqual("old2", old2.read_text())
        ArcTree.promote_archive(staged / "test.rar", target, rollback, index)
        self.assertEqual([old1], ArcTree.find_archive_artifacts(target, index))
        self.assertNotIn(old2.name, index.names)
        self.assertEqual("new1", old1.read_text())
        self.assertFalse(old2.exists())
        self.assertEqual("keep", unrelated.read_text())


if __name__ == "__main__":
    unittest.main()
