"""Expose only the private pip target alongside the isolated standard library."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.argv.pop(0)
if sys.argv[0] == "arctree-py":
    from arctree.backup import run_cli
elif sys.argv[0] == "arcrepack-py":
    from arctree.repack import run_cli
elif sys.argv[0] == "arctree-rename-slash-py":
    from arctree.rename_slash import run_cli
else:
    raise SystemExit("Unknown ArcTree command")

raise SystemExit(run_cli())
