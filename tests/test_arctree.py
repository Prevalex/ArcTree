from __future__ import annotations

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
