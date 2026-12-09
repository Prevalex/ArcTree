"""Compatibility entry point for arctree.archive_common; implementation lives in src/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from arctree import archive_common as _implementation

sys.modules[__name__] = _implementation
