import argparse
import io
import runpy
import sys
from typing import TextIO

import pytest

from stockpicker.cli import app, main
from stockpicker.cli.command import Command


def echo_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("word")


def echo(args: argparse.Namespace, out: TextIO) -> int:
    out.write(f"{args.word}\n")
    return 0


# Built the documented way: a module that imports Command, not app.
ECHO = Command("echo", "say a word", echo_arguments, echo)


def test_sp_with_no_command_prints_its_usage() -> None:
    out = io.StringIO()
    assert main([], out=out) == 0
    assert out.getvalue().startswith("usage: sp")


def test_a_registered_command_runs() -> None:
    out = io.StringIO()
    assert main(["echo", "hello"], commands=(ECHO,), out=out) == 0
    assert out.getvalue() == "hello\n"
    assert "echo" in app.parser((ECHO,)).format_help()


def test_an_unknown_command_is_rejected() -> None:
    with pytest.raises(SystemExit) as exited:
        main(["nope"], commands=(ECHO,), out=io.StringIO())
    assert exited.value.code == 2


def test_options_without_a_command_are_rejected() -> None:
    with pytest.raises(SystemExit) as exited:
        main(["--"], commands=(ECHO,), out=io.StringIO())
    assert exited.value.code == 2


def test_python_dash_m_stockpicker_runs_sp(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["stockpicker"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("stockpicker", run_name="__main__")
    assert exited.value.code == 0
    assert capsys.readouterr().out.startswith("usage: sp")
