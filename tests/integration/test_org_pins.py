import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from website_cli.errors import OperationError

from github_cli.api import GitHubClient
from github_cli.cli import common
from github_cli.org_settings import OrganizationPinsInput, register_org_commands
from github_cli.workflows import org_pins as org


class OrgPinsPage:
    timeout = 0.25
    origin = "https://github.com"

    def __init__(self):
        self.browser = SimpleNamespace(click=self.check)
        self.saved = {"member": ["group/a", "group/private"], "public": ["group/a"]}
        self.choices = {
            "public": ["group/a", "group/b"],
            "member": ["group/a", "group/b", "group/private"],
        }
        self.actor = "owner"
        self.dialog = False
        self.editor = True
        self.focus = 0
        self.lost = False
        self.invalid_form = False
        self.form_audience = None
        self.onboarding = False
        self.redirect = False
        self.no_section = False
        self.writes = []

    async def navigate(self, path):
        self.path = path
        self.audience = parse_qs(urlsplit(path).query)["view_as"][0]
        self.dialog = False
        self.focus = 0
        self.sort_saved = False

    async def state(self):
        return dict(login=self.actor, url=self.origin + self.path)

    async def evaluate(self, expr):
        if expr == org.AUDIENCE:
            return ["View as: " + ("Member" if self.redirect else self.audience.title())]
        if expr == org.OVERVIEW:
            names = self.saved[self.audience]
            cards = [
                {
                    "links": [self.origin + "/" + n],
                    "identifiers": [],
                    "moves": [
                        dict(
                            direction="up",
                            enabled=i > 0,
                            focused=i == self.focus,
                            beforeFocus=i < self.focus,
                        )
                    ],
                }
                for i, n in enumerate(names)
            ]
            return dict(
                title="Pinned" if names and not self.no_section else None,
                cards=cards,
                saved=self.sort_saved,
                onboarding=self.onboarding,
                editor=("Customize pins" if names else "pin repositories") if self.editor else None,
            )
        assert expr == org.PICKER and self.dialog
        names = self.choices[self.audience]
        return dict(
            path="/orgs/other/set_pinned_items"
            if self.invalid_form
            else "/users/group/set_pinned_items",
            audience=self.form_audience if self.form_audience is not None else self.audience,
            rows=[
                dict(name=n, checked=n in self.staged, visible=True, disabled=False, index=i)
                for i, n in enumerate(names)
            ],
            count=len(names),
            remaining=6 - len(self.staged),
            more=False,
            load=None,
            loadOnFocus=None,
            canSave=True,
        )

    async def snapshot(self):
        names = self.choices[self.audience]
        refs = [SimpleNamespace(ref="e" + str(i + 1)) for i, n in enumerate(names)]
        return SimpleNamespace(
            text="\n".join(
                f'checkbox "{"private" if name.endswith("/private") else "public"} repo '
                f'{name.partition("/")[2]} 0 stars" [ref={r.ref}]'
                for name, r in zip(names, refs, strict=True)
            ),
            references=refs,
        )

    async def click(self, pattern):
        if re.search(pattern, 'button "Save pins"'):
            assert self.dialog
            self.writes.append((self.audience, "save"))
            if not self.lost:
                self.saved[self.audience] = list(self.staged)
            self.dialog = False
        else:
            assert re.search(pattern, 'button "Customize pins"') or re.search(
                pattern, 'link "pin repositories"'
            )
            self.dialog = True
            self.staged = self.saved[self.audience].copy()

    async def check(self, ref):
        assert self.dialog
        item = self.choices[self.audience][int(ref.ref[1:]) - 1]
        if item in self.staged:
            self.staged.remove(item)
        else:
            self.staged.append(item)

    async def press(self, key):
        if key == "Tab":
            self.focus += 1
        elif key == "Shift+Tab":
            self.focus -= 1
        else:
            assert key == "Enter"
            self.writes.append((self.audience, "up"))
            values = self.saved[self.audience]
            i = self.focus
            values[i], values[i - 1] = values[i - 1], values[i]
            self.sort_saved = True


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.setattr(org, "open_organization", AsyncMock(return_value=SimpleNamespace(id="42")))

    async def save(p, fn):
        await fn()

    monkeypatch.setattr(org, "submit_once", save)
    return OrgPinsPage(), SimpleNamespace(username="owner")


