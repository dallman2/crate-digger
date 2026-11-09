"""Top-level `crate` / `crate-digger` command: dispatches to subcommands."""

import argparse
import sys

from . import __version__
from .commands import COMMANDS

DEFAULT = "tag"  # `crate-digger <dir>` (no subcommand) keeps meaning `crate-digger tag <dir>`


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crate",
        description="Crate-Digger: CLI tools for building and repairing a music library.",
        epilog="Run `crate <command> --help` for a command's options.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    for mod in COMMANDS:
        p = sub.add_parser(
            mod.NAME,
            help=mod.HELP,
            description=getattr(mod, "DESCRIPTION", mod.HELP),
            epilog=getattr(mod, "EPILOG", None),
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        mod.add_arguments(p)
        p.set_defaults(_run=mod.run)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    names = {m.NAME for m in COMMANDS}
    if argv and argv[0] not in names and argv[0] not in ("-h", "--help", "--version"):
        argv.insert(0, DEFAULT)  # backward compatibility with the old single-command CLI

    parser = create_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "_run", None):
        parser.print_help()
        return 1
    return args._run(args) or 0


if __name__ == "__main__":
    sys.exit(main())
