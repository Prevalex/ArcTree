"""Run the backup CLI with python -m arctree."""
from .backup import run_cli

if __name__ == "__main__":
    raise SystemExit(run_cli())
