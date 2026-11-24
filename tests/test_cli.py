"""Tests for the top-level CLI dispatcher."""

import pytest

from crate_digger import cli
from crate_digger.commands import COMMANDS


def test_every_command_follows_the_interface():
    names = [m.NAME for m in COMMANDS]
    assert len(names) == len(set(names))
    for m in COMMANDS:
        assert m.HELP and callable(m.add_arguments) and callable(m.run)


@pytest.mark.parametrize("name", [m.NAME for m in COMMANDS])
def test_subcommand_help(name, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([name, "--help"])
    assert e.value.code == 0
    assert "usage: crate " + name in capsys.readouterr().out


def test_top_level_help_lists_commands(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    for m in COMMANDS:
        assert m.NAME in out


def test_no_args_prints_help(capsys):
    assert cli.main([]) == 1
    assert "<command>" in capsys.readouterr().out


def test_bare_path_defaults_to_tag(monkeypatch):
    seen = {}
    from crate_digger.commands import tag

    monkeypatch.setattr(tag, "run", lambda args: seen.setdefault("dir", args.input_directory) and 0)
    parser = cli.create_parser()  # rebuild so set_defaults picks up the patched run
    monkeypatch.setattr(cli, "create_parser", lambda: parser)
    for sub in parser._subparsers._group_actions[0].choices.values():
        if sub.prog.endswith(" tag"):
            sub.set_defaults(_run=tag.run)
    cli.main(["--dry-run", "/some/music"])
    assert str(seen["dir"]) == "/some/music"
