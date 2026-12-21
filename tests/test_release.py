import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import call, patch
from urllib.error import HTTPError


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_release.py"
validate_release = runpy.run_path(str(SCRIPT))["validate_release"]
distribution_versions = runpy.run_path(str(SCRIPT))["distribution_versions"]
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    import wait_for_testpypi as index

    validate_source_run = runpy.run_path(str(SCRIPT.with_name("resume_release.py")))["validate_source_run"]


class TestPyPIIndexTests(unittest.TestCase):
    wheel = {"filename": "arctree-1.0-py3-none-any.whl", "hashes": {"sha256": "abc"}}
    source = {"filename": "arctree-1.0.tar.gz", "hashes": {"sha256": "def"}}
    expected = {wheel["filename"]: "abc", source["filename"]: "def"}

    def setUp(self):
        self.fetch = self.enterContext(patch.object(index, "urlopen"))
        self.clock = self.enterContext(patch.object(index, "time"))
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.clock.monotonic.side_effect = lambda: sum(c.args[0] for c in self.clock.sleep.call_args_list)

    def response(self, *files):
        return io.BytesIO(json.dumps({"files": files}).encode())

    def test_waits_through_temporary_failure_and_partial_index_until_both_files_match(self):
        self.fetch.side_effect = [
            HTTPError(index.INDEX, 503, "Unavailable", {}, None),
            self.response({**self.wheel, "filename": "arctree-1.0rc1-py3-none-any.whl"}, self.source),
            self.response(self.wheel, self.source),
        ]
        index.wait_for_index(self.expected)
        self.assertEqual([call(15), call(15)], self.clock.sleep.call_args_list)

    def test_timeout_reports_the_missing_file_and_limits_the_last_wait(self):
        self.fetch.side_effect = [self.response(self.wheel), self.response(self.wheel)]
        with self.assertRaisesRegex(TimeoutError, "17s: missing arctree-1[.]0[.]tar[.]gz"):
            index.wait_for_index(self.expected, timeout=17)
        self.assertEqual([call(15), call(2)], self.clock.sleep.call_args_list)

    def test_conflicting_or_withdrawn_files_and_forbidden_access_fail_immediately(self):
        for response, error in (
            (self.response({**self.wheel, "hashes": {"sha256": "other"}}), ValueError),
            (self.response({**self.source, "yanked": ""}), ValueError),
            (HTTPError(index.INDEX, 403, "Forbidden", {}, None), HTTPError),
        ):
            with self.subTest(response=response), self.assertRaises(error):
                self.fetch.side_effect = [response]
                index.wait_for_index(self.expected)
        self.clock.sleep.assert_not_called()


class ReleaseResumeTests(unittest.TestCase):
    def setUp(self):
        self.run = {"event": "push", "head_branch": "v0.1.0", "head_sha": "abc",
                    "path": ".github/workflows/publish.yml"}
        self.jobs = [{"name": "checks / Build wheel from sdist", "conclusion": "success"},
                     {"name": "checks / Windows installer with the tested wheel", "conclusion": "success"},
                     {"name": "checks / Tests", "conclusion": "success"},
                     {"name": "Publish verified distributions to TestPyPI", "conclusion": "success"}]

    def test_resume_accepts_only_the_original_verified_tag_run(self):
        validate_source_run(self.run, self.jobs, "v0.1.0", "abc")
        for field, value in (("event", "pull_request"), ("head_branch", "v0.2.0"), ("head_sha", "other")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_source_run({**self.run, field: value}, self.jobs, "v0.1.0", "abc")

    def test_resume_rejects_failed_checks_and_missing_testpypi_publication(self):
        for jobs in (self.jobs[:-1], self.jobs[:1] + self.jobs[2:],
                     [*self.jobs[:2], {"name": "checks / Tests", "conclusion": "failure"}, self.jobs[-1]]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                validate_source_run(self.run, jobs, "v0.1.0", "abc")


class ReleaseVersionTests(unittest.TestCase):
    def test_stable_and_prerelease_tags_must_match_every_distribution(self):
        for version in ("0.1.0", "0.2.0rc1"):
            with self.subTest(version=version):
                self.assertEqual(version, validate_release(f"v{version}", [version, version]))
        with self.assertRaises(ValueError):
            validate_release("v0.1.0", ["0.1.0", "0.2.0"])

    def test_untagged_dirty_and_development_builds_cannot_be_uploaded_as_releases(self):
        for tag, version in (("0.1.0", "0.1.0"), ("v0.1.0", "0.1.1.dev0+g123"),
                             ("v0.1.0.dev1", "0.1.0.dev1"), ("v0.1.0+g123", "0.1.0+g123")):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                validate_release(tag, [version, version])

    def test_cli_checks_actual_wheel_and_sdist_metadata_before_allowing_a_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with zipfile.ZipFile(directory / "arctree.whl", "w") as wheel:
                wheel.writestr("arctree.dist-info/METADATA", "Name: arctree\nVersion: 0.1.0\n")
            with tarfile.open(directory / "arctree.tar.gz", "w:gz") as source:
                data = b"Name: arctree\nVersion: 0.1.0\n"
                member = tarfile.TarInfo("arctree/PKG-INFO")
                member.size = len(data)
                source.addfile(member, io.BytesIO(data))
            for tag, expected in (("v0.1.0", 0), ("v0.2.0", 1)):
                with self.subTest(tag=tag):
                    result = subprocess.run([sys.executable, str(SCRIPT), tag, str(directory)],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(expected, result.returncode, result.stdout + result.stderr)


@unittest.skipUnless(os.environ.get("ARCTREE_TEST_BUILD") == "1", "Set ARCTREE_TEST_BUILD=1 for isolated tagged builds")
class TaggedBuildTests(unittest.TestCase):
    def test_tagged_sdist_and_wheel_keep_the_version_and_dirty_builds_fail_the_release_check(self):
        repository = SCRIPT.parents[1]
        with tempfile.TemporaryDirectory(prefix="arctree-tag-build-") as temporary:
            root = Path(temporary)
            checkout = root / "checkout"
            checkout.mkdir()
            files = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=repository)
            for relative in set(files.decode("utf-8").split("\0")) - {""}:
                target = checkout / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(repository / relative, target)

            def run(*arguments):
                result = subprocess.run([str(item) for item in arguments], cwd=checkout, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace", timeout=240)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                return result

            def commit():
                run("git", "-c", "user.name=Packaging Check", "-c", "user.email=packaging@example.invalid",
                    "commit", "--allow-empty", "-qm", "Packaging check")

            run("git", "init", "-q")
            run("git", "add", ".")
            commit()
            for version in ("0.1.0", "0.2.0rc1"):
                if version != "0.1.0":
                    commit()
                run("git", "tag", f"v{version}")
                output = root / version
                run(sys.executable, "-m", "build", "--outdir", output)
                self.assertEqual([version, version], distribution_versions(output))
                self.assertEqual(version, validate_release(f"v{version}", distribution_versions(output)))

            with (checkout / "README.md").open("a", encoding="utf-8") as readme:
                readme.write("\nDirty build check\n")
            output = root / "dirty"
            run(sys.executable, "-m", "build", "--outdir", output)
            versions = distribution_versions(output)
            self.assertTrue(all(".dev" in version for version in versions), versions)
            with self.assertRaises(ValueError):
                validate_release("v0.2.0rc1", versions)


if __name__ == "__main__":
    unittest.main()
