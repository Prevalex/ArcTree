"""Cross the CLI boundary in both directions. Only use disposable source and backup folders."""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

PS = Path(__file__).resolve().parents[1]
ROOT = PS.parent
sys.path.insert(0, str(ROOT / "src"))

from arctree import archive_common, backup, repack


def snapshot(folder):
    return {p.relative_to(folder): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in folder.rglob("*")}


class HelperBuildTests(unittest.TestCase):
    def test_moved_build_uses_only_current_intact_dlls_and_can_force_source(self):
        def pwsh(folder, *args, source=False):
            env = dict(os.environ, ARCTREE_PS_SOURCE="1" if source else "0")
            result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", *args], cwd=folder, env=env,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            return result.stdout.splitlines()

        # Use a fresh process for each import. Loaded .NET types live until pwsh exits.
        probe = """
            $ErrorActionPreference = 'Stop'
            $module = Import-Module ./modules/ArchiveBackup.psm1 -PassThru
            if ('ArcTree.TarZstd' -as [type]) { throw 'TAR loaded too early' }
            & $module { Import-ArchiveHelper TarZstd }
            foreach ($name in 'ArchiveIO','BackupCodec','TarZstd') {
                ("ArcTree.$name" -as [type]).Assembly.GetName().Name
            }
        """
        with tempfile.TemporaryDirectory(prefix="ArcTree build ") as tmp:
            original = Path(tmp) / "original"
            shutil.copytree(PS, original, ignore=shutil.ignore_patterns("bin", "tests"))
            self.assertEqual(3, len(pwsh(original, "-Command", probe)))
            self.assertFalse((original / "bin").exists())
            pwsh(original, "-File", "./Build.ps1")
            portable = Path(tmp) / "portable [copy]"
            shutil.copytree(original, portable)
            names = """
                foreach ($name in 'ArchiveIO','BackupCodec','TarZstd') {
                    [Reflection.AssemblyName]::GetAssemblyName("$PWD/bin/$name.dll").Name
                }
            """
            built = pwsh(portable, "-Command", names)
            self.assertEqual(3, len(built))
            self.assertEqual(built, pwsh(portable, "-Command", probe))
            self.assertTrue(set(built).isdisjoint(pwsh(portable, "-Command", probe, source=True)))

            code = portable / "modules/BackupCodec.cs"
            stamp = code.stat().st_mtime_ns
            code.write_bytes(code.read_bytes().replace(b" ", b"\t", 1))
            os.utime(code, ns=(stamp, stamp))
            (portable / "bin/ArchiveIO.dll").write_bytes(b"damaged")
            common, backup, tar = pwsh(portable, "-Command", probe)
            self.assertNotEqual(built[0], common)
            self.assertNotEqual(built[1], backup)
            self.assertEqual(built[2], tar)
            pwsh(portable, "-File", "./Build.ps1")
            self.assertEqual(pwsh(portable, "-Command", names), pwsh(portable, "-Command", probe))


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ArcTree PS [test] ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "Данные"
        self.dest = self.root / "Backup"
        self.src.mkdir()
        self.dest.mkdir()
        self.state = self.dest / backup.STATE_FILENAME
        self.mirror = backup.state_backup_path(self.state)
        self.lock = self.dest / backup.LOCK_FILENAME
        self.config = self.root / "settings.json"
        raw = dict(archive_common.DEFAULT_CONFIG, volume_size_bytes=65536)
        self.config.write_text(json.dumps(raw), encoding="utf-8")

    def cli(self, *args, python=False, expected=0):
        tool = [sys.executable, "-B", ROOT / "ArcTree.py"] if python else [
            "pwsh", "-NoProfile", "-NonInteractive", "-File", PS / "ArcTree.ps1"]
        result = subprocess.run([*tool, *map(str, args)], cwd=self.root, env=dict(os.environ, PYTHONUTF8="1"),
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=90)
        output = result.stdout + result.stderr
        self.assertEqual(expected, result.returncode, output)
        self.assertNotIn("public test secret", output)
        return output

    def state_pair(self):
        self.assertEqual(self.state.read_bytes(), self.mirror.read_bytes())
        state = backup.read_backup_state(self.state)
        self.assertEqual((), state.issues)
        self.assertEqual(state.state["sha256"], backup.state_checksum(state.state))
        return state.state

    def test_python_and_powershell_alternate_without_rebuilding_unchanged_archives(self):
        families = []
        if shutil.which("7z"):
            families.append("7z")
            if shutil.which("Rar") or shutil.which("rar"):
                families.append("rar")
        if os.name == "nt" and shutil.which("PkZipC"):
            families.append("zip")
        if importlib.util.find_spec("zstandard"):
            families.append("tar.zst")
        if not families:
            self.skipTest("No compatible native archiver or Python zstandard")
        secret = self.root / "secrets.txt"
        secret.write_bytes(b"public test secret\r\n")
        payload = b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(4608))
        leaf = self.src / "Фото" / "sub" / "file.bin"
        leaf.parent.mkdir(parents=True)
        (self.src / ".arctreeignore").write_text(".arctreeignore\n**/*.tmp\n", encoding="utf-8")
        (leaf.parent / "exclude.tmp").write_text("ignored")
        (self.root / "list.txt").write_text("# paths\nДанные\nДанные\n", encoding="utf-8-sig")
        for family in families:
            with self.subTest(family=family):
                leaf.write_bytes(payload)
                args = ["backup", "@list.txt", self.dest, "--verify-content", "--config", self.config,
                        "--group-size", "1MiB", "--square", "-a", family]
                if family != "tar.zst":
                    args += ["--password-file", secret]
                self.cli(*args, python=True)
                before = snapshot(self.dest)
                self.assertIn("[SKIP]", self.cli(*args, "--dry-run"))
                self.assertEqual(before, snapshot(self.dest))
                self.assertIn("[:==]", self.cli(*args))
                self.assertEqual(before[self.state.relative_to(self.dest)], snapshot(self.dest)[self.state.relative_to(self.dest)])
                stamp = leaf.stat().st_mtime_ns
                changed = payload[::-1]
                leaf.write_bytes(changed)
                os.utime(leaf, ns=(stamp, stamp))
                self.assertIn("Rebuild:", self.cli(*args))
                state = self.state_pair()
                scope = json.dumps([os.path.normcase(str(self.src.resolve())), family, False], ensure_ascii=False)
                entry = state["sources"][scope]["Фото"]
                self.assertEqual({"sub/file.bin"}, entry["files"].keys())
                self.assertEqual(hashlib.sha256(changed).hexdigest(), entry["files"]["sub/file.bin"]["sha256"])
                self.assertEqual("[Данные][Фото]." + family, entry["archive"])
                archive = self.dest / entry["archive"]
                if family == "tar.zst":
                    import zstandard
                    with zstandard.open(archive) as stream, tarfile.open(fileobj=io.BytesIO(stream.read())) as tar:
                        self.assertEqual(["Данные/Фото/sub/file.bin"], tar.getnames())
                        self.assertEqual(changed, tar.extractfile(tar.getmembers()[0]).read())
                else:
                    self.assertGreater(len(entry["artifacts"]), 1)
                    self.assertTrue(entry["settings"].startswith("encrypted-v1:"))
                    reader = repack.reader_for(family, archive_common.load_archiver_configs(self.config))
                    first = repack.first_volume(archive, repack.family_files(archive))
                    password = archive_common.read_password_file(secret)
                    listing, encrypted = reader.inspect(first, password)
                    self.assertTrue(encrypted)
                    item, = (e for e in listing if not e.directory)
                    self.assertEqual("Данные/Фото/sub/file.bin", item.relative)
                    self.assertEqual(hashlib.sha256(changed).hexdigest(),
                                     reader.read_file(first, item, password, None, scratch=self.root))
                before = self.state.read_bytes()
                self.assertIn("[:==]", self.cli(*args, python=True))
                self.assertEqual(before, self.state.read_bytes())
                self.assertFalse(list(self.dest.glob(".arctree-work-*")))
        self.assertIn("Problem archives: 0", self.cli("status", self.dest))

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_matching_snapshots_cannot_skip_pending_or_incompatible_jobs(self):
        for name in ("clean", "pending", "settings"):
            folder = self.src / name
            folder.mkdir()
            (folder / "Count").write_bytes(b"unchanged")
        args = ["backup", self.src, self.dest, "--incremental", "-a", "7z"]
        self.cli(*args, python=True)
        state = self.state_pair()
        entries = next(iter(state["sources"].values()))
        entries["pending"]["pending"] = True
        entries["settings"]["settings"] = "0" * 64
        backup.save_backup_state(self.state, state)

        before = snapshot(self.dest)
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(1, preview.count("[SKIP]"))
        self.assertEqual(2, preview.count("[REBUILD]"))
        self.assertIn("unfinished previous update", preview)
        self.assertIn("settings changed", preview)
        self.assertEqual(3, self.cli(*args, "--dry-run", "--rebuild").count("[REBUILD]"))
        self.assertEqual(before, snapshot(self.dest))

        self.assertEqual(1, self.cli(*args).count("[:==]"))
        clean = Path(next(iter(entries["clean"]["artifacts"])))
        self.assertEqual(before[clean], snapshot(self.dest)[clean])
        repaired = self.state_pair()
        self.assertEqual(3, self.cli(*args, python=True).count("[:==]"))
        self.assertEqual(repaired, self.state_pair())

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_single_7z_volume_is_skippable_only_when_the_saved_set_is_complete(self):
        file = self.src / "data.bin"
        args = ["backup", self.src, self.dest, "-a", "7z", "--incremental", "--config", self.config]

        def check_volumes(count, *, reader_is_python):
            entry = next(iter(self.state_pair()["sources"].values()))["."]
            nominal = self.dest / entry["archive"]
            names = {f"{nominal.name}.{i:03}" for i in range(1, count + 1)}
            self.assertEqual(names, entry["artifacts"].keys())
            self.assertEqual(backup.artifact_snapshot(nominal), entry["artifacts"])
            before = snapshot(self.dest)
            self.assertIn("[:==]", self.cli(*args, python=reader_is_python))
            after = snapshot(self.dest)
            for name in names | {self.state.name, self.mirror.name}:
                self.assertEqual(before[Path(name)], after[Path(name)])
            return nominal

        file.write_bytes(b"one volume")
        self.cli(*args, python=True)
        check_volumes(1, reader_is_python=False)
        file.write_bytes(hashlib.shake_256(b"two volumes").digest(90_000))
        self.cli(*args)
        archive = check_volumes(2, reader_is_python=True)

        # A missing second part leaves exactly the same directory shape as a valid single volume.
        archive.with_suffix(".7z.002").unlink()
        self.assertIn("[REBUILD]", self.cli(*args, "--dry-run"))
        self.assertIn("Rebuild:", self.cli(*args, python=True))
        check_volumes(2, reader_is_python=False)
        file.write_bytes(b"small again")
        self.cli(*args)
        check_volumes(1, reader_is_python=True)

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_another_source_cannot_claim_an_archive_or_its_pending_name(self):
        args = [self.dest, "--incremental", "-a", "7z"]
        (self.src / "file.txt").write_text("original")
        self.cli("backup", self.src, *args, python=True)
        state = self.state_pair()
        entry = next(iter(state["sources"].values()))["."]
        entry["pending"] = True
        entry["work_directories"] = {".arctree-work-test": {"archive": "pending.7z"}}
        backup.save_backup_state(self.state, state)

        before = snapshot(self.dest)
        for label in (self.src.name, "pending"):
            other = self.root / "other" / label
            other.mkdir(parents=True)
            (other / "file.txt").write_text("other")
            self.assertIn("Archive names collide", self.cli("backup", other, *args, "--dry-run", expected=108))
        self.assertEqual(before, snapshot(self.dest))

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_unsaved_empty_scope_cannot_leak_into_the_next_sources_checkpoint(self):
        file = self.src / "data.txt"
        file.write_bytes(b"first")
        args = [self.dest, "--incremental", "-a", "7z"]
        self.cli("backup", self.src, *args, python=True)
        scopes = self.state_pair()["sources"].keys()

        # Planning the empty source adds a scope in memory but never writes it.
        (self.root / "empty").mkdir()
        (self.root / "sources.txt").write_text(f"empty\n{self.src.name}\n", encoding="utf-8")
        file.write_bytes(b"updated")
        self.cli("backup", "@sources.txt", *args)
        self.assertEqual(scopes, self.state_pair()["sources"].keys())
        self.assertIn("[:==]", self.cli("backup", self.src, *args, python=True))

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_repair_and_migration_preserve_state_and_refuse_conflicting_generations(self):
        (self.src / "😀.txt").write_text("data")
        (self.src / "\ue001.txt").write_text("private use")
        args = ["backup", self.src, self.dest, "--incremental", "-a", "7z"]
        self.cli(*args)
        valid = self.state_pair()
        self.state.write_text("{broken", encoding="utf-8")
        before = snapshot(self.dest)
        self.assertIn("STATE_RECOVERED", self.cli(*args, "--dry-run"))
        self.cli("backup", self.src, self.dest, expected=101)
        self.assertEqual(before, snapshot(self.dest))
        self.assertIn("[:==]", self.cli(*args))
        state = self.state_pair()
        self.assertGreater(state["generation"], valid["generation"])
        self.mirror.unlink()
        self.state.write_text(json.dumps({"version": 1, "sources": state["sources"]}))
        self.assertIn("STATE_UNPROTECTED", self.cli(*args))
        state = self.state_pair()
        state["sources"] = {}
        state["sha256"] = backup.state_checksum(state)
        self.mirror.write_text(json.dumps(state))
        before = snapshot(self.dest)
        self.cli(*args, expected=108)
        self.assertEqual(before, snapshot(self.dest))

    def test_cleanup_reclaims_only_stale_locks_and_quarantines_ambiguous_data(self):
        work = self.dest / ".arctree-work-test"
        work.mkdir()
        (work / "previous").mkdir()
        (work / "previous" / "old.rar").write_bytes(b"previous")
        (self.dest / "x.rar").write_bytes(b"partial")
        (self.dest / "untracked.zip").write_bytes(b"other")
        backup.save_backup_state(self.state, {"version": 1, "sources": {"a": {".": {
            "archive": "x.rar", "pending": True, "work_directories": {work.name: {"archive": "x.rar"}},
        }}}})
        args = ["archive", "cleanup", self.dest, "--unfinished", "--force"]
        for lock in [f"pid={os.getpid()}\n", "pid=2147483647\nhost=remote-host\n", "unknown\n"]:
            self.lock.write_text(lock)
            self.cli(*args, expected=108)
            self.assertEqual(lock, self.lock.read_text())
        self.lock.write_text("pid=2147483647\n")
        before = snapshot(self.dest)
        plan = self.cli(*args, "--dry-run")
        self.assertIn("[UNLOCK]", plan)
        self.assertIn("[QUARANTINE]", plan)
        self.assertEqual(before, snapshot(self.dest))
        self.cli(*args)
        self.assertFalse(self.lock.exists())
        quarantine, = self.dest.glob(".arctree-quarantine-*")
        self.assertEqual(b"partial", (quarantine / "archives/x.rar").read_bytes())
        self.assertEqual(b"previous", (quarantine / "work" / work.name / "previous/old.rar").read_bytes())
        manifest = json.loads((quarantine / "manifest.json").read_bytes())
        self.assertEqual(backup.state_checksum(manifest), manifest["sha256"])
        self.assertEqual({}, self.state_pair()["sources"]["a"])
        self.assertEqual(b"other", (self.dest / "untracked.zip").read_bytes())

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_password_modes_share_encrypted_state_without_logging_secrets_even_on_failure(self):
        secret = "public test secret=17"
        password_file = self.root / "example.pass"
        password_file.write_text(secret, encoding="utf-8")
        (self.src / "item.txt").write_bytes(b"test input")
        args = ["backup", self.src, self.dest, "-a", "7z"]
        for options, python, expected in (
            (["--password", secret], False, 0),
            (["--password-file", password_file], True, 0),
            (["--password=" + secret], False, 0),
            (["--password", "wrong public test secret"], False, 108),
            (["--password=wrong public test secret"], True, 108),
        ):
            with self.subTest(python=python, expected=expected):
                output = self.cli(*args, *options, python=python, expected=expected)
                if expected == 0 and options[0] != "--password-file":
                    self.assertIn("[hidden]", output)
                self.state_pair()
                self.assertTrue(list(self.dest.glob("*.Log")))
                for path in self.dest.iterdir():
                    if path.suffix.lower() in (".log", ".json", ".bak"):
                        self.assertNotIn("public test secret", path.read_text(encoding="utf-8"))
        before = snapshot(self.dest)
        self.assertIn("[hidden]", self.cli(*args, "--password", secret, "--dry-run"))
        self.assertIn("interactive terminal", self.cli(*args, "--password", expected=101))
        self.assertEqual(before, snapshot(self.dest))

    def test_password_conflicts_cannot_export_or_disable_encryption(self):
        args = ["backup", self.src, self.dest, "--password"]
        for options in (["--password-file", "test.pass"], ["--no-encryption", "--rebuild"], ["--password=public test secret"]):
            self.cli(*args, *options, expected=2)
        self.cli(*args, "--export-config", self.dest / "bad.json", expected=101)
        self.assertEqual([], list(self.dest.iterdir()))

    @unittest.skipUnless(shutil.which("7z"), "Requires 7-Zip")
    def test_encrypted_scope_requires_password_and_explicit_decryption(self):
        secret = self.root / "pass"
        secret.write_bytes(b"public test secret")
        (self.src / "item.txt").write_bytes(b"test input")
        args = ["backup", self.src, self.dest, "--incremental", "-a", "7z"]
        self.cli(*args, "--password-file", secret, python=True)
        before = snapshot(self.dest)
        self.cli(*args, expected=101)
        secret.write_bytes(b"wrong public password")
        self.cli(*args, "--password-file", secret, expected=108)
        self.assertEqual(before, snapshot(self.dest))
        self.cli(*args, "--no-encryption", "--rebuild")
        self.assertIn("[:==]", self.cli(*args, python=True))
        self.assertNotIn("encrypted-v1:", self.state.read_text(encoding="utf-8"))

    def test_status_matches_python_on_missing_extra_changed_and_untracked_volumes(self):
        backup.save_backup_state(self.state, {"version": 1, "sources": {"a": {".": {
            "archive": "x.7z", "pending": True,
            "artifacts": {"x.7z.001": {"size": 1, "mtime_ns": 0}, "x.7z.002": {"size": 2, "mtime_ns": 3}},
        }}}})
        for name in "x.7z.001", "x.7z.003", "other.zip":
            (self.dest / name).write_bytes(b"archive")
        before = snapshot(self.dest)
        report = self.root / "report.txt"
        expected = self.cli("status", self.dest, python=True, expected=1)
        actual = self.cli("status", self.dest, "--report", report, expected=1)
        self.assertEqual(expected, actual)
        self.assertEqual(expected, report.read_text(encoding="utf-8"))
        self.cli("status", self.dest, "--report", self.mirror, expected=101)
        self.assertEqual(before, snapshot(self.dest))

    def test_fft_does_not_hide_a_change_to_a_skipped_file_during_another_job(self):
        self._check_second_scan(change_content=False)

    def test_verify_content_rechecks_skipped_files_even_with_identical_size_and_timestamp(self):
        self._check_second_scan(change_content=True)

    def _check_second_scan(self, *, change_content):
        first = self.src / "first.txt"
        first.write_bytes(b"first")
        original_time = first.stat().st_mtime_ns
        last = self.src / "sub" / "last.txt"
        last.parent.mkdir()
        last.write_bytes(b"last")
        tool = self.root / "archive.py"
        tool.write_text(
            "import os, sys\nfrom pathlib import Path\n"
            "first, target = map(Path, sys.argv[1:3])\n"
            "target.write_bytes(b'archive')\n"
            "trigger = Path(__file__).with_suffix('.trigger')\n"
            "if trigger.exists():\n"
            "    stamp = first.stat().st_mtime_ns\n"
            "    if trigger.read_bytes() == b'content': first.write_bytes(b'other')\n"
            "    else: stamp += 1_000_000_000\n"
            "    os.utime(first, ns=(stamp, stamp))\n", encoding="utf-8")
        profile = {"executable": sys.executable, "extension": "archive", "file_mask": "*.txt",
                   "arguments": [str(tool), str(first)], "exit_codes": {}}
        self.config.write_text(json.dumps({"volume_size_bytes": 65536, "archivers": {"test": profile}}), encoding="utf-8")
        args = ["backup", self.src, self.dest, "--config", self.config, "-a", "test", "--fft"]
        if change_content:
            args.append("--verify-content")
        self.cli(*args, python=True)
        last.write_bytes(b"updated")
        tool.with_suffix(".trigger").write_bytes(b"content" if change_content else b"time")
        output = self.cli(*args, expected=109)
        self.assertEqual(1, output.count("[:==]"))
        self.assertIn("Source tree changed", output)
        self.state_pair()
        if change_content:
            self.assertEqual(original_time, first.stat().st_mtime_ns)
            self.assertEqual(b"other", first.read_bytes())
            self.assertIn("[REBUILD]", self.cli(*args, "--dry-run"))
            first.write_bytes(b"first")
            os.utime(first, ns=(original_time, original_time))
        before = self.state.read_bytes()
        for python in (True, False):
            self.assertEqual(2, self.cli(*args, python=python).count("[:==]"))
            self.assertEqual(before, self.state.read_bytes())
            self.assertEqual(before, self.mirror.read_bytes())

    def test_normal_adoption_update_failure_and_cleanup_keep_the_last_good_archive(self):
        tool = self.root / "archive tool.py"
        tool.write_text(
            "import sys, json\nfrom pathlib import Path\n"
            "target = Path(sys.argv[1])\n"
            "if target.parent.name.startswith('.arctree-work-'):\n"
            "    state = target.parent.parent / '.arctree-state.json'\n"
            "    assert state.read_bytes() == state.with_suffix('.json.bak').read_bytes()\n"
            "    entry = next(iter(json.loads(state.read_bytes())['sources'].values()))['.']\n"
            "    assert entry['pending'] and target.parent.name in entry['work_directories']\n"
            "files = Path(sys.argv[2][1:]).read_text(encoding='utf-8').splitlines()\n"
            "payload = b''.join(Path(name).read_bytes() for name in files)\n"
            "target.write_bytes(payload)\n"
            "if payload.startswith(b'fail'): sys.exit(9)\n"
            "if payload.startswith(b'mutate'): Path(files[0]).write_bytes(b'changed during backup')\n",
            encoding="utf-8")
        profile = {"executable": sys.executable, "extension": "archive", "file_mask": "*.txt",
                   "arguments": [str(tool)], "recursive_arguments": [str(tool)], "exit_codes": {"9": "test failure"}}
        self.config.write_text(json.dumps({"volume_size_bytes": 1234, "archivers": {"test": profile}}))
        source = self.src / "file.txt"
        source.write_bytes(b"v1")
        (self.src / "skip.tmp").write_bytes(b"ignored")
        args = ["backup", self.src, self.dest, "--config", self.config, "-a", "test"]
        self.assertIn("[CREATE]", self.cli(*args, "--dry-run"))
        self.assertFalse(list(self.dest.iterdir()))
        self.cli(*args)
        archive = self.dest / (self.src.name + ".archive")
        self.assertEqual(b"v1", archive.read_bytes())
        self.assertFalse(self.state.exists())
        args += ["--incremental"]
        self.cli(*args, python=True)
        stamp = source.stat().st_mtime_ns
        os.utime(source, ns=(stamp, stamp + 1_999_999_900))
        self.assertIn("[SKIP]", self.cli(*args, "--fft", "--dry-run"))
        os.utime(source, ns=(stamp, stamp + 2_000_000_000))
        self.assertIn("[REBUILD]", self.cli(*args, "--fft", "--dry-run"))
        source.write_bytes(b"fail write")
        os.utime(source, ns=(stamp, stamp + 3_000_000_000))
        self.assertIn("[UPDATE]", self.cli(*args, "--dry-run"))
        self.cli(*args, expected=9)
        self.assertEqual(b"v1", archive.read_bytes())
        self.assertTrue(next(iter(self.state_pair()["sources"].values()))["."]["pending"])
        self.assertIn("[KEEP]", self.cli("archive", "cleanup", self.dest, "--unfinished", python=True))
        source.write_bytes(b"mutate")
        self.cli(*args, expected=109)
        self.assertEqual(b"v1", archive.read_bytes())
        self.cli(*args)
        self.assertEqual(b"changed during backup", archive.read_bytes())
        self.assertIn("[:==]", self.cli(*args, python=True))
        source.unlink()
        self.assertIn("[REMOVE]", self.cli(*args, "--dry-run"))
        self.cli(*args)
        self.assertFalse(archive.exists())
        self.assertEqual({}, next(iter(self.state_pair()["sources"].values())))


if __name__ == "__main__":
    unittest.main()
