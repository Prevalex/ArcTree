import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from arctree import repack
from arctree import archive_common as archives


class SafeManifestTests(unittest.TestCase):
    def test_paths_cannot_escape_or_alias_filesystem_or_native_selectors(self):
        for name in ("../escape", "/absolute", "C:/drive", "C:relative", "\\\\server\\share", "a/../../b",
                     "a//b", "a/./b", "a:stream", "CON.txt", "x/NUL", "name.", "name ",
                     "a\nb", "a\rb", "a\x00b", "*.txt", "@list", "-switch", "a/COM¹"):
            with self.subTest(name=name), self.assertRaises(archives.ArcTreeError):
                repack.safe_relative(name)
        self.assertEqual("папка/данные.txt", repack.safe_relative("./папка\\данные.txt"))

    def test_duplicate_entries_and_file_directory_collisions_are_rejected(self):
        file = repack.Entry("a", False, 1, None)
        for entries in ((file, file), (file, repack.Entry("a/b", False, 0, None)),
                        (repack.Entry("a/b", False, 0, None), file),
                        (repack.Entry("a/", True, 0, None), repack.Entry("a", True, 0, None))):
            with self.subTest(entries=entries), self.assertRaises(archives.ArcTreeError):
                repack.validate_entries(entries)

    def test_explicit_parent_directories_and_empty_directories_are_preserved(self):
        entries = [repack.Entry("a/file", False, 2, None), repack.Entry("a/", True, 0, None),
                   repack.Entry("empty/", True, 0, None)]
        self.assertEqual({"a": None, "a/file": 2, "empty": None}, repack.validate_entries(entries))

    def test_technical_listing_rejects_links_streams_and_ambiguous_names(self):
        prefix = "header\n----------\nPath = file\nSize = 0\nEncrypted = -\n"
        for tail in ("Symbolic Link = ../escape\n", "Hard Link = outside\n", "Copy Link = other\n",
                     "Alternate Stream = +\n", "Attributes =  lrwxrwxrwx\n", "Path = injected\n", "injected\n"):
            with self.subTest(tail=tail), self.assertRaises(archives.ArcTreeError):
                repack.parse_listing(prefix + tail, "7z")
        self.assertEqual(1, len(repack.parse_listing(prefix + "Symbolic Link = \nHard Link = \n", "7z")))

    def test_zip_reader_is_securezip_even_when_7zip_is_available(self):
        profiles = archives.load_archiver_configs(archives.DEFAULT_CONFIG_PATH)
        with patch.object(archives, "resolve_executable", return_value=Path("pkzipc")) as resolve:
            reader = repack.reader_for("zip", profiles)
        resolve.assert_called_once_with(profiles["zip"].executable)
        self.assertEqual("zip", reader.family)

    def test_standalone_import_does_not_load_the_backup_module(self):
        result = subprocess.run([sys.executable, "-c", "import sys, arctree.repack; assert 'arctree.backup' not in sys.modules"],
                                cwd=Path(repack.__file__).parent, capture_output=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_zip_names_are_checked_before_native_normalization(self):
        with tempfile.TemporaryDirectory() as temporary:
            for name in ("../escape", "x\x00hidden", "C:/drive"):
                path = Path(temporary) / "a.zip"
                with zipfile.ZipFile(path, "w") as source:
                    source.writestr(name, "data")
                # zipfile itself truncates NUL on writing; test its raw spelling separately.
                if "\x00" not in name:
                    with self.subTest(name=name), self.assertRaises(archives.ArcTreeError):
                        repack.inspect_zip_directory(path)

    def test_streaming_checks_size_crc_and_masks_without_writing_native_paths(self):
        content = b"binary\x00\r\n\xff"
        entry = repack.Entry("sub/data", False, len(content), zlib.crc32(content))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for native_output, success in ((content, True), (b"Passphrase? ********\r\n" + content, True),
                                           (b"unexpected" + content, False), (content[:-1] + b"X", False)):
                def run(command, *, stdout, **kwargs):
                    self.assertEqual("sub/data", command[-1])
                    self.assertNotIn("public secret", " ".join(command))
                    stdout.write(native_output)
                    return subprocess.CompletedProcess(command, 0)
                with self.subTest(output=native_output), patch.object(archives, "run_archiver", side_effect=run):
                    output = BytesIO()
                    if success:
                        digest = repack.Reader("zip", Path("pkzipc")).read_file(root / "a.zip", entry,
                            b"public secret\n", output, scratch=root)
                        self.assertEqual(content, output.getvalue())
                        self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
                    else:
                        with self.assertRaises(archives.ArcTreeError):
                            repack.Reader("zip", Path("pkzipc")).read_file(root / "a.zip", entry,
                                b"public secret\n", output, scratch=root)


class VolumePublicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stage = self.root / "stage"
        self.rollback = self.root / "rollback"
        self.stage.mkdir()
        self.rollback.mkdir()

    def test_volume_gaps_and_mixed_families_are_rejected(self):
        for names in (("a.7z.002",), ("a.7z.001", "a.7z.003"), ("a.rar", "a.part1.rar"),
                      ("a.z01",), ("a.part1.rar", "a.r00")):
            nominal = self.root / ("a.7z" if "7z" in names[0] else "a.zip" if names[0].endswith("z01") else "a.rar")
            with self.subTest(names=names), self.assertRaises(archives.ArcTreeError):
                repack.first_volume(nominal, [self.root / name for name in names])
        volumes = [self.root / "a.7z.001", self.root / "a.7z.002"]
        self.assertEqual(volumes[0], repack.first_volume(self.root / "a.7z", volumes))
        self.assertEqual(self.root / "a.zip", repack.first_volume(self.root / "a.zip", [self.root / "a.z01", self.root / "a.zip"]))

    def test_publication_failure_restores_every_previous_volume(self):
        old = self.root / "a.zip"
        old.write_bytes(b"previous")
        (self.root / "a.z01").write_bytes(b"previous part")
        (self.stage / "a.zip").write_bytes(b"new")
        (self.stage / "a.z01").write_bytes(b"new part")
        real_link = os.link
        calls = 0

        def fail_second(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("disk failure")
            return real_link(source, target)

        with patch.object(os, "link", side_effect=fail_second), self.assertRaises(OSError):
            repack.publish(self.stage / "a.zip", old, self.rollback, overwrite=True)
        self.assertEqual(b"previous", old.read_bytes())
        self.assertEqual(b"previous part", (self.root / "a.z01").read_bytes())
        self.assertEqual([], list(self.rollback.iterdir()))

    def test_no_overwrite_also_protects_a_result_created_during_publication(self):
        staged = self.stage / "a.zip"
        staged.write_bytes(b"new")
        target = self.root / "a.zip"
        real_link = os.link

        def race(source, destination):
            target.write_bytes(b"other writer")
            real_link(source, destination)

        with patch.object(os, "link", side_effect=race), self.assertRaises(FileExistsError):
            repack.publish(staged, target, self.rollback, overwrite=False)
        self.assertEqual(b"other writer", target.read_bytes())

    def test_failed_rollback_keeps_the_private_work_directory_for_recovery(self):
        old = self.root / "a.zip"
        old.write_bytes(b"previous")
        work = None
        with self.assertRaises(repack.RecoveryRequired):
            with repack.private_workspace(self.root) as work:
                stage, rollback = work / "stage", work / "rollback"
                stage.mkdir(); rollback.mkdir()
                (stage / "a.zip").write_bytes(b"new")
                original_rename = Path.rename

                def fail_restore(source, destination):
                    if source.parent == rollback:
                        raise PermissionError("locked")
                    return original_rename(source, destination)

                with patch.object(os, "link", side_effect=OSError("failed")), patch.object(Path, "rename", fail_restore):
                    repack.publish(stage / "a.zip", old, rollback, overwrite=True)
        self.assertEqual(b"previous", (work / "rollback" / "a.zip").read_bytes())


class WorkflowTests(unittest.TestCase):
    """Exercise the transaction and policy without requiring native executables."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source, self.target = self.root / "source.zip", self.root / "result.7z"
        with zipfile.ZipFile(self.source, "w") as archive:
            archive.writestr("sub/data", b"hello\x00")
            archive.writestr("empty/", b"")
        self.original = self.source.read_bytes()
        self.old = self.root / "old.pass"
        self.new = self.root / "new.pass"
        self.old.write_text("old public passphrase", encoding="utf-8")
        self.new.write_text("new public passphrase", encoding="utf-8")
        self.source_encrypted = True
        self.output_secret = None
        self.corrupt_output = False
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(redirect_stdout(StringIO()))
        self.stack.enter_context(patch.object(archives, "resolve_executable", return_value=Path(sys.executable)))
        self.stack.enter_context(patch.object(archives, "test_archive"))
        self.stack.enter_context(patch.object(repack, "pack", side_effect=self.pack))
        reader = unittest.mock.Mock()
        reader.inspect.side_effect = self.inspect
        reader.read_file.side_effect = self.read_file
        self.stack.enter_context(patch.object(repack, "reader_for", return_value=reader))

    def inspect(self, path, password):
        encrypted = self.source_encrypted if path.name == "source.zip" else self.output_secret is not None
        expected = b"old public passphrase\n" if path.name == "source.zip" else self.output_secret
        if encrypted and password != expected:
            repack.fail("Missing or wrong input password")
        with zipfile.ZipFile(path) as archive:
            entries = [repack.Entry(info.filename, info.is_dir(), info.file_size, info.CRC, encrypted)
                       for info in archive.infolist()]
        repack.validate_entries(entries)
        return entries, encrypted

    def read_file(self, archive, entry, password, output, **kwargs):
        with zipfile.ZipFile(archive) as source:
            data = source.read(entry.name)
        if output is not None:
            output.write(data)
        return hashlib.sha256(data).hexdigest()

    def pack(self, profile, executable, root, target, encryption):
        self.output_secret = encryption.password_input if encryption else None
        with zipfile.ZipFile(target, "w") as archive:
            for path in root.rglob("*"):
                if self.corrupt_output == "bytes" and path.is_file():
                    archive.writestr(path.relative_to(root).as_posix(), b"other\x00")
                else:
                    archive.write(path, path.relative_to(root).as_posix())
            if self.corrupt_output == "paths":
                archive.writestr("unexpected", b"extra")

    def test_missing_new_password_preserves_encryption_and_the_old_password(self):
        repack.repack(self.source, self.target, input_password_file=self.old)
        self.assertEqual(b"old public passphrase\n", self.output_secret)
        self.assertEqual(self.original, self.source.read_bytes())

    def test_cli_can_mix_file_and_literal_passwords_without_printing_them(self):
        args = [str(self.source), str(self.target)]
        self.assertEqual(0, repack.main([*args, "--input-password", self.old.read_text(),
                                         "--password-file", str(self.new)]))
        self.assertEqual(archives.read_password_file(self.new), self.output_secret)
        self.assertEqual(0, repack.main([*args, "--overwrite", "--input-password-file", str(self.old),
                                         "--password=-new value "]))
        self.assertEqual(b"-new value \n", self.output_secret)
        self.assertNotIn(self.old.read_text(), sys.stdout.getvalue())
        self.assertNotIn("-new value", sys.stdout.getvalue())

    def test_bare_password_options_prompt_in_source_then_result_order_before_locking(self):
        def prompt(label):
            self.assertFalse(list(self.root.glob("*.arcrepack.lock")))
            return {"Source archive password: ": self.old.read_text(),
                    "New result archive password: ": self.new.read_text()}[label]

        with patch.object(sys, "stdin") as stdin, patch.object(repack.getpass, "getpass", side_effect=prompt) as read:
            stdin.isatty.return_value = True
            self.assertEqual(0, repack.main([str(self.source), str(self.target), "--password", "--input-password"]))
            self.assertEqual(["Source archive password: ", "New result archive password: "],
                             [call.args[0] for call in read.call_args_list])
        self.assertEqual(archives.read_password_file(self.new), self.output_secret)

    def test_conflicts_and_bad_passwords_do_not_prompt_echo_or_replace_the_result(self):
        self.target.write_bytes(b"previous")
        base = [str(self.source), str(self.target), "--overwrite"]
        with patch.object(sys, "stdin", StringIO("private input")), patch.object(repack.getpass, "getpass") as read:
            for options, code in (
                (["--password", "--no-encryption"], 2),
                (["--input-password", "--input-password-file", str(self.old)], 2),
                (["--password", "private value", "--password-file", str(self.new)], 2),
                (["--password", "private value", "--password"], 2),
                (["--password", "private value", "private extra"], 2),
                (["--password", "private"], 101),
                (["--password="], 101),
                (["--input-password"], 101),
            ):
                with self.subTest(options=options), redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit) as ex:
                    repack.main([*base, *options])
                self.assertEqual(code, ex.exception.code)
                self.assertNotIn("private", err.getvalue())
            read.assert_not_called()
        self.assertEqual(b"previous", self.target.read_bytes())

    def test_hidden_prompt_never_falls_back_to_echo_and_interrupt_returns_130(self):
        args = [str(self.source), str(self.target), "--input-password"]
        with patch.object(sys, "stdin") as stdin, patch.object(repack.getpass, "getpass") as read:
            stdin.isatty.return_value = True
            read.side_effect = repack.getpass.GetPassWarning
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                repack.run_cli(args)
            self.assertEqual(101, error.exception.code)
            read.side_effect = KeyboardInterrupt
            self.assertEqual(130, repack.run_cli(args))
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.root.glob("*.arcrepack.lock")))

    def test_new_password_rotates_and_only_explicit_no_encryption_removes_protection(self):
        for options, expected in (({"password_file": self.new}, b"new public passphrase\n"),
                                  ({"no_encryption": True}, None)):
            with self.subTest(options=options):
                repack.repack(self.source, self.target, input_password_file=self.old, overwrite=True, **options)
                self.assertEqual(expected, self.output_secret)

    def test_wrong_or_missing_password_preserves_existing_result_and_cleans_temporary_data(self):
        self.target.write_bytes(b"previous")
        for password in (None, self.new):
            with self.subTest(password=password), self.assertRaises(archives.ArcTreeError):
                repack.repack(self.source, self.target, input_password_file=password, overwrite=True)
            self.assertEqual(b"previous", self.target.read_bytes())
            self.assertEqual([], list(self.root.glob(".arcrepack-*")))
            self.assertEqual([], list(self.root.glob("*.lock")))

    def test_failed_native_test_or_content_comparison_preserves_both_archives(self):
        self.target.write_bytes(b"previous")
        with patch.object(archives, "test_archive", side_effect=archives.ArcTreeError("bad", archives.ExitCode.ARCHIVE_NOT_CREATED)):
            with self.assertRaises(archives.ArcTreeError):
                repack.repack(self.source, self.target, input_password_file=self.old, overwrite=True)
        for corruption in ("paths", "bytes"):
            self.corrupt_output = corruption
            with self.subTest(corruption=corruption), self.assertRaises(archives.ArcTreeError):
                repack.repack(self.source, self.target, input_password_file=self.old, overwrite=True)
        self.assertEqual(b"previous", self.target.read_bytes())
        self.assertEqual(self.original, self.source.read_bytes())

    def test_existing_result_and_source_alias_are_refused_before_extraction(self):
        self.target.write_bytes(b"previous")
        for source, target in ((self.source, self.target), (self.source, self.source)):
            with self.subTest(target=target), self.assertRaises(archives.ArcTreeError):
                repack.repack(source, target)
        self.assertEqual(self.original, self.source.read_bytes())

    def test_plain_input_stays_plain_when_only_an_input_password_was_supplied(self):
        self.source_encrypted = False
        repack.repack(self.source, self.target, input_password_file=self.old)
        self.assertIsNone(self.output_secret)

    def test_backup_state_is_neither_read_nor_modified(self):
        state = self.root / ".arctree-state.json"
        state.write_bytes(b"invalid state must not be read")
        repack.repack(self.source, self.target, input_password_file=self.old)
        self.assertEqual(b"invalid state must not be read", state.read_bytes())


NATIVE_TOOLS = sys.platform == "win32" and all(shutil.which(name) for name in ("Rar", "7z", "PkZipC"))


@unittest.skipUnless(NATIVE_TOOLS, "Requires Windows RAR, 7-Zip and SecureZIP")
class NativeRepackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.old, self.new = self.root / "old.pass", self.root / "new.pass"
        self.old.write_text("old public password", encoding="utf-8")
        self.new.write_text("new public password", encoding="utf-8")
        self.seed = self.root / "seed.zip"
        self.payload = b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(4096))
        with zipfile.ZipFile(self.seed, "w") as archive:
            archive.writestr("папка/данные.bin", self.payload)
            archive.writestr("empty/nested/", b"")
            archive.writestr("zero", b"")
        config = json.loads(json.dumps(archives.DEFAULT_CONFIG))
        config["volume_size_bytes"] = 65536
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(config), encoding="utf-8")

    def convert(self, source, target, **options):
        with redirect_stdout(StringIO()):
            return repack.repack(source, target, config=self.config, **options)

    def assert_content(self, target, secret=None):
        profiles = archives.load_archiver_configs(self.config)
        reader = repack.reader_for(target.suffix[1:], profiles)
        first = repack.first_volume(target, repack.family_files(target))
        password = archives.read_password_file(secret) if secret else None
        entries, encrypted = reader.inspect(first, password)
        self.assertEqual(secret is not None, encrypted)
        self.assertEqual({"папка": None, "папка/данные.bin": len(self.payload), "empty": None,
                          "empty/nested": None, "zero": 0}, repack.validate_entries(entries))
        entry = next(entry for entry in entries if entry.relative.endswith("данные.bin"))
        self.assertEqual(hashlib.sha256(self.payload).hexdigest(),
                         reader.read_file(first, entry, password, None, scratch=self.root))

    def test_all_nine_pairs_preserve_plain_and_split_encrypted_archives(self):
        for encrypted in (False, True):
            for source_format in ("zip", "rar", "7z"):
                source = self.root / f"source-{encrypted}.{source_format}"
                self.convert(self.seed, source, password_file=self.old if encrypted else None)
                self.assertGreater(len(repack.family_files(source)), 1)
                before = {p.name: p.read_bytes() for p in repack.family_files(source)}
                for target_format in ("zip", "rar", "7z"):
                    with self.subTest(encrypted=encrypted, source=source_format, target=target_format):
                        target = self.root / f"out-{encrypted}-{source_format}.{target_format}"
                        self.convert(source, target, input_password_file=self.old if encrypted else None)
                        self.assert_content(target, self.old if encrypted else None)
                self.assertEqual(before, {p.name: p.read_bytes() for p in repack.family_files(source)})

    def test_same_format_rotation_decryption_and_wrong_password_keep_existing_archives(self):
        for family in ("zip", "rar", "7z"):
            with self.subTest(family=family):
                source = self.root / ("source." + family)
                self.convert(self.seed, source, password_file=self.old)
                target = self.root / ("target." + family)
                self.convert(source, target, input_password_file=self.old, password_file=self.new)
                self.assert_content(target, self.new)
                previous = {p.name: p.read_bytes() for p in repack.family_files(target)}
                with self.assertRaises(archives.ArcTreeError):
                    self.convert(source, target, input_password_file=self.new, overwrite=True)
                self.assertEqual(previous, {p.name: p.read_bytes() for p in repack.family_files(target)})
                self.convert(source, target, input_password_file=self.old, no_encryption=True, overwrite=True)
                self.assert_content(target)

    def test_malicious_zip_paths_and_links_are_rejected_without_publication(self):
        for name, link in (("../escape", False), ("C:/escape", False), ("a:stream", False), ("link", True)):
            with self.subTest(name=name):
                bad = self.root / "bad.zip"
                with zipfile.ZipFile(bad, "w") as archive:
                    info = zipfile.ZipInfo(name)
                    if link:
                        info.create_system = 3
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(info, "../outside")
                before = bad.read_bytes()
                target = self.root / "bad-result.7z"
                with self.assertRaises(archives.ArcTreeError):
                    self.convert(bad, target)
                self.assertEqual(before, bad.read_bytes())
                self.assertFalse(repack.family_files(target))
                self.assertFalse((self.root / "escape").exists())

    def test_archives_containing_only_empty_directories_preserve_encryption(self):
        with zipfile.ZipFile(self.seed, "w") as archive:
            archive.writestr("empty/nested/", b"")
        for family in ("zip", "rar", "7z"):
            with self.subTest(family=family):
                source = self.root / ("empty." + family)
                self.convert(self.seed, source, password_file=self.old)
                target = self.root / ("again." + family)
                self.convert(source, target, input_password_file=self.old)
                reader = repack.reader_for(family, archives.load_archiver_configs(self.config))
                entries, encrypted = reader.inspect(repack.first_volume(target, repack.family_files(target)),
                                                    archives.read_password_file(self.old))
                self.assertTrue(encrypted)
                self.assertEqual({"empty": None, "empty/nested": None}, repack.validate_entries(entries))


@unittest.skipUnless(sys.platform.startswith("linux"), "Native Linux RAR and 7-Zip")
class NativeLinuxRarTests(unittest.TestCase):
    def test_shared_rar_profile_preserves_encrypted_contents_and_empty_directories(self):
        try:
            archives.resolve_executable("Rar")
            seven = archives.resolve_executable("7z")
        except archives.ArcTreeError as error:
            if error.return_code != archives.ExitCode.ARCHIVER_NOT_FOUND:
                raise
            self.skipTest("Native Linux RAR and 7-Zip are not installed")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Source"
            source.mkdir()
            (source / "папка").mkdir()
            (source / "empty" / "nested").mkdir(parents=True)
            payload = b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(4096))
            (source / "папка" / "данные.bin").write_bytes(payload)
            incoming = root / "source.7z"
            result = subprocess.run([str(seven), "a", "-t7z", str(incoming), "."], cwd=source,
                                    input=b"", capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            original = incoming.read_bytes()
            raw = json.loads(json.dumps(archives.DEFAULT_CONFIG))
            raw["volume_size_bytes"] = 65536
            config = root / "config.json"
            config.write_text(json.dumps(raw), encoding="utf-8")
            password = root / "password.txt"
            password.write_text("public пароль 123", encoding="utf-8")
            target = root / "result.rar"
            with redirect_stdout(StringIO()):
                paths = repack.repack(incoming, target, config=config, password_file=password)
            self.assertGreater(len(paths), 1)
            first = repack.first_volume(target, paths)
            restored = root / "restored"
            restored.mkdir()
            result = subprocess.run([str(seven), "x", "-y", "-o" + str(restored), str(first)],
                                    input=archives.read_password_file(password), capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual(payload, (restored / "папка" / "данные.bin").read_bytes())
            self.assertEqual([], list((restored / "empty" / "nested").iterdir()))
            self.assertEqual(original, incoming.read_bytes())


if __name__ == "__main__":
    unittest.main()
