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


# ---------------------------------------------------------------- search command


class _FakeGitHubClient:
    items: list[dict] = []
    error: Exception | None = None

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def search_repositories(self, query: str, **kwargs):
        if _FakeGitHubClient.error is not None:
            raise _FakeGitHubClient.error
        # Only answer the kernel query with one item so dedup is exercised.
        if "kernel" in query:
            return _FakeGitHubClient.items
        return []


def _api_item(repo_id: int, full_name: str) -> dict:
    owner, name = full_name.split("/", 1)
    return {
        "id": repo_id,
        "full_name": full_name,
        "name": name,
        "owner": {"login": owner},
        "html_url": f"https://github.com/{full_name}",
        "description": "desc",
        "stargazers_count": 7,
        "forks_count": 3,
        "updated_at": "2024-01-02T00:00:00Z",
        "topics": [],
    }


def test_search_renders_repositories(tmp_path, monkeypatch) -> None:
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = None
    _FakeGitHubClient.items = [_api_item(1, "someone/kernel_nothing_garnet")]

    result = runner.invoke(app, ["search", "garnet"])
    assert result.exit_code == 0
    assert "kernel_nothing_garnet" in result.output
    assert "Kernel (1)" in result.output


def test_search_invalid_codename_exits_2(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    result = runner.invoke(app, ["search", "bad codename!"])
    assert result.exit_code == 2
    assert "Invalid codename" in result.output


def test_search_github_error_exits_1(tmp_path, monkeypatch) -> None:
    from droidtree import cli
    from droidtree.core.github import GitHubAuthError

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = GitHubAuthError("Bad credentials")
    try:
        result = runner.invoke(app, ["search", "garnet"])
    finally:
        _FakeGitHubClient.error = None
    assert result.exit_code == 1
    assert "GitHub error" in result.output


def test_search_explain_shows_classification_and_factors(tmp_path, monkeypatch) -> None:
    from datetime import datetime, timezone
    from droidtree import cli

    monkeypatch.setenv("DROIDTREE_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(cli, "GitHubClient", _FakeGitHubClient)
    _FakeGitHubClient.error = None
    item = _api_item(1, "LineageOS/android_kernel_nothing_garnet")
    item["owner"]["type"] = "Organization"
    item["updated_at"] = datetime.now(timezone.utc).isoformat()
    _FakeGitHubClient.items = [item]
    try:
        result = runner.invoke(app, ["search", "garnet", "--explain"])
    finally:
        _FakeGitHubClient.items = []
    assert result.exit_code == 0
    assert "Official" in result.output
    assert "Why:" in result.output
    assert "Established organisation" in result.output
