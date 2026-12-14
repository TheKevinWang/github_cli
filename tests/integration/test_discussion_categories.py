from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from website_cli.errors import OperationError

from github_cli.repo_discussions import CategoryInput, SectionInput, register_discussion_commands
from github_cli.site import STATE, Page
from github_cli.workflows import discussion_categories as discussion

DATA = {
    "repo": "alice/demo",
    "categories": [
        {"name": "General", "slug": "general", "section": None},
        {"name": "Ideas", "slug": "ideas", "section": "Community"},
    ],
    "sections": [{"name": "Community"}],
}


class Browser:
    def __init__(self, data):
        self.data = data
        self.login = "alice"
        self.url = ""

    async def navigate(self, url):
        self.url = url

    async def evaluate_json(self, expression):
        if expression == STATE:
            return {"login": self.login, "url": self.url}
        assert expression == discussion.NAVIGATION
        return self.data


async def test_repository_navigation_rejects_malformed_or_wrong_scope():
    client = SimpleNamespace(username="alice", account=None)
    assert await discussion._navigation(Page(Browser(DATA)), client, "alice/demo") == DATA
    for data in (
        dict(DATA, repo="other/demo"),
        dict(DATA, categories=[]),
        dict(DATA, sections=[None]),
    ):
        with pytest.raises(OperationError) as caught:
            await discussion._navigation(Page(Browser(data)), client, "alice/demo")
        assert caught.value.code == "UI_CHANGED"
    assert discussion._section_categories(DATA, "Community") == ["Ideas"]
    assert discussion._named(DATA["categories"], "GENERAL") == DATA["categories"][0]


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (CategoryInput, {"action": "delete", "name": "General"}),
        (CategoryInput, {"action": "delete", "name": "General", "move_to": "general"}),
        (CategoryInput, {"name": "General"}),
        (CategoryInput, {"action": "update", "name": "General"}),
        (SectionInput, {"action": "create", "name": "Team", "categories": ["Ideas", "ideas"]}),
    ],
)
def test_invalid_edits(model, data):
    with pytest.raises(ValidationError):
        model(repository="alice/demo", **data)


def test_discussion_command_flags_distinguish_omitted_and_cleared_sections():
    cli = click.Group()
    calls = []
    register_discussion_commands(
        cli, lambda f: f, lambda ctx, operation, data, **options: calls.append((operation, data))
    )
    runner = CliRunner()
    commands = [
        (
            ["discussion-sections", "update", "alice/demo", "Community", "--new-name", "Open"],
            "categories",
            None,
        ),
        (
            ["discussion-sections", "update", "alice/demo", "Community", "--clear-categories"],
            "categories",
            [],
        ),
        (
            ["discussion-categories", "update", "alice/demo", "General", "--no-section"],
            "section",
            "",
        ),
        (
            ["discussion-categories", "delete", "alice/demo", "General", "--move-to", "Ideas"],
            "move_to",
            "Ideas",
        ),
    ]
    for command, key, expected in commands:
        result = runner.invoke(cli, command)
        assert result.exit_code == 0, result.exception
        assert calls[-1][1][key] == expected


async def test_category_create_update_delete_reconcile_and_idempotency(monkeypatch):
    entries = {"General": {"name": "General", "description": "Chat"}}
    draft = {}
    writes = []
    client = SimpleNamespace(username="alice")

    async def navigation(page, client, repository):
        return {
            "repo": repository,
            "sections": [],
            "categories": [
                {"name": name, "slug": name.lower(), "section": None} for name in entries
            ],
        }

    async def manager(*args):
        return "/alice/demo/discussions/categories"

    async def rows(*args):
        return [{"name": name, "kind": "categories"} for name in entries]

    def controls():
        return {
            "name": {"value": draft.get("name", ""), "label": "Name", "disabled": False},
            "description": {
                "value": draft.get("description", ""),
                "label": "Description",
                "disabled": False,
            },
            "path": "/alice/demo/discussions/categories",
            "formats": [],
            "members": [],
            "section": None,
            "emoji": None,
            "submit": "Save changes",
        }

    async def form_for(page, user, repo, manager, kind, name):
        draft.clear()
        if name:
            draft.update(entries[name], original=name)
        return controls()

    async def editor(*args):
        return controls()

    async def fill(pattern, value):
        assert "textbox" in pattern
        key = "description" if "Description" in pattern else "name"
        draft[key] = value

    async def click(pattern):
        assert "Save" in pattern
        if old := draft.pop("original", None):
            entries.pop(old)
        entries[draft["name"]] = dict(draft)
        writes.append("save")

    async def submit(page, click):
        await click()

    async def delete(page, username, manager, kind, name, destination):
        assert destination in entries
        del entries[name]
        writes.append("delete")

    for key, method in {
        "_navigation": navigation,
        "_manager": manager,
        "_rows": rows,
        "_form_for": form_for,
        "_editor": editor,
        "submit_once": submit,
        "_delete": delete,
    }.items():
        monkeypatch.setattr(discussion, key, method)
    page = SimpleNamespace(fill=fill, click=click)

    async def command(action, name, **flags):
        return await discussion.discussion_categories(
            page, client, repository="alice/demo", action=action, name=name, **flags
        )

    assert (await command("create", "Triage", description="Issues")).changed
    assert not (await command("create", "Triage", description="Issues")).changed
    with pytest.raises(OperationError) as error:
        await command("create", "Triage", description="Different")
    assert error.value.code == "NAME_CONFLICT"
    assert (await command("update", "Triage", new_name="Support")).changed
    assert (await command("delete", "Support", move_to="General")).changed
    assert not (await command("delete", "Support", move_to="General")).changed
    assert writes == ["save", "save", "delete"] and list(entries) == ["General"]


def test_section_and_category_mapping_uses_numeric_identity():
    rows = [
        {"id": "10", "kind": "categories", "name": "Ideas"},
        {"id": "34", "kind": "sections", "name": "Community"},
    ]
    form = {
        "name": {"value": "Forum"},
        "description": None,
        "emoji": ":bulb:",
        "members": [{"value": "10", "label": "Ideas 💡", "checked": True}],
        "formats": [{"value": "mark_as_answer", "label": "Question / Answer", "checked": True}],
        "sectionRadios": [
            {"value": "0", "label": "No section", "checked": False},
            {"value": "34", "label": "Community 💬", "checked": True},
        ],
    }
    discussion._set_names(form, rows)
    assert discussion._editor_values(form) == {
        "name": "Forum",
        "description": None,
        "emoji": "bulb",
        "categories": ["ideas"],
        "format": "question",
        "section": "Community",
    }
    with pytest.raises(OperationError) as err:
        discussion._set_names(form, rows[:1])
    assert err.value.code == "UI_CHANGED"
