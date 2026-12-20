"""Exercise a trusted installer ZIP in temporary directories, without writing user PATH."""
import ctypes
import os
import subprocess
import sys
import tempfile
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
            for suffix in ("py", "ps"):
                for name in ("arctree", "arcrepack", "arctree-rename-slash"):
                    self.assertIn("usage", self.invoke(f"{name}-{suffix}", "-h").lower())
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
