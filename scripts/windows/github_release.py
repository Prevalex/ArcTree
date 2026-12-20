"""Publish only the Windows ZIP tested by the release run, without replacing assets."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_release import distribution_versions, validate_release


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True).strip()


def prepare_assets(bundle: Path, wheel: Path, version: str) -> dict[Path, str]:
    """Check the embedded wheel byte for byte before naming the release files."""
    with zipfile.ZipFile(bundle) as archive:
        wheels = [name for name in archive.namelist() if name.lower().endswith(".whl")]
        if wheels != ["wheel/" + wheel.name] or archive.read(wheels[0]) != wheel.read_bytes():
            raise ValueError("Windows ZIP must contain exactly the verified wheel")
    target = bundle.with_name(f"ArcTree-{version}-Windows.zip")
    target.write_bytes(bundle.read_bytes())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    checksum = target.with_suffix(".zip.sha256")
    checksum.write_bytes(f"{digest}  {target.name}\n".encode("ascii"))
    return {target: digest, checksum: hashlib.sha256(checksum.read_bytes()).hexdigest()}


def missing_assets(release: dict, assets: dict[Path, str], marker: str, prerelease: bool) -> list[Path]:
    """Resume our own draft only. Never overwrite another release or conflicting bytes."""
    if marker not in (release["body"] or "") or release["prerelease"] != prerelease:
        raise ValueError("Release does not match this build")
    existing = {asset["name"]: asset for asset in release["assets"]}
    missing = []
    for path, digest in assets.items():
        if path.name not in existing and release["draft"]:
            missing.append(path)
        elif (path.name not in existing or existing[path.name]["state"] != "uploaded"
              or existing[path.name]["digest"] != "sha256:" + digest):
            raise ValueError(f"Missing or conflicting release asset: {path.name}")
    return missing


def publish(tag: str, commit: str, assets: dict[Path, str]) -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    version = tag.removeprefix("v")
    prerelease = bool(re.search(r"(?:a|b|rc)\d+", version))
    bundle = next(iter(assets))
    marker = f"<!-- ArcTree {commit} {assets[bundle]} -->"

    def check_tag():
        if gh("api", f"repos/{repo}/commits/refs/tags/{tag}", "--jq", ".sha") != commit:
            raise ValueError("The release tag no longer points to the verified commit")

    def find_release():
        # The public by-tag endpoint omits drafts after an interrupted upload.
        pages = json.loads(gh("api", f"repos/{repo}/releases?per_page=100", "--paginate", "--slurp"))
        matches = [r for page in pages for r in page if r["tag_name"] == tag]
        if len(matches) > 1:
            raise ValueError("Ambiguous GitHub release")
        return matches[0] if matches else None

    def wait_for_release(*, after_upload=False):
        # GitHub's list can lag a successful write. Retry only reads, never
        # the creation or upload itself, and reject conflicting bytes at once.
        for delay in (0, 1, 2, 4, 8, 16):
            if delay:
                time.sleep(delay)
            current = find_release()
            if current is not None:
                if not after_upload or not missing_assets(current, assets, marker, prerelease):
                    return current
        raise RuntimeError(f"GitHub did not return the expected release or assets for {tag}")

    check_tag()
    release = find_release()
    if release is None:
        notes = (
            f"**Windows** · `{bundle.name}` includes ArcTree and ArcRePack for Python and PowerShell. "
            "Verify the SHA-256 below, extract the ZIP and run `.\\Install-ArcTree.ps1 Install` in PowerShell. "
            "To update existing installations, including pipx 0.1.0, run `.\\Update-ArcTree.ps1` "
            "from the extracted directory.\n\n"
            f"[Windows setup and removal](https://github.com/{repo}/blob/{tag}/docs/windows.md) · "
            f"[ArcTree](https://github.com/{repo}/blob/{tag}/docs/arctree.md) · "
            f"[ArcRePack](https://github.com/{repo}/blob/{tag}/docs/arcrepack.md) · "
            f"[PyPI](https://pypi.org/project/arctree/{version}/)\n\n"
            f"SHA-256 — `{assets[bundle]}`\n\n{marker}"
        )
        gh("release", "create", tag, "--verify-tag", "--draft", "--generate-notes",
           "--title", f"ArcTree / ArcRePack {version}", "--notes", notes,
           *(["--prerelease"] if prerelease else []))
        release = wait_for_release()
    missing = missing_assets(release, assets, marker, prerelease)
    if missing:
        gh("release", "upload", tag, *map(str, missing))
        release = wait_for_release(after_upload=True)
    if release["draft"]:
        check_tag()
        gh("api", f"repos/{repo}/releases/{release['id']}", "-X", "PATCH", "-F", "draft=false")
    print(f"https://github.com/{repo}/releases/tag/{tag}")


if __name__ == "__main__":
    tag = os.environ["RELEASE_TAG"]
    dist = Path("dist")
    version = validate_release(tag, distribution_versions(dist))
    wheel, = dist.glob("arctree-*.whl")
    assets = prepare_assets(Path("installer/ArcTree-Windows.zip"), wheel, version)
    publish(tag, os.environ["RELEASE_COMMIT"], assets)
