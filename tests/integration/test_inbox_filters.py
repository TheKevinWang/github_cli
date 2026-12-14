from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.account_settings import register_account_cli
from github_cli.api import GitHubClient
from github_cli.cli import common
from github_cli.workflows import inbox_filters as inbox
from github_cli.workflows.settings_save import SAVE_MARKER


class Dialog:
    timeout = 1

    def __init__(self):
        self.browser = SimpleNamespace(fill=self.fill, click=self.submit)
        self.saved = {"NF_1": ("Original", "reason:mention"), "NF_2": ("Other", "reason:assign")}
        self.login = "alice"
        self.revision = 0
        self.actions = []
        self.lost = False

    async def navigate(self, path):
        assert path == "/notifications"
        self.staged = dict(self.saved)
        self.creating = False
        self.open = False

    async def state(self):
        return {"url": "https://github.com/notifications", "login": self.login}

    async def click(self, pattern):
        if "Customize filters" in pattern:
            self.open = True
        elif "Create new filter" in pattern:
            self.creating = True
            self.staged[""] = ("", "")
        else:
            pytest.fail(pattern)

    def fields(self):
        assert self.open
        controls = {}
        forms = {"": {}}
        rows = self.staged
        for i, (key, (name, query)) in enumerate(rows.items()):
            row = {"name": name, "query": query}
            for offset, (field, label) in enumerate(
                (
                    ("nameInput", "Inbox name"),
                    ("queryInput", "Filter inbox by…"),
                    ("save", "Update" if key else "Create"),
                    ("delete", "Delete this inbox"),
                )
            ):
                if not key and field == "delete":
                    continue
                ref = "e" + str(i * 4 + offset)
                controls[ref] = (key, field, label)
                if field in ("nameInput", "queryInput"):
                    ix = i
                    count = len(rows)
                elif key:
                    ix = i
                    count = len(self.saved)
                else:
                    ix = 0
                    count = 1
                row[field] = {"index": ix, "count": count, "label": label}
            forms[key] = row
        return forms, controls

    async def evaluate(self, expression):
        if expression == inbox.FORMS:
            return self.fields()[0]
        assert expression == SAVE_MARKER
        return self.revision

    async def snapshot(self):
        controls = self.fields()[1]
        lines = []
        refs = []
        for ref, (_, field, label) in controls.items():
            role = "textbox" if field in ("nameInput", "queryInput") else "button"
            lines.append(f'- {role} "{label}" [ref={ref}]')
            refs.append(SnapshotReference("b", "s", "main", ref))
        return BrowserSnapshot("\n".join(lines), "s", tuple(refs))

    async def fill(self, ref, value):
        key, field, _ = self.fields()[1][ref.ref]
        name, query = self.staged[key]
        self.staged[key] = (value, query) if field == "nameInput" else (name, value)

    async def submit(self, ref):
        key, field, _ = self.fields()[1][ref.ref]
        self.actions.append((key, field))
        if field == "delete":
            self.saved.pop(key)
        else:
            self.saved[key or "NF_new"] = self.staged[key]
        self.revision += 1
        if self.lost:
            raise TimeoutError


async def test_custom_filter_crud_readback_with_multiple_similarly_labeled_rows(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(inbox, "protected", protected)
    page = Dialog()
    client = SimpleNamespace(username="alice")
    assert len((await inbox.filters_list(page, client)).filters) == 2
    created = await inbox.filters_create(page, client, name="My filter", query="reason:comment")
    assert created.changed and created.filters[0].id == "NF_new"
    unchanged = await inbox.filters_create(page, client, name="My filter", query="reason:comment")
    assert not unchanged.changed
    with pytest.raises(OperationError) as conflict:
        await inbox.filters_create(page, client, name="My filter", query="reason:assign")
    assert conflict.value.code == "NAME_CONFLICT"
    page.lost = True
    edited = await inbox.filters_edit(
        page, client, filter_id="NF_2", query="reason:review_requested"
    )
    assert edited.filters == [inbox.InboxFilter("NF_2", "Other", "reason:review_requested")]
    removed = await inbox.filters_delete(page, client, filter_id="NF_new")
    assert removed.changed and page.saved["NF_1"] == ("Original", "reason:mention")
    assert not (await inbox.filters_delete(page, client, filter_id="NF_new")).changed
    assert page.actions == [("", "save"), ("NF_2", "save"), ("NF_new", "delete")]
    page.login = "other-owner"
    with pytest.raises(OperationError) as error:
        await inbox.filters_delete(page, client, filter_id="NF_1")
    assert error.value.code == "ACCOUNT_MISMATCH" and "NF_1" in page.saved


def test_filter_commands_use_registered_operations():
    root = click.Group()
    calls = []
    register_account_cli(root, common, lambda ctx, name, args, **kwargs: calls.append((name, args)))
    for action, flags in (
        ("list", []),
        ("create", ["--name", "N", "--query", "reason:assign"]),
        ("edit", ["--id", "NF_1", "--name", "Edited"]),
        ("delete", ["--id", "NF_1"]),
    ):
        result = CliRunner().invoke(root, ["account", "notifications", "filters", action, *flags])
        assert result.exit_code == 0, result.output
        assert calls[-1][0] == "account.filters." + action


async def test_typed_client_can_create_and_rename_filters(monkeypatch):
    client = GitHubClient.__new__(GitHubClient)
    calls = []

    async def execute(binding, args):
        calls.append((binding.spec.name, binding.argument_codec.decode(args)))
        return inbox.InboxFilterResult(False, [])

    monkeypatch.setattr(client, "_execute", execute)
    await client.account_filters_create(name="New", query="reason:assign")
    await client.account_filters_edit(filter_id="NF_1", name="Renamed")
    assert calls == [
        ("account.filters.create", {"name": "New", "query": "reason:assign"}),
        ("account.filters.edit", {"filter_id": "NF_1", "name": "Renamed", "query": None}),
    ]
