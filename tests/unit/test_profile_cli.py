from pathlib import Path

import pytest
from click.testing import CliRunner
from typer.main import get_command
from website_cli.cli import app
from website_cli.registry import sites

from github_cli import GitHubClient
from github_cli.models import ProfileResult
from github_cli.module import definition


@pytest.mark.parametrize(
    ("subcommand", "flags", "expected"),
    [
        ("avatar", ["--reset"], {"image": None, "reset": True}),
        (
            "edit",
            ["--hide-local-time"],
            {"pronouns": None, "timezone": None, "show_local_time": False},
        ),
        ("pins", [], {"items": None}),
        ("pins", ["--clear"], {"items": []}),
        (
            "pins",
            ["--item", "alice/demo", "--item", "gist:1234"],
            {"items": ["alice/demo", "gist:1234"]},
        ),
        (
            "visibility",
            ["--private", "--hide-achievements"],
            {"private": True, "private_contributions": None, "achievements": False},
        ),
    ],
)
def test_profile_flags_select_typed_operation(
    monkeypatch, tmp_path: Path, subcommand, flags, expected
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])
    seen = []

    async def call(client, **kwargs):
        seen.append((client.username, kwargs))
        return ProfileResult(subcommand, False, {})

    monkeypatch.setattr(GitHubClient, "profile_" + subcommand, call)
    result = CliRunner().invoke(
        get_command(app), ["github", "profile", subcommand, "--account", "alice", *flags]
    )
    assert result.exit_code == 0, result.exception
    assert seen == [("alice", expected)]
