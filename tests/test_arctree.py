from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import ArcTree


class ConfigTests(unittest.TestCase):
    def test_default_config_loads_all_archivers(self) -> None:
        archivers = ArcTree.load_archiver_configs(ArcTree.DEFAULT_CONFIG_PATH)

        self.assertEqual({"zip", "rar", "7z"}, archivers.keys())
        self.assertIn("-v4294963200b", archivers["rar"].arguments)
        self.assertIsNone(archivers["7z"].nothing_to_do_code)
        self.assertEqual("Nothing to do!", archivers["zip"].exit_codes[8])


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
