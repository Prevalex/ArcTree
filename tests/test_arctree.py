from __future__ import annotations

import json
import sys
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import ArcTree


class ConfigTests(unittest.TestCase):
    def test_default_config_loads_all_archivers(self) -> None:
        archivers = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)

        self.assertEqual({"zip", "rar", "7z"}, archivers.keys())
        self.assertIn("-v4294963200b", archivers["rar"].arguments)
        self.assertIsNone(archivers["7z"].nothing_to_do_code)
        self.assertEqual("Nothing to do!", archivers["zip"].exit_codes[8])


    def test_missing_config_uses_built_in_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archivers = ArcTree.load_archiver_configs(Path(directory) / "missing.json")
        self.assertEqual({"zip", "rar", "7z"}, archivers.keys())
        self.assertIn("-v4294963200b", archivers["rar"].arguments)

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
            with patch("ArcTree.run_backup") as backup, redirect_stdout(StringIO()):
                self.assertEqual(0, ArcTree.main(["--export-config", str(config_path)]))
            backup.assert_not_called()
            self.assertEqual(ArcTree.DEFAULT_CONFIG, json.loads(config_path.read_text(encoding="utf-8")))
            self.assertEqual(
                ArcTree.load_archiver_configs(config_path),
                ArcTree.load_archiver_configs(Path(directory) / "missing.json"),
            )

    def test_export_default_path_and_preserve_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "ArcTree.json"
            with patch("ArcTree.DEFAULT_CONFIG_PATH", config_path), redirect_stdout(StringIO()):
                self.assertEqual(0, ArcTree.main(["--export-config"]))
            config_path.write_text("custom content", encoding="utf-8")
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.export_config(config_path)
            self.assertEqual("custom content", config_path.read_text(encoding="utf-8"))

    def test_export_write_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ArcTree.ArcTreeError):
                ArcTree.export_config(Path(directory) / "missing" / "config.json")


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
            self.assertEqual(".\\Source\\keep.txt", command[-1])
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
            with patch("ArcTree.resolve_executable", return_value=Path(sys.executable)), patch("ArcTree.run_backup", return_value=0) as backup:
                self.assertEqual(0, ArcTree.main([str(source), str(destination), "--exclude-from", str(common)]))
            self.assertEqual(2, len(backup.call_args.kwargs["ignore_rules"]))

    def test_help_describes_source_lists(self) -> None:
        help_text = ArcTree.create_argument_parser().format_help()
        self.assertIn("@listfile", help_text)
        self.assertIn("@backup.lst", help_text)


class ArgumentParserTests(unittest.TestCase):
    def test_slash_naming_is_the_default(self) -> None:
        arguments = ArcTree.create_argument_parser().parse_args(["Source", "Backup"])

        self.assertTrue(arguments.use_slash)

    def test_square_naming_options(self) -> None:
        parser = ArcTree.create_argument_parser()

        for option in ("-b", "--square", "--square-brackets", "--square_brackets"):
            with self.subTest(option=option):
                arguments = parser.parse_args(["Source", "Backup", option])
                self.assertFalse(arguments.use_slash)

    def test_legacy_slash_options_remain_accepted(self) -> None:
        parser = ArcTree.create_argument_parser()

        for option in ("-s", "--slash"):
            with self.subTest(option=option):
                arguments = parser.parse_args(["Source", "Backup", option])
                self.assertTrue(arguments.use_slash)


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
                f"Source{ArcTree.DIVISION_SLASH}One{ArcTree.DIVISION_SLASH}Two",
                ArcTree.archive_name(source, nested, use_slash=True),
            )

    def test_skip_markers_keep_legacy_meaning(self) -> None:
        directory = Path("example")

        self.assertEqual("[:._]", ArcTree.directory_skip_marker(directory, []))
        self.assertEqual(
            "[:..]",
            ArcTree.directory_skip_marker(directory, ["Desktop.ini", "THUMBS.DB"]),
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
                patch("ArcTree.resolve_executable") as resolve_executable,
                patch("ArcTree.run_backup") as run_backup,
                self.assertRaises(SystemExit) as context,
                redirect_stdout(StringIO()),
                patch("sys.stderr", StringIO()),
            ):
                ArcTree.main([f"@{source_list}", str(destination)])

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
                    "ArcTree.resolve_executable",
                    return_value=Path(sys.executable),
                ),
                patch("ArcTree.run_backup", side_effect=[0, 7]) as run_backup,
                redirect_stdout(StringIO()),
            ):
                return_code = ArcTree.main([f"@{source_list}", str(destination)])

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


