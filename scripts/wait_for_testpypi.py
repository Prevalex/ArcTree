"""Wait for the CI artifacts to appear in the TestPyPI index used by pip."""
import argparse
from http.client import IncompleteRead
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from check_release import distribution_hashes, distribution_versions, validate_release


INDEX = "https://test.pypi.org/simple/arctree/"


def missing_files(expected: dict[str, str], timeout: float) -> list[str]:
    """Reject conflicting or withdrawn files immediately, even during a partial upload."""
    # Use pip's Accept header because the index cache can vary by representation.
    request = Request(INDEX, headers={
        "Accept": "application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html; q=0.1, text/html; q=0.01",
    })
    with urlopen(request, timeout=timeout) as response:
        files = json.load(response)["files"]
    missing = set(expected)
    for item in files:
        name = item["filename"]
        if name not in expected:
            continue
        if item.get("yanked", False) is not False:
            raise ValueError(f"TestPyPI has withdrawn {name}")
        if item["hashes"].get("sha256") != expected[name]:
            raise ValueError(f"TestPyPI SHA-256 does not match CI for {name}")
        missing.discard(name)
    return sorted(missing)


def wait_for_index(expected: dict[str, str], timeout: int = 720, interval: int = 15) -> None:
    """Poll immediately, retrying only missing files and temporary network failures."""
    start = time.monotonic()
    deadline = start + timeout
    reason = "no index response"
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            missing = missing_files(expected, min(15, remaining))
        except HTTPError as error:
            error.close()
            if error.code not in (404, 408, 429) and not 500 <= error.code < 600:
                raise
            reason = f"HTTP {error.code}"
        except (URLError, TimeoutError, ConnectionError, IncompleteRead) as error:
            reason = str(error)
        else:
            if not missing:
                print(f"Verified TestPyPI index after {time.monotonic() - start:.0f}s: {', '.join(sorted(expected))}")
                return
            reason = "missing " + ", ".join(missing)
        now = time.monotonic()
        print(f"Waiting for {INDEX} ({now - start:.0f}/{timeout}s): {reason}", flush=True)
        time.sleep(max(0, min(interval, deadline - now)))
    raise TimeoutError(f"TestPyPI index not ready after {timeout}s: {reason}. Re-run failed jobs only.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    validate_release(args.tag, distribution_versions(args.directory))
    wait_for_index(distribution_hashes(args.directory))


if __name__ == "__main__":
    main()
