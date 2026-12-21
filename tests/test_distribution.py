"""Set ARCTREE_TEST_DIST=1 after building dist/; requires pipx and package-index access."""
import email
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path


@unittest.skipUnless(os.environ.get("ARCTREE_TEST_DIST") == "1", "Set ARCTREE_TEST_DIST=1 to check built distributions")
class DistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repository = Path(__file__).resolve().parents[1]
        distribution = Path(os.environ.get("ARCTREE_DIST_DIR", repository / "dist")).resolve()
        wheels = list(distribution.glob("*.whl"))
        sources = list(distribution.glob("*.tar.gz"))
        if len(wheels) != 1 or len(sources) != 1:
            raise AssertionError(f"Expected one wheel and one sdist in {distribution}; use a clean build directory")
        cls.wheel, cls.sdist = wheels[0], sources[0]
        with zipfile.ZipFile(cls.wheel) as wheel:
            metadata_name = next(name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
            cls.version = email.message_from_bytes(wheel.read(metadata_name))["Version"]

    def test_release_contains_license_and_rebuild_inputs_without_packaging_local_data_in_the_wheel(self):
        with zipfile.ZipFile(self.wheel) as wheel:
            names = wheel.namelist()
            metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
            metadata = email.message_from_bytes(wheel.read(metadata_name))
            self.assertEqual("arctree", metadata["Name"])
            self.assertEqual("MIT", metadata["License-Expression"])
            self.assertTrue(any(name.endswith(".dist-info/licenses/LICENSE") for name in names))
            updater, = (name for name in names if name.endswith(".data/scripts/Update-ArcTree.ps1"))
            self.assertEqual(wheel.read(updater).decode().splitlines(),
                             (Path(__file__).resolve().parents[1] / "Update-ArcTree.ps1").read_text(encoding="utf-8").splitlines())
            self.assertFalse(any(name.endswith("ArcTree.json") for name in names))
            self.assertFalse(any(name.startswith(("tests/", "docs/")) or name.endswith(".exe") for name in names))
        with tarfile.open(self.sdist) as source:
            names = {name.partition("/")[2] for name in source.getnames()}
            self.assertTrue({"LICENSE", "README.md", "pyproject.toml", "requirements-tar-zst.txt",
                             "ArcTree.py", "ArcRePack.py", "src/arctree/backup.py",
                             "src/arctree/repack.py", "docs/publishing.md", "docs/arctree.md",
                             "docs/arcrepack.md", "docs/windows.md",
                             ".github/workflows/ci.yml", ".github/workflows/publish.yml",
                             "scripts/check_release.py"}.issubset(names))
            self.assertNotIn("ArcTree.lst", names)
            self.assertNotIn("!E.tst.zip", names)
            self.assertNotIn("Install-ArcTree.ps1", names)
            self.assertIn("Update-ArcTree.ps1", names)
            self.assertFalse(any(name.startswith(("scripts/windows/", "ArcTree-PS/")) for name in names))

    def test_pipx_installs_each_distribution_with_all_commands_and_optional_tar_writer(self):
        for distribution in (self.wheel, self.sdist):
            with self.subTest(distribution=distribution.name), tempfile.TemporaryDirectory(prefix="arctree-pipx-") as temporary:
                root = Path(temporary)
                child_env = {key: value for key, value in os.environ.items()
                             if key.upper() not in ("PYTHONPATH", "PYTHONHOME")}
                child_env.update(PIPX_HOME=str(root / "pipx"), PIPX_BIN_DIR=str(root / "bin"),
                                 PIPX_MAN_DIR=str(root / "man"), PIPX_DEFAULT_BACKEND="pip",
                                 PIPX_FETCH_PYTHON="never", PYTHONUTF8="1")

                def run(*command, expected=0):
                    result = subprocess.run([str(item) for item in command], cwd=root, env=child_env,
                                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
                    self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
                    return result

                def pipx(*arguments):
                    return run(sys.executable, "-m", "pipx", *arguments)

                def cli(name, *arguments, expected=0):
                    command = root / "bin" / (name + ".exe" if os.name == "nt" else name)
                    return run(command, *arguments, expected=expected)

                application_python = os.environ.get("ARCTREE_TEST_PYTHON") or sys.executable
                pipx("install", "--python", application_python, distribution)
                installed = root / "pipx" / "venvs" / "arctree"
                python = installed / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                # A caller's configuration and namespace directory must not replace the installed package or defaults.
                (root / "arctree").mkdir()
                (root / "ArcTree.json").write_text("{invalid caller config", encoding="utf-8")
                probe = run(python, "-c", "import importlib.util, importlib.metadata, json; from arctree import backup, repack, archive_common; "
                            "print(json.dumps({'tree': backup.__file__, 'repack': repack.__file__, "
                            "'config': str(archive_common.DEFAULT_CONFIG_PATH), "
                            "'version': importlib.metadata.version('arctree'), "
                            "'setuptools_scm': importlib.util.find_spec('setuptools_scm') is not None, "
                            "'zstandard': importlib.util.find_spec('zstandard') is not None}))")
                data = json.loads(probe.stdout)
                self.assertEqual(self.version, data["version"])
                self.assertFalse(data["setuptools_scm"])
                for module in ("tree", "repack"):
                    self.assertTrue(Path(data[module]).resolve().is_relative_to(installed.resolve()))
                self.assertFalse(Path(data["config"]).exists())
                self.assertFalse(data["zstandard"])
                for name in ("arctree", "arcrepack", "arctree-rename-slash"):
                    self.assertIn("usage:", cli(name, "-h").stdout)
                for tool in ("ArcTree", "ArcRePack"):
                    for flag in ("-V", "--version"):
                        self.assertEqual(f"{tool} {self.version} (Python, pipx)",
                                         cli(tool.lower(), flag).stdout.strip())
                self.assertIn("usage:", run(python, "-m", "arctree", "-h").stdout)
                cli("arcrepack", expected=2)
                cli("arctree", "backup", "--export-config", "exported.json")
                self.assertEqual({"zip", "rar", "7z", "tar.zst"},
                                 set(json.loads((root / "exported.json").read_text(encoding="utf-8"))["archivers"]))
                source, destination = root / "Source", root / "Backup"
                source.mkdir()
                destination.mkdir()
                (source / "data.bin").write_bytes(b"pipx tar.zst workflow\x00")
                missing = cli("arctree", "backup", source, destination, "--archiver", "tar.zst", expected=104)
                self.assertIn('pipx install --force "arctree[tar-zst]"', missing.stderr)
                self.assertEqual([], list(destination.iterdir()))

                pipx("install", "--force", f"arctree[tar-zst] @ {distribution.as_uri()}")
                pipx("runpip", "arctree", "check")
                cli("arctree", "backup", source, destination, "--archiver", "tar.zst")
                run(python, "-c", "import io, sys, tarfile, zstandard; "
                    "raw = open(sys.argv[1], 'rb'); "
                    "data = zstandard.ZstdDecompressor().stream_reader(raw).read(); "
                    "archive = tarfile.open(fileobj=io.BytesIO(data)); "
                    "assert archive.extractfile('Source/data.bin').read() == b'pipx tar.zst workflow\\x00'",
                    destination / "Source.tar.zst")
                updater = root / "bin" / "Update-ArcTree.ps1"
                self.assertTrue(updater.is_file())
                if os.name == "nt":
                    child_env["PATH"] = str(root / "bin") + os.pathsep + child_env["PATH"]
                    (root / "Update-ArcTree.ps1").write_text("exit 99")
                    (installed / "Scripts" / "Update-ArcTree.ps1").write_text(
                        "param([string] $Edition, [switch] $CheckOnly)\n"
                        "if ($Edition -ne 'Pipx') { exit 98 }\n"
                        "if ($CheckOnly) { 'check'; exit 0 }\n"
                        "exit 37\n", encoding="ascii")
                    for tool in ("arctree", "arcrepack"):
                        cmd = ("cmd.exe", "/d", "/c", tool)
                        self.assertIn("check", run(*cmd, "--check-update").stdout)
                        run(*cmd, "--update", expected=37)
                        run(*cmd, "--update", "--check-update", expected=2)
                pipx("uninstall", "arctree")
                self.assertFalse(os.path.lexists(updater))


if __name__ == "__main__":
    unittest.main()
