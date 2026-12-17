"""Tests for the CLI foundation."""

from typer.testing import CliRunner

from droidtree import __version__
from droidtree.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_info_uses_data_dir_override(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")  # stop Rich wrapping long temp paths
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0
    assert str(tmp_path) in result.output
    assert "not set" in result.output


def test_help_lists_info() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "info" in result.output
