"""Compatibility entry point for arctree.backup; implementation lives in src/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from arctree import backup as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.run_cli())
else:
    sys.modules[__name__] = _implementation