async def test_org_pin_selection_order_and_clear_preserve_other_audience(scene):
    page, client = scene

    async def pins(**args):
        return await org.org_pins(page, client, org="group", audience="member", **args)

    assert (await pins()).values["items"] == ["group/a", "group/private"]
    assert (await pins(items=["group/private", "group/b"])).values["items"] == [
        "group/private",
        "group/b",
    ]
    assert (await pins(items=["group/b", "group/private"])).changed
    assert not (await pins(items=["group/b", "group/private"])).changed
    assert (await pins(items=[])).values["items"] == []
    assert page.writes == [("member", "save"), ("member", "up"), ("member", "save")] and page.saved[
        "public"
    ] == ["group/a"]


async def test_org_pins_refuse_unavailable_ambiguous_or_wrong_audience(scene):
    page, client = scene

    async def pins(**args):
        return await org.org_pins(page, client, org="group", audience="public", **args)

    page.editor = False
    page.no_section = True
    assert (await pins()).values["items"] is None
    with pytest.raises(OperationError) as e:
        await pins(items=[])
    assert e.value.code == "SETTING_UNAVAILABLE"
    page.editor = True
    page.no_section = False
    page.redirect = True
    with pytest.raises(OperationError) as e:
        await pins(items=["group/b"])
    assert e.value.code == "UI_CHANGED"
    page.redirect = False
    page.invalid_form = True
    with pytest.raises(OperationError) as e:
        await pins(items=["group/b"])
    assert e.value.code == "UI_CHANGED" and not page.writes
    page.invalid_form = False
    with pytest.raises(OperationError) as e:
        await pins(items=["group/private"])
    assert e.value.code == "INVALID_INPUT"
    page.lost = True
    with pytest.raises(OperationError) as e:
        await pins(items=["group/b"])
    assert e.value.code == "OUTCOME_UNKNOWN"
    page.actor = "other"
    with pytest.raises(OperationError) as e:
        await pins()
    assert e.value.code == "ACCOUNT_MISMATCH"


async def test_wrong_form_audience_and_obscured_onboarding_block_writes(scene):
    page, client = scene
    page.form_audience = "member"
    with pytest.raises(OperationError) as error:
        await org.org_pins(page, client, org="group", audience="public", items=["group/b"])
    assert error.value.code == "UI_CHANGED" and not page.writes
    page.form_audience = None
    page.saved["public"] = []
    page.onboarding = True
    with pytest.raises(OperationError) as blocked:
        await org.org_pins(page, client, org="group", audience="public", items=["group/b"])
    assert blocked.value.code == "INTERACTION_REQUIRED" and not page.writes


async def test_named_org_pins_and_typed_registration(monkeypatch):
    group = click.Group()
    calls = []
    register_org_commands(group, common, lambda ctx, name, args, **op: calls.append((name, args)))
    cli = CliRunner()
    base = ["pins", "--org", "Group", "--audience", "public"]
    assert cli.invoke(group, base + ["--repo", "group/B", "--repo", "group/A"]).exit_code == 0
    assert cli.invoke(group, base + ["--clear"]).exit_code == 0
    assert cli.invoke(group, base + ["--clear", "--repo", "group/a"]).exit_code != 0
    assert calls[0][1]["items"] == ["group/B", "group/A"] and calls[1][1]["items"] == []
    client = GitHubClient.__new__(GitHubClient)
    execute = AsyncMock()
    monkeypatch.setattr(client, "_execute", execute)
    await client.org_pins("Group", audience="member", items=["GROUP/a"])
    op, args = execute.await_args.args
    assert op.spec.name == "org.pins" and op.argument_codec.decode(args)["items"] == ["group/a"]
    for value in (["other/repo"], ["gist:12"], ["group/a", "GROUP/A"]):
        with pytest.raises((ValidationError, OperationError)):
            OrganizationPinsInput(org="group", audience="public", items=value)
