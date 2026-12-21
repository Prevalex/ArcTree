"""Standalone options shared by the ArcTree and ArcRePack entry points."""
import argparse
from collections.abc import Sequence

from . import updates, version


class _StandaloneOption(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        # Valid standalone requests have already returned before archive parsing.
        parser.error(f"{option_string} must be used alone")


def add_standalone_options(parser: argparse.ArgumentParser) -> None:
    """Include standalone options in root help and reject them in archive commands."""
    parser.epilog = "Use each version or update option on its own."
    group = parser.add_mutually_exclusive_group()
    group.add_argument(*version.FLAGS, action=_StandaloneOption, nargs=0,
                       help="show version, implementation and installation method")
    for flag, description in updates.OPTIONS.items():
        group.add_argument(flag, action=_StandaloneOption, nargs=0, help=description)


def dispatch_standalone(program: str, argv: Sequence[str] | None) -> int | None:
    """Return an exit code for standalone requests or None to parse archive arguments."""
    if version.show_version(program, argv):
        return 0
    return updates.dispatch(argv)
