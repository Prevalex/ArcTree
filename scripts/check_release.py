"""Reject release uploads unless both built distributions have exactly the Git tag version."""
import argparse
import hashlib
from email import message_from_binary_file
from pathlib import Path
import tarfile
import zipfile


def validate_release(tag: str, versions: list[str]) -> str:
    """Return a tagged release version; reject development builds and mismatched artifacts."""
    version = tag.removeprefix("v")
    if not tag.startswith("v") or not version or not versions:
        raise ValueError("A v-prefixed version tag and built distributions are required")
    if "+" in version or ".dev" in version:
        raise ValueError("Development and local versions cannot be published by the release workflow")
    if any(candidate != version for candidate in versions):
        raise ValueError(f"Tag {tag!r} requires version {version!r} in every distribution; found {versions!r}")
    return version


def distribution_versions(directory: Path) -> list[str]:
    """Read wheel and sdist metadata without importing or extracting the package."""
    wheels, sources = list(directory.glob("*.whl")), list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        raise ValueError("Expected exactly one wheel and one sdist")
    with zipfile.ZipFile(wheels[0]) as wheel:
        metadata_name = next(name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
        with wheel.open(metadata_name) as metadata:
            wheel_version = message_from_binary_file(metadata)["Version"]
    with tarfile.open(sources[0]) as source:
        metadata_name = next(name for name in source.getnames() if name.count("/") == 1 and name.endswith("/PKG-INFO"))
        with source.extractfile(metadata_name) as metadata:
            source_version = message_from_binary_file(metadata)["Version"]
    return [wheel_version, source_version]


def distribution_hashes(directory: Path) -> dict[str, str]:
    """Hash the verified wheel and sdist by their published filenames."""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for pattern in ("*.whl", "*.tar.gz") for path in directory.glob(pattern)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("directory", type=Path)
    arguments = parser.parse_args()
    try:
        version = validate_release(arguments.tag, distribution_versions(arguments.directory))
    except (ValueError, OSError, StopIteration, tarfile.TarError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Release validation failed: {error}\n")
    print(f"Verified arctree {version} in wheel and sdist")


if __name__ == "__main__":
    main()
