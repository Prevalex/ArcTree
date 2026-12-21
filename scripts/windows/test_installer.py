"""Exercise a trusted installer ZIP in temporary directories, without writing user PATH."""
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

BUNDLE = Path(sys.argv.pop(1)).resolve() if __name__ == "__main__" else None


@unittest.skipUnless(BUNDLE, "Run test_installer.py with a trusted Windows bundle")
class WindowsInstallation(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="ArcTree & ПК ")
        self.addCleanup(work.cleanup)
        self.cwd = Path(work.name)
        self.root = self.cwd / "Programs"
        self.source = self.cwd / "setup"
        with ZipFile(BUNDLE) as archive:
            archive.extractall(self.source)
        self.installer = self.source / "Install-ArcTree.ps1"

    def invoke(self, *args, expected=0):
        result = subprocess.run(args, cwd=self.cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(expected, result.returncode, result.stdout)
        return result.stdout

    def manage(self, action, *args, expected=0):
        return self.invoke("pwsh", "-NoProfile", "-File", self.installer, action, "-Root", self.root,
                           "-NoPath", *args, expected=expected)

    def mock_release(self, version):
        name = f"ArcTree-{version}-Windows.zip"
        archive = self.cwd / name
        archive.write_bytes(BUNDLE.read_bytes())
        checksum = self.cwd / (name + ".sha256")
        checksum.write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {name}\n")
        assets = [{"name": path.name, "state": "uploaded",
                   "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}
                  for path in (archive, checksum)]
        (self.cwd / "release.json").write_text(json.dumps(
            dict(tag_name="v" + version, draft=False, prerelease=False, assets=assets)))
        return archive

    def update(self, options="", expected=0, bin_dir=None):
        script = r"""
            $ErrorActionPreference = 'Stop'
            function Invoke-RestMethod { Get-Content release.json -Raw | ConvertFrom-Json }
            function Invoke-WebRequest([string] $Uri, [string] $OutFile) {
                $name = [IO.Path]::GetFileName($Uri)
                Add-Content downloads.txt $name
                Copy-Item -LiteralPath $name -Destination $OutFile
            }
            if ((Get-Command Update-ArcTree.ps1).Source -ne "$env:TEST_BIN\Update-ArcTree.ps1") {
                throw 'Unexpected updater on PATH'
            }
            Update-ArcTree.ps1 -Root .\Programs """ + options
        path = str((bin_dir or self.source).resolve())
        with patch.dict(os.environ, TEST_BIN=path, PATH=path + os.pathsep + os.environ["PATH"]):
            return self.invoke("pwsh", "-NoProfile", "-Command", script, expected=expected)

    def test_check_and_newer_versions_skip_download_and_corruption_stops_before_install(self):
        folder = self.root / "PowerShell"
        folder.mkdir(parents=True)
        marker = folder / ".arctree-install.json"
        marker.write_text(json.dumps(dict(Format="ArcTree-Windows-1", Edition="PowerShell", Version="0.1.9")))
        self.mock_release("0.1.8")
        self.assertIn("newer", self.update())
        archive = self.mock_release("0.1.10")
        self.assertIn("update available", self.update("-CheckOnly"))
        self.assertFalse((self.cwd / "downloads.txt").exists())
        archive.write_bytes(b"broken")
        self.assertIn("SHA-256 mismatch", self.update(expected=1))
        self.assertEqual("0.1.9", json.loads(marker.read_text())["Version"])

    @unittest.skipUnless(os.environ.get("ARCTREE_TEST_PIPX_UPDATE") == "1", "Requires pipx and a stable release wheel")
    def test_release_updates_zip_and_legacy_pipx_with_extra_then_skips_all_three(self):
        wheel, = (self.source / "wheel").glob("arctree-*.whl")
        version = wheel.name.split("-")[1]
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:\.post\d+)?", version):
            self.skipTest("Not a stable release")
        self.mock_release(version)
        self.manage("Install", "-PythonExe", sys.executable)
        for name in ("Python", "PowerShell"):
            path = self.root / name / ".arctree-install.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(version, state["Version"])
            state["Version"] = "0.1.0"
            path.write_text(json.dumps(state))
        with patch.dict(os.environ, PIPX_HOME=str(self.cwd / "pipx"), PIPX_BIN_DIR=str(self.cwd / "bin"),
                        PIPX_MAN_DIR=str(self.cwd / "man"), PIPX_DEFAULT_BACKEND="pip"):
            self.invoke("pipx", "install", "--python", sys.executable, "arctree[tar-zst]==0.1.0")
            windows_bin = self.root / "PowerShell" / "bin"
            self.assertIn(f"Pipx updated to {version}[tar-zst]", self.update("-Edition All", bin_dir=windows_bin))
            self.assertIn("zstandard", self.invoke("pipx", "runpip", "arctree", "show", "zstandard"))
            for check in ("-CheckOnly", ""):
                result = self.update(f"-Edition All {check}", bin_dir=self.cwd / "bin")
                self.assertEqual(3, result.count("up to date"))
            self.assertEqual(2, len((self.cwd / "downloads.txt").read_text().splitlines()))

    def test_path_edits_preserve_existing_entries_and_raw_variables(self):
        self.invoke("powershell.exe", "-NoProfile", "-Command", r"""
            $ErrorActionPreference = 'Stop'
            . .\setup\scripts\windows\UserPath.ps1
            $bin = "$env:LOCALAPPDATA\Programs\ArcTree\Python\bin"
            $before = '%SystemRoot%;C:\My Tools;;D:\more;'
            $after = Edit-ArcTreePath $before $bin $false
            if ($after -cne "$before;$bin") { throw 'append' }
            if ((Edit-ArcTreePath $after $bin $false) -cne $after) { throw 'duplicate' }
            if ((Edit-ArcTreePath $after $bin $true) -cne $before) { throw 'remove' }
            if ((Edit-ArcTreePath $bin $bin $true) -cne '') { throw 'last entry' }
            $own = '"%LOCALAPPDATA%\Programs\ArcTree\PYTHON\bin\"'
            if ((Edit-ArcTreePath $own $bin $false) -cne $own) { throw 'pre-existing' }
        """)

    def test_side_by_side_update_and_removal_leave_other_commands_and_data_intact(self):
        self.manage("Install", "-PythonExe", sys.executable)
        self.assertEqual(2, self.manage("Status").count("installed in"))
        # Some Windows TEMP paths mix short user names and long directory names.
        short = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(self.cwd), short, len(short))
        if 0 < size < len(short):
            with patch.object(self, "root", Path(short.value) / self.root.name):
                self.assertEqual(2, self.manage("Status").count("installed in"))
        path = os.pathsep.join([str(self.root / name / "bin") for name in ("Python", "PowerShell")]
                               + [os.environ["PATH"]])
        with patch.dict(os.environ, PATH=path):
            (self.cwd / "ArcTree.json").write_text("invalid")
            (self.cwd / "arctree.py").write_text("raise RuntimeError('shadow import')")
            wheel, = (self.source / "wheel").glob("arctree-*.whl")
            version = wheel.name.split("-")[1]
            portable = self.source / "ArcTree-PS" / "ArcTree.ps1"
            self.assertEqual(f"ArcTree {version} (PowerShell, portable)",
                             self.invoke("pwsh", "-NoProfile", "-File", portable, "--version").strip())
            for suffix, edition in (("py", "Python"), ("ps", "PowerShell")):
                for tool in ("ArcTree", "ArcRePack"):
                    for flag in ("-V", "--version"):
                        result = self.invoke("cmd.exe", "/d", "/c", f"{tool.lower()}-{suffix}", flag)
                        self.assertEqual(f"{tool} {version} ({edition}, Windows ZIP)", result.strip())
                for name in ("arctree", "arcrepack", "arctree-rename-slash"):
                    help_text = self.invoke(f"{name}-{suffix}", "-h")
                    self.assertIn("usage", help_text.lower())
                    if name in ("arctree", "arcrepack"):
                        options = help_text.partition("\noptions:\n")[2]
                        for flag in ("-V, --version", "--check-update", "--update"):
                            self.assertRegex(options, rf"(?m)^  {flag}\s")
                self.invoke(f"arcrepack-{suffix}", "--bad-option", expected=2)
                self.invoke(f"arctree-{suffix}", "backup", "--export-config", f"{suffix} & 1.json")
                self.assertTrue((self.cwd / f"{suffix} & 1.json").is_file())

            # An incomplete second payload must leave the first edition untouched.
            marker = self.root / "Python" / ".arctree-install.json"
            stamp = marker.stat().st_mtime_ns
            build = self.source / "ArcTree-PS" / "Build.ps1"
            build.rename(build.with_suffix(".off"))
            self.manage("Update", expected=1)
            self.assertEqual(stamp, marker.stat().st_mtime_ns)
            build.with_suffix(".off").rename(build)
            self.manage("Update")
            self.assertNotEqual(stamp, marker.stat().st_mtime_ns)
            self.manage("Uninstall", "-Edition", "Python")
            self.assertFalse(marker.parent.exists())
            self.invoke("arctree-ps", "-h")

            foreign = self.root / "PowerShell" / "app" / "user.json"
            foreign.write_text("keep")
            self.manage("Uninstall", expected=1)
            self.assertEqual("keep", foreign.read_text())
            foreign.unlink()
            self.manage("Uninstall")
            self.manage("Uninstall")
            self.assertFalse(list(self.root.iterdir()))
            self.assertTrue((self.cwd / "py & 1.json").is_file())

    def test_unmanaged_directory_is_never_replaced(self):
        folder = self.root / "PowerShell"
        folder.mkdir(parents=True)
        self.manage("Install", "-Edition", "PowerShell", expected=1)
        self.assertTrue(folder.exists())

    def test_cmd_update_replaces_a_running_launcher_and_returns_the_installer_status(self):
        # Exercise the real directory swap even for untagged builds. Replace only
        # the network step, before the installer hashes the scripts.
        (self.source / "Update-ArcTree.ps1").write_text(r"""
            param([string] $Edition, [switch] $CheckOnly)
            $ErrorActionPreference = 'Stop'
            $null = Get-FileHash -LiteralPath $PSCommandPath
            if ($CheckOnly) { "Checked $Edition"; return }
            & .\setup\Install-ArcTree.ps1 Update -Root .\Programs -NoPath -Edition $Edition
        """, encoding="ascii")
        self.manage("Install", "-PythonExe", sys.executable)
        bins = [str(self.root / edition / "bin") for edition in ("Python", "PowerShell")]
        with patch.dict(os.environ, PATH=os.pathsep.join([*bins, os.environ["PATH"]])):
            for suffix, edition in (("py", "Python"), ("ps", "PowerShell")):
                marker = self.root / edition / ".arctree-install.json"
                stamp = marker.stat().st_mtime_ns
                cmd = ("cmd.exe", "/d", "/c")
                for tool in ("arctree", "arcrepack"):
                    result = self.invoke(*cmd, f"{tool}-{suffix}", "--check-update")
                    self.assertIn(f"Checked {edition}", result)
                    self.invoke(*cmd, f"{tool}-{suffix}", "--update", "--check-update", expected=2)
                    self.invoke(*cmd, f"{tool}-{suffix}", "--version", "--update", expected=2)
                self.assertEqual(stamp, marker.stat().st_mtime_ns)
                self.invoke(*cmd, f"arcrepack-{suffix}", "--update")
                self.assertNotEqual(stamp, marker.stat().st_mtime_ns)
                self.invoke(*cmd, f"arcrepack-{suffix}", "-h")
        for _ in range(100):
            if not list(self.root.glob(".retired-*")):
                break
            time.sleep(0.1)
        self.assertEqual({"Python", "PowerShell"}, {item.name for item in self.root.iterdir()})


if __name__ == "__main__":
    unittest.main(verbosity=2)
