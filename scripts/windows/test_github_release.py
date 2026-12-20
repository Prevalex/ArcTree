import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import github_release as release


class WindowsReleaseTests(unittest.TestCase):
    def test_renaming_preserves_tested_zip_and_requires_the_exact_wheel(self):
        with tempfile.TemporaryDirectory() as tmp:
            wheel = Path(tmp) / "arctree.whl"
            wheel.write_bytes(b"tested")
            bundle = Path(tmp) / "ArcTree-Windows.zip"
            with ZipFile(bundle, "w") as archive:
                archive.write(wheel, "wheel/" + wheel.name)
            assets = release.prepare_assets(bundle, wheel, "0.1.1")
            target, checksum = assets
            self.assertEqual(bundle.read_bytes(), target.read_bytes())
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
            self.assertEqual(f"{digest}  ArcTree-0.1.1-Windows.zip\n", checksum.read_text())
            wheel.write_bytes(b"different")
            with self.assertRaises(ValueError):
                release.prepare_assets(bundle, wheel, "0.1.1")

    def test_only_missing_draft_assets_can_be_added(self):
        assets = {Path("setup.zip"): "abc", Path("setup.zip.sha256"): "def"}
        draft = dict(body="marker", draft=True, prerelease=False,
                     assets=[dict(name="setup.zip", state="uploaded", digest="sha256:abc")])
        self.assertEqual([Path("setup.zip.sha256")], release.missing_assets(draft, assets, "marker", False))
        for change in (dict(draft=False), dict(body="manual"), dict(prerelease=True),
                       dict(assets=[dict(name="setup.zip", state="uploaded", digest="sha256:other")])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.missing_assets(draft | change, assets, "marker", False)

    @patch.dict(os.environ, GITHUB_REPOSITORY="owner/ArcTree")
    @patch.object(release, "gh")
    def test_prerelease_is_published_only_after_remote_hashes_match_and_tag_is_rechecked(self, gh):
        draft = dict(id=7, tag_name="v0.2.0rc1", body="<!-- ArcTree commit abc -->",
                     draft=True, prerelease=True, assets=[])
        uploaded = draft | dict(assets=[dict(name="setup.zip", state="uploaded", digest="sha256:abc")])
        assets = {Path("setup.zip"): "abc"}
        for commit in ("commit", "moved"):
            gh.reset_mock()
            gh.side_effect = ["commit", "[[]]", "", json.dumps([[draft]]), "", json.dumps([[uploaded]]), commit, ""]
            if commit == "commit":
                release.publish(draft["tag_name"], "commit", assets)
                self.assertIn("--prerelease", gh.call_args_list[2].args)
                self.assertIn("draft=false", gh.call_args.args)
            else:
                with self.assertRaises(ValueError):
                    release.publish(draft["tag_name"], "commit", assets)
                self.assertNotIn("draft=false", gh.call_args.args)


if __name__ == "__main__":
    unittest.main()
