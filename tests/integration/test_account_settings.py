import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.account_settings import AppearanceInput, RoutingInput, register_account_cli
from github_cli.cli import common
from github_cli.workflows import account_settings as settings


def test_named_settings_route_to_typed_actions_with_common_options():
    group = click.Group()
    calls = []
    account = register_account_cli(
        group, common, lambda ctx, op, arguments, **opts: calls.append((op, arguments, opts))
    )
    runner = CliRunner()
    for section, fields in (
        ("appearance", settings.APPEARANCE),
        ("accessibility", settings.ACCESSIBILITY),
        ("notifications", settings.NOTIFICATIONS),
    ):
        assert set(account.commands[section].commands) == set(fields) | (
            {"filters"} if section == "notifications" else set()
        )
        for field in fields:
            result = runner.invoke(
                group, ["account", section, "--account", "alice", field, "--value", "test"]
            )
            assert result.exit_code == 0, result.output
            assert calls[-1][0:2] == ("account." + section, {"setting": field, "value": "test"})
            assert calls[-1][2]["account"] == ("alice",)
    result = runner.invoke(
        group, ["account", "routing", "set", "--organization", "org", "--email", "a@example.test"]
    )
    assert result.exit_code == 0 and calls[-1][1] == dict(
        organization="org", email="a@example.test", remove=False
    )
    for data in (
        {"value": "bad"},
        {"setting": "unlisted"},
        {"setting": "tab-size", "value": "4\n"},
    ):
        with pytest.raises(ValidationError):
            AppearanceInput(**data)
    with pytest.raises(ValidationError):
        RoutingInput(organization="org", email="a@example.test", remove=True)


class Browser:
    def __init__(self):
        self.saved = {"hovercards": True, "watching": ["On GitHub", "Email"], "route": None}
        self.actions = []
        self.login = "alice"
        self.lose_save = False

    @asynccontextmanager
    async def work_tab(self):
        yield self


class Page:
    origin = "https://github.com"

    def __init__(self, browser, timeout=0.05, *, origin=origin):
        self.browser = browser
        self.timeout = timeout
        self.menu = None
        self.path = ""

    async def navigate(self, path):
        self.path = path
        self.menu = None
        self.edited = dict(self.browser.saved)
        self.edited["watching"] = list(self.edited["watching"])

    async def state(self):
        return {"url": self.origin + self.path, "login": self.browser.login}

    async def evaluate(self, expr):
        if expr == settings.SAVE_MARKER:
            return [0, len(self.browser.actions)]
        if expr.startswith("(" + settings.NATIVE):
            return {
                "hovercards": [
                    dict(
                        type="checkbox",
                        checked=self.edited["hovercards"],
                        value="all",
                        visible=True,
                        disabled=False,
                    )
                ]
            }
        if expr == settings.MENU_CHOICES:
            assert self.menu == "watching"
            return [
                dict(label=v, role="option", selected=v in self.edited["watching"], disabled=False)
                for v in ("On GitHub", "Email")
            ]
        if expr == settings.ROUTES:
            value = self.edited["route"]
            return {"rows": {"example": {"email": value}} if value else {}, "empty": not value}
        raise AssertionError(expr)

    async def click(self, pattern):
        if re.search(pattern, 'checkbox "Show hovercards"'):
            self.edited["hovercards"] = not self.edited["hovercards"]
            return
        if re.search(pattern, 'button "Watching Notify me: on GitHub, Email"'):
            self.menu = "watching"
            return
        if re.search(pattern, 'option "Email"'):
            assert self.menu == "watching"
            self.edited["watching"].remove("Email")
            return
        if re.search(pattern, 'button "Save hovercard preferences"') or re.search(
            pattern, 'button "Save"'
        ):
            self.browser.actions.append("save")
            if not self.browser.lose_save:
                self.browser.saved = dict(self.edited)
            self.menu = None
            return
        raise AssertionError(pattern)

    async def press(self, key):
        assert key == "Escape"
        self.menu = None


@pytest.fixture
def scene(monkeypatch):
    async def protected(page, client):
        pass

    monkeypatch.setattr(settings, "protected", protected)
    monkeypatch.setattr(settings, "Page", Page)
    return Page(Browser()), SimpleNamespace(username="alice")


async def test_accessibility_save_is_verified_and_noop_skips_write(scene):
    page, client = scene
    result = await settings.account_accessibility(page, client, setting="hovercards", value="false")
    assert (
        result.changed
        and result.values == {"hovercards": False}
        and page.browser.actions == ["save"]
    )
    noop = await settings.account_accessibility(page, client, setting="hovercards", value="false")
    assert not noop.changed and page.browser.actions == ["save"]
    page.browser.lose_save = True
    with pytest.raises(OperationError) as error:
        await settings.account_accessibility(page, client, setting="hovercards", value="true")
    assert error.value.code == "OUTCOME_UNKNOWN" and page.browser.actions == ["save", "save"]