class StateWriteTests(unittest.TestCase):
    def test_transient_windows_locks_are_retried(self):
        for code in (32, 33):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "state.json"
                path.write_text("old", encoding="utf-8")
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

                with patch.object(Path, "replace", briefly_locked), patch("ArcTree.time.sleep") as sleep:
                    ArcTree.save_backup_state(path, {"version": 1})
                self.assertEqual(3, attempts)
                self.assertEqual(2, sleep.call_count)
                self.assertEqual({"version": 1}, json.loads(path.read_text()))
                self.assertEqual([path], list(Path(directory).iterdir()))

    def test_persistent_lock_is_bounded_and_keeps_old_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("old", encoding="utf-8")
            error = OSError("locked")
            error.winerror = 32
            with patch.object(Path, "replace", side_effect=error) as replace, patch("ArcTree.time.sleep") as sleep:
                with self.assertRaises(OSError):
                    ArcTree.save_backup_state(path, {"version": 1})
            self.assertEqual(8, replace.call_count)
            self.assertEqual(7, sleep.call_count)
            self.assertEqual("old", path.read_text())
            self.assertEqual([path], list(Path(directory).iterdir()))

    def test_other_errors_are_not_retried(self):
        with patch.object(Path, "replace", side_effect=PermissionError("denied")), patch("ArcTree.time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                ArcTree.replace_with_retry(Path("source"), Path("destination"))
        sleep.assert_not_called()


class IncrementalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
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

    def test_repeat_skips_archiver_and_preserves_archive(self):
        self.assertEqual(0, self.run_backup())
        stat = self.archive.stat()
        with patch("ArcTree.subprocess.run") as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_not_called()
        self.assertEqual(stat.st_mtime_ns, self.archive.stat().st_mtime_ns)

    def test_fft_skips_rounded_source_and_archive_without_resetting_state(self):
        import os
        self.assertEqual(0, self.run_backup())
        state_path = self.destination / ".arctree-state.json"
        original_state = state_path.read_bytes()
        for path in (self.file, self.archive):
            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_500_000_000))
        with patch("ArcTree.subprocess.run") as launch:
            self.assertEqual(0, self.run_backup(fft=True))
        launch.assert_not_called()
        self.assertEqual(original_state, state_path.read_bytes())
        # Strict mode still notices the difference; enabling FFT didn't move the baseline.
        with patch("ArcTree.subprocess.run", wraps=subprocess.run) as launch:
            self.assertEqual(0, self.run_backup())
        launch.assert_called_once()

    def test_fft_does_not_hide_changes_during_archiving(self):
        import os
        real_run = ArcTree.subprocess.run
        def change_timestamp(*args, **kwargs):
            result = real_run(*args, **kwargs)
            stat = self.file.stat()
            os.utime(self.file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
            return result
        with patch("ArcTree.subprocess.run", side_effect=change_timestamp):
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

        with patch.object(Path, "replace", locked_checkpoint), patch("ArcTree.time.sleep"):
            self.assertEqual(0, self.run_backup())
        self.assertEqual(4, attempts)
        self.assertEqual([], list(self.destination.glob(".arctree-work-*")))
        self.assertEqual(["first"], list(self.contents().values()))
        with patch("ArcTree.subprocess.run") as launch:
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
        with patch("ArcTree.subprocess.run", return_value=subprocess.CompletedProcess([], 2)):
            self.assertEqual(2, self.run_backup())
        self.assertEqual(old, self.archive.read_bytes())
        self.assertEqual(0, self.run_backup())
        self.assertEqual(["changed"], list(self.contents().values()))

    def test_source_changes_during_archiving_retains_old_archive(self):
        self.assertEqual(0, self.run_backup())
        old = self.archive.read_bytes()
        self.file.write_text("before", encoding="utf-8")
        real_run = ArcTree.subprocess.run
        def mutate(*args, **kwargs):
            result = real_run(*args, **kwargs)
            self.file.write_text("after", encoding="utf-8")
            return result
        with patch("ArcTree.subprocess.run", side_effect=mutate):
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
        real_run = ArcTree.subprocess.run
        calls = 0
        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                return subprocess.CompletedProcess([], 2)
            return real_run(*args, **kwargs)
        with patch("ArcTree.subprocess.run", side_effect=fail_second):
            self.assertEqual(2, self.run_backup())
        with patch("ArcTree.subprocess.run", wraps=real_run) as launch:
            self.assertEqual(0, self.run_backup())
        self.assertEqual(1, launch.call_count)
        self.assertIn("Nested", launch.call_args.args[0][-1])

    def test_no_output_is_not_marked_successful(self):
        with patch("ArcTree.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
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
        real_run = ArcTree.subprocess.run
        def add_file(*args, **kwargs):
            result = real_run(*args, **kwargs)
            nested_file.write_text("new content", encoding="utf-8")
            return result
        with patch("ArcTree.subprocess.run", side_effect=add_file):
            self.assertEqual(109, self.run_backup())
        self.assertTrue(nested_archive.exists())

    def test_unsafe_state_filename_is_rejected(self):
        state = {"version": 1, "sources": {"source": {".": {"archive": "../outside.rar"}}}}
        (self.destination / ".arctree-state.json").write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(ArcTree.ArcTreeError):
            self.run_backup()

    def test_cli_incremental_and_implicit_modes(self):
        for option in ("--incremental", "--rebuild", "--verify-content", "--fft"):
            with self.subTest(option=option), patch("ArcTree.resolve_executable", return_value=Path(sys.executable)), patch("ArcTree.run_incremental_backup", return_value=0) as backup:
                self.assertEqual(0, ArcTree.main([str(self.source), str(self.destination), option]))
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
        real_replace = Path.replace
        def fail_new(path, destination):
            if path == new1:
                raise PermissionError("promotion failed")
            return real_replace(path, destination)
        with patch.object(Path, "replace", fail_new):
            with self.assertRaises(PermissionError):
                ArcTree.promote_archive(staged / "test.rar", target, rollback)
        self.assertEqual("old1", old1.read_text())
        self.assertEqual("old2", old2.read_text())
        ArcTree.promote_archive(staged / "test.rar", target, rollback)
        self.assertEqual("new1", old1.read_text())
        self.assertFalse(old2.exists())
        self.assertEqual("keep", unrelated.read_text())


if __name__ == "__main__":
    unittest.main()
