"""Use the original Python integration tests as an independent reader of PowerShell output."""
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path

PS_ROOT = Path(__file__).resolve().parents[1]
REPO = PS_ROOT.parent
sys.path[:0] = [str(REPO / "src"), str(REPO / "tests")]

import test_arcrepack as reference
from arctree import archive_common, repack


def run_cli(*args, cwd=None):
    return subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", PS_ROOT / "ArcRePack.ps1", *args],
        cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
    )


class PowerShellRepackTests(reference.NativeRepackTests):
    def convert(self, source, target, **options):
        args = [source, target, "--config", self.config]
        for name, value in options.items():
            if value:
                args.append("--" + name.replace("_", "-"))
                if value is not True:
                    args.append(value)
        state = self.root / ".arctree-state.json"
        state.write_bytes(b"invalid state must not be read")
        result = run_cli(*args, cwd=self.root)
        self.assertEqual(b"invalid state must not be read", state.read_bytes())
        self.assertFalse(list(self.root.glob(".arcrepack-*")))
        self.assertFalse(list(self.root.glob("*.arcrepack.lock")))
        for secret in (self.old, self.new):
            self.assertNotIn(secret.read_text(), result.stderr + result.stdout)
        if result.returncode == 101:
            raise archive_common.ArcTreeError(result.stderr, archive_common.ExitCode.INVALID_ARGUMENTS)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return repack.family_files(target)

    def test_read_only_python_archive_inherits_password_for_securezip_fips(self):
        source = self.root / "Python source [1].7z"
        target = self.root / "PS output.zip"
        with contextlib.redirect_stdout(io.StringIO()):
            parts = repack.repack(self.seed, source, config=self.config, password_file=self.old)
        for part in parts:
            part.chmod(stat.S_IREAD)
            self.addCleanup(part.chmod, stat.S_IWRITE | stat.S_IREAD)
        # FIPS availability depends on the installed SecureZIP module and license.
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                repack.repack(source, self.root / "Python.zip", config=self.config,
                              input_password_file=self.old, fips=True)
        except archive_common.ArcTreeError:
            with self.assertRaises(archive_common.ArcTreeError):
                self.convert(parts[-1], target, input_password_file=self.old, fips=True)
            self.assertFalse(repack.family_files(target))
        else:
            self.convert(parts[-1], target, input_password_file=self.old, fips=True)
            self.assert_content(target, self.old)

    def test_literal_passwords_rotate_and_hidden_input_refuses_a_pipe(self):
        source, target = self.root / "source.zip", self.root / "result.zip"
        self.convert(self.seed, source, password=self.old.read_text())
        self.convert(source, target, input_password=self.old.read_text(), password=self.new.read_text())
        self.assert_content(target, self.new)
        original = target.read_bytes()
        result = run_cli(source, target, "--overwrite", "--input-password", "--password", cwd=self.root)
        self.assertEqual(101, result.returncode, result.stderr)
        self.assertIn("interactive terminal", result.stderr)
        self.assertEqual(original, target.read_bytes())

    def test_lock_hardlinks_and_missing_password_cannot_overwrite_a_volume(self):
        target = self.root / "result.zip"
        original = self.seed.read_bytes()
        os.link(self.seed, target)
        result = run_cli(self.seed, target, "--overwrite", cwd=self.root)
        self.assertEqual(101, result.returncode, result.stderr)
        self.assertTrue(target.samefile(self.seed))
        target.unlink()
        result = run_cli(self.seed, target, "--password-file", self.seed, cwd=self.root)
        self.assertEqual(101, result.returncode, result.stderr)
        lock = self.root / ".result.zip.arcrepack.lock"
        lock.write_bytes(b"other owner")
        result = run_cli(self.seed, target, cwd=self.root)
        self.assertEqual(105, result.returncode)
        self.assertEqual(b"other owner", lock.read_bytes())
        lock.unlink()
        result = run_cli(self.seed, target, "--password-file=missing.pass", cwd=self.root)
        self.assertEqual(105, result.returncode)
        self.assertFalse(target.exists())
        self.assertEqual(original, self.seed.read_bytes())
        self.assertFalse(list(self.root.glob(".arcrepack-*")))

    def test_read_only_result_is_rejected_before_any_replacement(self):
        target = self.root / "result.7z"
        target.write_bytes(b"protected")
        target.chmod(stat.S_IREAD)
        self.addCleanup(target.chmod, stat.S_IWRITE | stat.S_IREAD)
        result = run_cli(self.seed, target, "--overwrite", cwd=self.root)
        self.assertEqual(105, result.returncode, result.stderr)
        self.assertEqual(b"protected", target.read_bytes())
        self.assertEqual([target], repack.family_files(target))
        self.assertFalse(list(self.root.glob(".arcrepack-*")))


class CompatibilityTests(unittest.TestCase):
    def test_standalone_defaults_match_python_profiles(self):
        data = (PS_ROOT / "modules" / "defaults.json").read_text(encoding="utf-8")
        self.assertEqual(archive_common.DEFAULT_CONFIG, json.loads(data))

    def test_usage_and_invalid_options_preserve_cli_exit_codes(self):
        help_text = run_cli("-h")
        self.assertEqual(0, help_text.returncode)
        self.assertIn("usage:", help_text.stdout)
        for args in ([], ["a.zip", "b.rar", "--no-encryption", "--password-file", "new.pass"]):
            self.assertEqual(2, run_cli(*args).returncode)
        self.assertEqual(101, run_cli("a.zip", "b.7z.001").returncode)

    def test_password_conflicts_fail_without_echoing_or_prompting(self):
        for options in (["--password", "private value", "--no-encryption"],
                        ["--input-password", "--input-password-file", "old.pass"],
                        ["--password=private value", "--password-file", "new.pass"],
                        ["--password", "private value", "--password"]):
            result = run_cli("a.zip", "b.rar", *options)
            self.assertEqual(2, result.returncode)
            self.assertNotIn("private value", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