async def test_notification_read_write_exact_set_and_account_guard(scene):
    page, client = scene
    read = await settings.account_notifications(page, client, setting="watching")
    assert read.choices["watching"] == ["On GitHub", "Email"] and not read.changed
    with pytest.raises(OperationError) as error:
        await settings.account_notifications(page, client, setting="watching", value="bogus")
    assert error.value.code == "INVALID_INPUT" and not page.browser.actions
    result = await settings.account_notifications(
        page, client, setting="watching", value="On GitHub"
    )
    assert result.values["watching"] == ["On GitHub"] and result.changed
    page.browser.login = "another-account"
    with pytest.raises(OperationError) as error:
        await settings.account_notifications(page, client, setting="watching", value="")
    assert error.value.code == "ACCOUNT_MISMATCH" and page.browser.actions == ["save"]


async def test_notification_email_uses_opaque_reference(scene, monkeypatch):
    page, client = scene
    original, desired = "source@example.test", "destination@example.test"
    values = [original, desired]
    monkeypatch.setattr(
        settings,
        "_notification_state",
        AsyncMock(side_effect=[(original, values), (desired, values)]),
    )
    target = SimpleNamespace(ref="e17")
    page.snapshot = AsyncMock(
        return_value=SimpleNamespace(
            text=f'- menuitemradio "{desired}" [ref=e17]', references=[target]
        )
    )
    page.click = AsyncMock(
        side_effect=AssertionError("Address was passed to a logged page action.")
    )

    async def select(ref):
        assert ref is target
        page.browser.actions.append("save")

    page.browser.click = select
    result = await settings.account_notifications(
        page, client, setting="default-email", value=desired
    )
    assert result.changed and result.values["default-email"] == desired
    page.click.assert_not_called()


async def test_absent_and_existing_route_noops(scene):
    page, client = scene
    absent = await settings.account_routing(page, client, organization="Example", remove=True)
    assert not absent.changed and absent.values == {"example": None}
    page.browser.saved["route"] = "me@example.test"
    existing = await settings.account_routing(
        page, client, organization="ExAmple", email="me@example.test"
    )
    assert not existing.changed and existing.values == {"example": "me@example.test"}


async def test_routing_create_edit_and_delete_only_the_selected_organization(scene):
    base, client = scene
    routes = {"other": "other@example.test"}
    verified = ["one@example.test", "two@example.test"]

    class RoutesPage(Page):
        async def evaluate(self, expr):
            if expr == settings.ROUTES:
                return {
                    "empty": not routes,
                    "rows": {
                        name: {
                            "email": email,
                            "menu": {
                                "label": "Open column options",
                                "index": i,
                                "count": len(routes),
                            },
                        }
                        for i, (name, email) in enumerate(routes.items())
                    },
                }
            if expr == settings.ROUTE_EMAIL:
                return {
                    "value": self.selected,
                    "visible": True,
                    "disabled": False,
                    "label": "Email",
                    "choices": [{"label": a, "value": a} for a in verified],
                }
            return await super().evaluate(expr)

        async def snapshot(self):
            refs = tuple(
                SnapshotReference("browser", "snapshot", "main", "e" + str(i))
                for i in range(len(routes))
            )
            return BrowserSnapshot(
                "\n".join('- button "Open column options" [ref=' + r.ref + "]" for r in refs),
                "snapshot",
                refs,
            )

        async def fill(self, pattern, value):
            assert value == "example" and "Search organizations" in pattern

        async def click(self, pattern):
            if re.search(pattern, 'option "example"'):
                self.target = "example"
                self.selected = ""
            elif re.search(pattern, 'menuitem "Delete"'):
                routes.pop(self.target)
                self.browser.actions.append("remove")
            elif re.search(pattern, 'menuitem "Edit"'):
                self.selected = routes[self.target]
            elif re.search(pattern, 'button "Save"'):
                routes[self.target] = self.selected
                self.browser.actions.append("save")
            else:
                assert re.search(pattern, 'button "Add new route"') or re.search(
                    pattern, 'combobox "Email"'
                )

        async def press(self, key):
            if key in ("Home", "End"):
                self.selected = verified[0 if key == "Home" else -1]
            else:
                assert key == "Escape"

    page = RoutesPage(base.browser)

    async def menu(ref):
        page.target = list(routes)[int(ref.ref[1:])]

    page.browser.click = menu
    with pytest.raises(OperationError) as caught:
        await settings.account_routing(
            page, client, organization="example", email="absent@example.test"
        )
    assert caught.value.code == "INVALID_INPUT" and not page.browser.actions
    for email in verified:
        changed = await settings.account_routing(page, client, organization="example", email=email)
        assert changed.changed and changed.values == {"example": email}
    removed = await settings.account_routing(page, client, organization="example", remove=True)
    assert removed.changed and removed.values == {"example": None}
    assert routes == {"other": "other@example.test"} and page.browser.actions == [
        "save",
        "save",
        "remove",
    ]
