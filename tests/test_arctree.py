from __future__ import annotations

import json
import sys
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


if __name__ == "__main__":
    unittest.main()
