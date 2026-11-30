"""Command-line parsing."""

import pytest

from boardfarm_ui import cli
from boardfarm_ui.cli import parse_args


def test_parse_defaults():
    a = parse_args([])
    assert (a.host, a.port, a.native, a.no_browser) == ("127.0.0.1", 8080, False, False)


def test_parse_multiple_files():
    a = parse_args(["--inventory", "a.json", "--inventory", "b.json", "--env", "e.json"])
    assert a.inventory == ["a.json", "b.json"] and a.env == ["e.json"]


def test_native_without_pywebview_exits_with_hint(monkeypatch, capsys):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--native"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert 'pip install "boardfarm-ui[native]"' in err and "gir1.2-webkit2-4.1" in err
