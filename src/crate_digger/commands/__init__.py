"""Subcommands. Each module defines:

    NAME: str                      # subcommand name, e.g. "ytm"
    HELP: str                      # one-line description for `crate --help`
    add_arguments(parser) -> None  # register its options on an argparse subparser
    run(args) -> int               # do the work, return an exit code

To add a tool: create a module here and append it to COMMANDS.
"""

from . import inspect, rekordbox, soundcloud, split, tag, takeout, ytm

COMMANDS = [tag, ytm, soundcloud, split, takeout, rekordbox, inspect]
