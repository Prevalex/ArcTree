"""Exercise local scratch cleanup with a tiny checkout and no package installation."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    import check_local


class LocalChecksTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "source"
        self.repo.mkdir()
        self.results = self.repo / ".local-checks"
        (self.repo / ".gitignore").write_text("/.local-checks/\n/build/\n")
        (self.repo / "tracked").write_text("old")
        (self.repo / "deleted").touch()
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        (self.repo / "tracked").write_text("edited")
        (self.repo / "deleted").unlink()
        (self.repo / "new").touch()
        (self.repo / "build").mkdir()
        (self.repo / "build" / "existing").write_text("untouched")
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.enterContext(patch("sys.stderr", new_callable=io.StringIO))

    def exercise(self, code):
        probe = """
import os, sys, tempfile
from pathlib import Path
assert Path("tracked").read_text() == "edited"
assert Path("new").exists() and not Path("deleted").exists()
assert not Path("build").exists()
Path("build").mkdir()
scratch = Path(tempfile.gettempdir())
assert scratch == Path.cwd().parent
(scratch / "leftover").touch()
Path("build/diagnostic.Log").write_text("details")
report = Path(os.environ["ARCTREE_PROFILE_DIR"]) / "measurement.csv"
report.write_text(str(scratch))
print("diagnostic", file=sys.stderr)
sys.exit(int(sys.argv[1]))
"""
        status = check_local.run_checks(self.repo, "run", [sys.executable, "-c", probe, str(code)])
        self.assertEqual(code, status)
        scratch = Path((self.results / "profiles" / "measurement.csv").read_text())
        self.assertFalse(scratch.exists())
        self.assertEqual("untouched", (self.repo / "build" / "existing").read_text())

    def test_success_discards_only_current_work_and_transcript(self):
        self.results.mkdir()
        (self.results / "earlier.log").write_text("previous failure")
        self.exercise(0)
        self.assertEqual(["earlier.log"], [p.name for p in self.results.glob("*.log")])
        self.assertFalse(list(self.results.rglob("diagnostic.Log")))

    def test_failure_keeps_transcript_profile_and_exit_code_but_removes_scratch(self):
        self.exercise(7)
        log, = self.results.glob("*.log")
        self.assertIn("diagnostic", log.read_text(encoding="utf-8"))
        self.assertEqual("details", (log.with_suffix("") / "repo/build/diagnostic.Log").read_text())

    def test_normal_build_does_not_enable_pipx_or_installer_checks_from_environment(self):
        inherited = dict(os.environ, ARCTREE_TEST_INSTALL="1", ARCTREE_TEST_DIST="1", ARCTREE_TEST_PIPX_UPDATE="1")
        with patch.object(os, "environ", inherited), patch.object(check_local, "run_step", return_value=0) as step:
            self.assertEqual(0, check_local.run_checks(self.repo, "package"))
        self.assertTrue(step.called)
        for args, _, env, _ in (c.args for c in step.call_args_list):
            self.assertNotIn("test_distribution.py", args)
            self.assertNotIn("scripts/windows/test_installer.py", args)
            for flag in ("ARCTREE_TEST_INSTALL", "ARCTREE_TEST_DIST", "ARCTREE_TEST_PIPX_UPDATE"):
                self.assertNotIn(flag, env)
