"""Reuse an interrupted release only after proving its tag, CI and published TestPyPI files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import urllib.request

from check_release import distribution_versions, validate_release


def validate_source_run(run: dict, jobs: list[dict], tag: str, commit: str) -> None:
    """Require the original tag run, successful checks and an already completed TestPyPI upload."""
    if (run.get("event") != "push" or run.get("head_branch") != tag or run.get("head_sha") != commit
            or run.get("path", "").split("@", 1)[0] != ".github/workflows/publish.yml"):
        raise ValueError("Source run must be the publish workflow for this exact tag and commit")
    checks = [job for job in jobs if job["name"].startswith("checks / ")]
    if (not checks or not any("Build wheel from sdist" in job["name"] for job in checks)
            or not any("Windows installer with the tested wheel" in job["name"] for job in checks)
            or any(job.get("conclusion") != "success" for job in checks)):
        raise ValueError("All original release checks must have succeeded")
    if not any(job["name"] == "Publish verified distributions to TestPyPI"
               and job.get("conclusion") == "success" for job in jobs):
        raise ValueError("The original TestPyPI upload must have succeeded")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_run_id", type=int)
    parser.add_argument("tag")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    version = validate_release(args.tag, distribution_versions(args.directory))
    commit = subprocess.check_output(["git", "rev-parse", "--verify", f"refs/tags/{args.tag}^{{commit}}"], text=True).strip()
    repository = os.environ["GITHUB_REPOSITORY"]

    def github(path: str) -> dict:
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repository}/{path}"], text=True))

    run = github(f"actions/runs/{args.source_run_id}")
    jobs = github(f"actions/runs/{args.source_run_id}/jobs?per_page=100")["jobs"]
    validate_source_run(run, jobs, args.tag, commit)
    with urllib.request.urlopen(f"https://test.pypi.org/pypi/arctree/{version}/json", timeout=30) as response:
        published = json.load(response)
    expected = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for pattern in ("*.whl", "*.tar.gz") for path in args.directory.glob(pattern)}
    actual = {item["filename"]: item["digests"]["sha256"] for item in published["urls"]}
    if actual != expected or any(item["yanked"] for item in published["urls"]):
        raise ValueError("Artifacts must exactly match the unyanked TestPyPI release")
    print(f"Verified original run {args.source_run_id}, tag {args.tag}, commit {commit} and TestPyPI hashes")


if __name__ == "__main__":
    main()
