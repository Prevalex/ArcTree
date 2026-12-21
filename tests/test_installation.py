"""Run the opt-in pip test with ARCTREE_TEST_INSTALL=1; it downloads build tools and the tar-zst extra."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
import venv
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from arctree import rename_slash as RenameArchiveSlash
from arctree import backup, repack, updates


class UpdateOptionTests(unittest.TestCase):
    def test_update_options_are_standalone_and_never_consume_archive_paths(self):
        with patch.object(updates, "updater_location") as locate, redirect_stderr(StringIO()):
            for tool in (backup, repack):
                for args in (["--check-update", "--update"], ["--update", "source", "target"],
                             ["--version", "--update"], ["--version", "source", "target"],
                             ["-V", "source", "target"], ["-v"], ["-V", "backup", "--dry-run"]):
                    with self.subTest(tool=tool.__name__, args=args), self.assertRaises(SystemExit) as error:
                        tool.main(args)
                    self.assertEqual(2, error.exception.code)
            locate.assert_not_called()

    def test_standalone_flags_are_listed_as_options_in_root_help(self):
        for tool in (backup, repack):
            help_text = tool.create_argument_parser().format_help()
            options = help_text.partition("\noptions:\n")[2]
            for flag in ("-V, --version", "--check-update", "--update"):
                with self.subTest(tool=tool.__name__, flag=flag):
                    self.assertRegex(options, rf"(?m)^  {flag}\s")

    def test_each_command_returns_the_updater_exit_code(self):
        with patch.object(updates, "dispatch", return_value=37) as dispatch:
            for tool in (backup, repack):
                for flag in ("--check-update", "--update"):
                    self.assertEqual(37, tool.main([flag]))
                    dispatch.assert_called_with([flag])


class RenameEntryPointTests(unittest.TestCase):
    def test_console_entry_point_returns_the_workflow_exit_code(self):
        with patch.object(RenameArchiveSlash, "main", return_value=17) as main:
            self.assertEqual(17, RenameArchiveSlash.run_cli(["--dry-run", "destination"]))
        main.assert_called_once_with(["--dry-run", "destination"])

    def test_console_interrupt_returns_130_and_restores_the_signal_handler(self):
        signum = getattr(signal, "SIGBREAK", None)
        previous = signal.getsignal(signum) if signum is not None else None
        errors = StringIO()
        with patch.object(RenameArchiveSlash, "main", side_effect=KeyboardInterrupt), redirect_stderr(errors):
            self.assertEqual(130, RenameArchiveSlash.run_cli([]))
        self.assertIn("RC=130", errors.getvalue())
        if signum is not None:
            self.assertEqual(previous, signal.getsignal(signum))


@unittest.skipUnless(os.environ.get("ARCTREE_TEST_INSTALL") == "1", "Set ARCTREE_TEST_INSTALL=1 for the isolated pip installation test")
class EditableInstallationTests(unittest.TestCase):
    def test_editable_commands_work_outside_the_checkout_and_tar_zst_is_optional(self):
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="arctree-install-") as temporary:
            root = Path(temporary)
            environment = root / "venv"
            venv.EnvBuilder(with_pip=True).create(environment)
            scripts = environment / ("Scripts" if os.name == "nt" else "bin")
            python = scripts / ("python.exe" if os.name == "nt" else "python")
            child_env = {key: value for key, value in os.environ.items() if key.upper() not in ("PYTHONPATH", "PYTHONHOME")}
            child_env["PYTHONUTF8"] = "1"

            def run(*command, expected=0):
                result = subprocess.run([str(item) for item in command], cwd=root, env=child_env,
                                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
                self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
                return result

            def cli(name, *arguments, expected=0):
                command = scripts / (name + ".exe" if os.name == "nt" else name)
                return run(command, *arguments, expected=expected)

            run(python, "-m", "pip", "install", "--disable-pip-version-check", repository)
            self.assertRegex(cli("arctree", "--version").stdout.strip(), r"^ArcTree \S+ \(Python, pip\)$")
            installation = run(python, "-m", "pip", "install", "--disable-pip-version-check", "-v", "-e", repository)
            self.assertNotIn("Please be careful with folders in your working directory", installation.stdout + installation.stderr)
            (root / "arctree").mkdir()
            probe = run(python, "-c", "import importlib.util, json; from arctree import backup, repack, archive_common; "
                        "print(json.dumps({'tree': backup.__file__, 'repack': repack.__file__, "
                        "'config': str(archive_common.DEFAULT_CONFIG_PATH), "
                        "'zstandard': importlib.util.find_spec('zstandard') is not None}))")
            installed = json.loads(probe.stdout)
            self.assertEqual(repository / "src" / "arctree" / "backup.py", Path(installed["tree"]).resolve())
            self.assertEqual(repository / "src" / "arctree" / "repack.py", Path(installed["repack"]).resolve())
            self.assertEqual(repository / "ArcTree.json", Path(installed["config"]).resolve())
            self.assertFalse(installed["zstandard"])
            self.assertRegex(cli("arcrepack", "--version").stdout.strip(), r"^ArcRePack \S+ \(Python, pip editable\)$")
            for name in ("arctree", "arcrepack", "arctree-rename-slash"):
                with self.subTest(command=name):
                    self.assertIn("usage:", cli(name, "-h").stdout)
            self.assertIn("usage:", run(python, "-m", "arctree", "-h").stdout)
            cli("arctree", "backup", "-h")
            cli("arcrepack", expected=2)
            cli("arctree", "backup", "--export-config", "exported.json")
            self.assertEqual({"zip", "rar", "7z", "tar.zst"},
                             set(json.loads((root / "exported.json").read_text(encoding="utf-8"))["archivers"]))
            source, destination = root / "Source", root / "Backup"
            source.mkdir()
            destination.mkdir()
            payload = b"installed tar.zst workflow\x00"
            (source / "data.bin").write_bytes(payload)
            missing = cli("arctree", "backup", source, destination, "--archiver", "tar.zst", expected=104)
            self.assertIn('pipx install --force "arctree[tar-zst]"', missing.stderr)
            self.assertEqual([], list(destination.iterdir()))

            run(python, "-m", "pip", "install", "--disable-pip-version-check", "-e", str(repository) + "[tar-zst]")
            run(python, "-m", "pip", "check")
            cli("arctree", "backup", source, destination, "--archiver", "tar.zst")
            archive = destination / "Source.tar.zst"
            self.assertTrue(archive.is_file())
            run(python, "-c", "import io, sys, tarfile, zstandard; "
                "raw = open(sys.argv[1], 'rb'); "
                "data = zstandard.ZstdDecompressor().stream_reader(raw).read(); "
                "archive = tarfile.open(fileobj=io.BytesIO(data)); "
                "assert archive.extractfile('Source/data.bin').read() == b'installed tar.zst workflow\\x00'", archive)


class SourceEntryPointTests(unittest.TestCase):
    def test_version_identifies_source_without_an_installed_package_or_config(self):
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "ArcTree.json").write_text("invalid")
            for name in ("ArcTree", "ArcRePack"):
                result = subprocess.run([sys.executable, "-S", str(repository / f"{name}.py"), "--version"],
                                        cwd=directory, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertRegex(result.stdout.strip(), rf"^{name} \S+ \(Python, source\)$")
                short = subprocess.run([sys.executable, "-S", str(repository / f"{name}.py"), "-V"],
                                       cwd=directory, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, short.returncode, short.stderr)
                self.assertEqual(result.stdout, short.stdout)

    def test_source_launchers_work_without_installation_outside_the_checkout(self):
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            for name in ("ArcTree.py", "ArcRePack.py", "RenameArchiveSlash.py"):
                with self.subTest(script=name):
                    result = subprocess.run([sys.executable, "-S", str(repository / name), "-h"], cwd=directory,
                                            capture_output=True, text=True, timeout=20)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertIn("usage:", result.stdout)

    def test_legacy_source_imports_share_the_canonical_implementation(self):
        repository = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-S", "-c",
                                 "import ArcTree, ArcRePack, archive_common, RenameArchiveSlash; "
                                 "from arctree import backup, repack, archive_common as common, rename_slash; "
                                 "assert (ArcTree, ArcRePack, archive_common, RenameArchiveSlash) == "
                                 "(backup, repack, common, rename_slash)"], cwd=repository,
                                capture_output=True, timeout=20)
        self.assertEqual(0, result.returncode, result.stderr)


if __name__ == "__main__":
    unittest.main()
