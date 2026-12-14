from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from typer.main import get_command
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.cli import app
from website_cli.errors import OperationError
from website_cli.registry import sites

from github_cli import GitHubClient
from github_cli.module import definition
from github_cli.repo_settings import RepositorySettingsResult
from github_cli.site import STATE, Page
from github_cli.workflows import repo_settings as repo


class Browser:
    def __init__(self):
        self.url = "https://github.com/alice/demo/settings"
        self.login = "alice"
        self.nwo = "alice/demo"
        self.private = False
        self.image = ""
        self.enabled = {"auto_close": True, "archive_lfs": False, "review": False, "push": False}
        self.count = "5"
        self.changes = 0
        self.drop = self.lose = False
        self.tab = self

    async def navigate(self, url):
        self.url = url

    @asynccontextmanager
    async def work_tab(self):
        yield self

    async def evaluate_json(self, expr, **kwargs):
        if expr == STATE:
            return {"url": self.url, "login": self.login}
        assert expr == repo.GENERAL
        base = "/alice/demo/settings/"
        paths = {
            "auto_close": "update_issue_settings",
            "archive_lfs": "update_archive_settings",
            "review": "code_review_limits",
            "push": "update_push_settings",
        }
        fields = {
            key: {
                "visible": True,
                "disabled": False,
                "form": base + path,
                "checked": self.enabled[key],
            }
            for key, path in paths.items()
        }
        return {
            **fields,
            "settings": True,
            "private": self.private,
            "nwo": self.nwo,
            "count": self.count,
            "countForm": base + paths["push"],
            "countMax": "10",
            "preview": None
            if self.private
            else {
                "id": self.image,
                "url": None,
                "form": base + "open-graph-image",
                "removeForm": base + "open-graph-image",
                "confirm": "Are you sure you want to remove alice/demo's promotional image?",
            },
        }

    async def snapshot(self):
        lines = [
            'checkbox "Auto-close issues with merged linked pull requests"',
            'checkbox "Include Git LFS objects in archives"',
            'checkbox "Limit to users explicitly granted read or higher access"',
            'checkbox "Limit how many branches and tags can be updated in a single push"',
            'spinbutton "Up to branches and tags can be updated in a push"',
            'button "Edit"',
            'menuitem "Remove image"',
        ]
        return BrowserSnapshot(
            "\n".join(f"- {v} [ref=e{i}]" for i, v in enumerate(lines)),
            "s",
            tuple(SnapshotReference("b", "s", "main", f"e{i}") for i in range(len(lines))),
        )

    async def click(self, ref):
        if ref.ref in ("e4", "e5"):
            return
        key = {"e0": "auto_close", "e1": "archive_lfs", "e2": "review", "e3": "push"}[ref.ref]
        self.changes += 1
        if not self.drop:
            self.enabled[key] = not self.enabled[key]
        if self.lose:
            raise TimeoutError

    async def press_key(self, key):
        if key == "Control+a":
            self.count = ""
        elif key == "Tab":
            self.changes += 1
        else:
            assert key.isdigit()
            self.count += key

    async def query_selector_all(self, selector):
        assert selector == (
            "file-attachment.js-upload-repository-image input#repo-image-file-input[type=file]:enabled"
        )
        return [self]

    async def send_file(self, path):
        self.changes += 1
        self.image = "25"


@pytest.fixture
def client():
    return SimpleNamespace(username="alice", account=None)


@pytest.mark.parametrize("workflow", [repo.auto_close_issues, repo.archive_lfs, repo.review_limits])
async def test_boolean_settings_only_write_changes(client, workflow):
    browser = Browser()
    page = Page(browser, 0.1)
    old = await workflow(page, client, repository="alice/demo")
    enabled = not old.values["enabled"]
    changed = await workflow(page, client, repository="alice/demo", enabled=enabled)
    same = await workflow(page, client, repository="alice/demo", enabled=enabled)
    assert changed.values == {"enabled": enabled} and changed.changed and not same.changed
    assert browser.changes == 1


@pytest.mark.parametrize("lost,expected", [(True, True), (False, False)])
async def test_nonreplay_and_target_guards(client, lost, expected):
    browser = Browser()
    page = Page(browser, 0.08)
    browser.lose = lost
    browser.drop = not lost
    if expected:
        result = await repo.archive_lfs(page, client, repository="alice/demo", enabled=True)
        assert result.changed
    else:
        with pytest.raises(OperationError) as error:
            await repo.archive_lfs(page, client, repository="alice/demo", enabled=True)
        assert error.value.code == "OUTCOME_UNKNOWN"
    browser.nwo = "other/demo"
    with pytest.raises(OperationError) as error:
        await repo.archive_lfs(page, client, repository="alice/demo", enabled=False)
    assert error.value.code == "ACCESS_DENIED" and browser.changes == 1


async def test_preview_unavailable_upload_clear(client, tmp_path, monkeypatch):
    browser = Browser()
    page = Page(browser, 0.1)
    browser.private = True
    assert not (await repo.social_preview(page, client, repository="alice/demo")).values[
        "available"
    ]
    with pytest.raises(OperationError) as err:
        await repo.social_preview(page, client, repository="alice/demo", clear=True)
    assert err.value.code == "SETTING_UNAVAILABLE"
    file = tmp_path / "preview.png"
    file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fixture")
    browser.private = False
    assert (await repo.social_preview(page, client, repository="alice/demo", image=file)).values[
        "image_id"
    ] == "25"

    async def confirm(page, action, *, path, prompt):
        assert action.ref == "e6" and path == "/alice/demo/settings" and "alice/demo" in prompt
        browser.image = ""
        browser.changes += 1

    monkeypatch.setattr(repo, "confirm_click", confirm)
    assert (await repo.social_preview(page, client, repository="alice/demo", clear=True)).changed
    assert not (
        await repo.social_preview(page, client, repository="alice/demo", clear=True)
    ).changed
    assert browser.changes == 2


async def test_push_limit_enable_update_disable(client):
    browser = Browser()
    page = Page(browser, 0.1)
    assert (await repo.push_limit(page, client, repository="alice/demo")).values["maximum"] is None
    with pytest.raises(OperationError):
        await repo.push_limit(page, client, repository="alice/demo", maximum=11)
    for value in (3, 4):
        assert (await repo.push_limit(page, client, repository="alice/demo", maximum=value)).values[
            "maximum"
        ] == value
    assert (await repo.push_limit(page, client, repository="alice/demo", disable=True)).changed
    assert browser.changes == 4


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        ("social-preview", ["--clear"], {"clear": True, "image": None}),
        ("auto-close-issues", ["--disable"], {"enabled": False}),
        ("archive-lfs", ["--enable"], {"enabled": True}),
        ("review-limits", [], {"enabled": None}),
        ("push-limit", ["--maximum", "3"], {"maximum": 3, "disable": False}),
    ],
)
def test_unified_repo_commands(monkeypatch, tmp_path, command, args, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])
    called = []

    async def method(self, **kwargs):
        called.append(kwargs)
        return RepositorySettingsResult("alice/demo", command, False, {})

    monkeypatch.setattr(GitHubClient, "repo_" + command.replace("-", "_"), method)
    result = CliRunner().invoke(
        get_command(app), ["github", "repo", command, "alice/demo", "--account", "alice", *args]
    )
    assert result.exit_code == 0, result.exception
    assert called == [{"repository": "alice/demo", **expected}]
