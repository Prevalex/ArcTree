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
    import local_workspace


class LocalChecksTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(root)))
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
        self.stdout = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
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

    def test_next_check_recovers_after_abrupt_exit_without_losing_profiles_or_logs(self):
        self.results.mkdir()
        log = self.results / ("check-" + "a" * 24 + ".log")
        script = """
import os, sys, tempfile
from pathlib import Path
from local_workspace import workspace
tempfile.tempdir = sys.argv[1]
with open(sys.argv[2], 'x', encoding='utf-8') as log, workspace(log) as (work, lock):
    (work / 'error.LOG').write_text('last diagnostic')
    profiles = Path(log.name).parent / 'profiles'
    profiles.mkdir()
    (profiles / 'before.csv').write_text('measurements')
    os._exit(17)
"""
        run = subprocess.run([sys.executable, "-B", "-c", script, self.repo.parent, log],
                             cwd=Path(check_local.__file__).parent, timeout=20)
        self.assertEqual(17, run.returncode)
        record = log.with_suffix(".pending")
        container = local_workspace._container(record)
        with patch.object(local_workspace.shutil, "copyfile", side_effect=PermissionError("busy")):
            local_workspace.recover(self.results)
        self.assertTrue((container / "work/error.LOG").is_file())
        self.exercise(0)
        self.assertFalse(container.exists())
        self.assertFalse(record.exists())
        self.assertIn("Workspace:", log.read_text(encoding="utf-8"))
        saved, = self.results.rglob("error.LOG")
        self.assertEqual("last diagnostic", saved.read_text())
        self.assertEqual("measurements", (self.results / "profiles/before.csv").read_text())

    def cleanup_cli(self, *options):
        with patch.object(check_local, "ROOT", self.repo), patch.object(
            sys, "argv", ["check_local.py", "cleanup", *options]
        ), patch.object(check_local, "run_checks", side_effect=AssertionError("Unexpected check")):
            return check_local.main()

    def test_cleanup_preview_is_read_only_and_cleanup_saves_logs_once(self):
        self.assertEqual(0, self.cleanup_cli("--dry-run"))
        self.assertEqual(0, self.cleanup_cli())
        self.assertFalse(self.results.exists())
        self.results.mkdir()
        record = self.results / ("check-" + "c" * 24 + ".pending")
        container = local_workspace._container(record)
        work = container / "work"
        work.mkdir(parents=True)
        record.write_bytes(b"x" * 32)
        (container / ".owner").write_bytes(record.read_bytes())
        (work / "error.log").write_text("interrupted")
        (work / "scratch").touch()
        self.assertEqual(0, self.cleanup_cli("--dry-run"))
        self.assertIn(str(container), self.stdout.getvalue())
        self.assertIn("Would preserve 1", self.stdout.getvalue())
        self.assertEqual([record], list(self.results.iterdir()))
        self.assertTrue((work / "scratch").exists())
        self.assertEqual(0, self.cleanup_cli())
        self.assertFalse(container.exists())
        self.assertFalse(record.exists())
        self.assertEqual(0, self.cleanup_cli())
        saved, = self.results.rglob("*.log")
        self.assertEqual("interrupted", saved.read_text())

    def test_live_child_protects_workspace_even_after_driver_closes_its_handle(self):
        self.results.mkdir()
        record = self.results / ("check-" + "b" * 24 + ".pending")
        container = local_workspace._container(record)
        container.mkdir()
        (container / "work").mkdir()
        token = b"t" * 32
        (container / ".owner").write_bytes(token)
        with local_workspace._claim(record, new=True) as lock:
            lock.write(token)
            lock.flush()
            with local_workspace.inherit_lock(lock) as options:
                child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                         stdin=subprocess.PIPE, **options)
        with child:
            try:
                self.assertEqual(0, self.cleanup_cli("--dry-run"))
                self.assertEqual(0, self.cleanup_cli())
                self.assertIn("[ACTIVE]", self.stdout.getvalue())
                self.assertTrue((container / "work").is_dir())
            finally:
                child.stdin.close()
        (container / ".owner").write_bytes(b"foreign")
        self.assertEqual(1, self.cleanup_cli("--dry-run"))
        self.assertEqual(1, self.cleanup_cli())
        self.assertTrue((container / "work").is_dir())
        (container / ".owner").write_bytes(token)
        local_workspace.recover(self.results)
        self.assertFalse(container.exists())

    def test_cleanup_refuses_unexpected_files_before_removing_work(self):
        self.results.mkdir()
        record = self.results / ("check-" + "d" * 24 + ".pending")
        container = local_workspace._container(record)
        (container / "work").mkdir(parents=True)
        record.write_bytes(b"z" * 32)
        (container / ".owner").write_bytes(record.read_bytes())
        (container / "notes.txt").write_text("keep me")
        self.assertEqual(1, self.cleanup_cli("--dry-run"))
        self.assertEqual(1, self.cleanup_cli())
        self.assertTrue(record.exists())
        self.assertTrue((container / "work").exists())
        self.assertEqual("keep me", (container / "notes.txt").read_text())

    def test_normal_build_does_not_enable_pipx_or_installer_checks_from_environment(self):
        inherited = dict(os.environ, ARCTREE_TEST_INSTALL="1", ARCTREE_TEST_DIST="1", ARCTREE_TEST_PIPX_UPDATE="1")
        with patch.object(os, "environ", inherited), patch.object(check_local, "run_step", return_value=0) as step:
            self.assertEqual(0, check_local.run_checks(self.repo, "package"))
        self.assertTrue(step.called)
        for args, _, env, _, _ in (c.args for c in step.call_args_list):
            self.assertNotIn("test_distribution.py", args)
            self.assertNotIn("scripts/windows/test_installer.py", args)
            for flag in ("ARCTREE_TEST_INSTALL", "ARCTREE_TEST_DIST", "ARCTREE_TEST_PIPX_UPDATE"):
                self.assertNotIn(flag, env)
