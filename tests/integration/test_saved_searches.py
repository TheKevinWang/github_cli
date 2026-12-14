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
from github_cli.search import SavedSearchResult
from github_cli.site import STATE, Page
from github_cli.workflows import saved_searches as ss


class SearchBrowser:
    def __init__(self, entries=()):
        self.entries = dict(entries)
        self.login = "alice"
        self.screen = "home"
        self.changes = 0
        self.name = self.query = self.old = ""
        self.lose = self.reject = False
        self.controls = {}

    async def navigate(self, url):
        assert url == "https://github.com/"
        self.screen = "home"

    async def evaluate_json(self, expr):
        if expr == STATE:
            return {"login": self.login, "url": "https://github.com/"}
        assert expr == ss.EDITOR
        return {
            "title": self.screen,
            "name": self.name,
            "query": self.query,
            "ready": bool(self.name and self.query),
            "alert": self.reject,
            "invalid": False,
            "rows": [
                {"name": k, "query": v, "edit": True, "remove": True}
                for k, v in self.entries.items()
            ]
            if self.screen == ss.LIST
            else [],
        }

    async def snapshot(self):
        choices = {
            "home": ['button "Open quick search dialog, type / to search"'],
            "quick": ['combobox "Search or jump to"', 'option "Manage saved searches, Action"'],
            ss.LIST: [
                choice
                for name in self.entries
                for choice in [f'button "Edit {name}"', f'button "Delete {name}"']
            ]
            + ['button "Create saved search"'],
            ss.CREATE: ['textbox "Name *"', 'textbox "Query *"', 'button "Create saved search"'],
            ss.UPDATE: ['textbox "Name *"', 'textbox "Query *"', 'button "Update saved search"'],
        }[self.screen]
        self.controls = {f"e{i}": choice for i, choice in enumerate(choices)}
        return BrowserSnapshot(
            "\n".join(f"- {choice} [ref={ref}]" for ref, choice in self.controls.items()),
            "s",
            tuple(SnapshotReference("b", "s", "main", ref) for ref in self.controls),
        )

    async def fill(self, ref, value):
        control = self.controls[ref.ref]
        if control.startswith("combobox"):
            assert value == "saved:"
        elif "Name" in control:
            self.name = value
        else:
            self.query = value

    async def click(self, ref):
        label = self.controls[ref.ref].split('"', 1)[1][:-1]
        if self.screen == "home":
            self.screen = "quick"
        elif self.screen == "quick":
            self.screen = ss.LIST if self.entries else ss.CREATE
            self.name, self.query = "", "saved:"
        elif self.screen == ss.LIST and label == ss.CREATE:
            self.screen, self.name, self.query = ss.CREATE, "", ""
        elif self.screen == ss.LIST and label.startswith("Edit "):
            self.old = self.name = label[5:]
            self.query = self.entries[self.old]
            self.screen = ss.UPDATE
        else:
            self.changes += 1
            if not self.reject:
                if label.startswith("Delete "):
                    del self.entries[label[7:]]
                else:
                    if self.screen == ss.UPDATE:
                        del self.entries[self.old]
                    self.entries[self.name] = self.query
                self.screen = ss.LIST if self.entries else ss.CREATE
                self.name, self.query = "", "saved:"
            if self.lose:
                raise TimeoutError


@pytest.fixture
def client():
    return SimpleNamespace(username="alice", account=None)


async def test_search_lifecycle_and_idempotency(client):
    browser = SearchBrowser()
    page = Page(browser, 0.1)
    assert not (await ss.search_list(page, client)).searches
    assert (await ss.search_create(page, client, name="Notes", query="repo:a/b")).changed
    assert not (await ss.search_create(page, client, name="Notes", query="repo:a/b")).changed
    updated = await ss.search_update(page, client, name="notes", new_name="Other", query="is:open")
    assert updated.searches[0].name == "Other" and updated.searches[0].query == "is:open"
    assert (await ss.search_delete(page, client, name="Other")).changed
    assert not (await ss.search_delete(page, client, name="Other")).changed
    assert len(browser.entries) == 0 and browser.changes == 3


async def test_other_searches_and_identity_are_guarded(client):
    browser = SearchBrowser([("A", "is:open"), ("B", "is:closed")])
    page = Page(browser, 0.1)
    with pytest.raises(OperationError) as error:
        await ss.search_update(page, client, name="A", new_name="b")
    assert error.value.code == "NAME_CONFLICT"
    with pytest.raises(OperationError) as error:
        await ss.search_create(page, client, name="a", query="repo:other/repo")
    assert error.value.code == "NAME_CONFLICT"
    with pytest.raises(OperationError) as error:
        await ss.search_update(page, client, name="missing", query="changed")
    assert error.value.code == "NOT_FOUND"
    browser.login = "other"
    with pytest.raises(OperationError) as error:
        await ss.search_delete(page, client, name="A")
    assert error.value.code == "ACCOUNT_MISMATCH" and browser.changes == 0


@pytest.mark.parametrize("applied", [True, False])
async def test_lost_reply_reconciled_once(client, applied):
    browser = SearchBrowser([("Other", "unchanged")])
    browser.lose = True
    browser.reject = not applied
    page = Page(browser, 0.1)
    if applied:
        assert (await ss.search_create(page, client, name="New", query="term")).changed
    else:
        with pytest.raises(OperationError) as error:
            await ss.search_create(page, client, name="New", query="term")
        assert error.value.code == "OUTCOME_UNKNOWN"
    assert browser.changes == 1 and browser.entries["Other"] == "unchanged"


@pytest.mark.parametrize(
    ("subcommand", "flags", "expected"),
    [
        ("list", [], {}),
        ("create", ["name", "--query", "repo:a/b"], {"name": "name", "query": "repo:a/b"}),
        (
            "update",
            ["name", "--new-name", "new"],
            {"name": "name", "new_name": "new", "query": None},
        ),
        ("delete", ["name"], {"name": "name"}),
    ],
)
def test_saved_search_commands(monkeypatch, tmp_path, subcommand, flags, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sites._loaded, "github", definition())
    monkeypatch.setattr(sites, "names", lambda: ["github"])
    seen = []

    async def method(self, **kwargs):
        seen.append(kwargs)
        return SavedSearchResult(subcommand, False, [])

    monkeypatch.setattr(GitHubClient, "saved_search_" + subcommand, method)
    result = CliRunner().invoke(
        get_command(app), ["github", "saved-search", subcommand, "--account", "alice", *flags]
    )
    assert result.exit_code == 0, result.exception
    assert seen == [expected]
