from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.cli import common
from github_cli.org_settings import (
    DefaultLabelsInput,
    OrganizationAvatarInput,
    OrganizationRenameInput,
    OrgDiscussionsInput,
    register_org_commands,
)
from github_cli.workflows import org_discussions, org_labels, org_policies
from github_cli.workflows import org_settings as org


class OrganizationPage:
    timeout = 0.1
    origin = "https://github.com"

    def __init__(self):
        self.browser = self
        self.tab = self
        self.name = "original"
        self.image = self.baseline_image = "https://avatars.githubusercontent.com/u/12?v=4"
        self.gravatar = self.stored_email = ""
        self.id = "12"
        self.actor = "owner"
        self.writes = 0
        self.events = []
        self.simulate_lost = False
        self.swap_org = False
        self.visits = []
        self.rename_to = None
        self.receipt = False
        self.pending_file = False
        self.form_ok = True

    async def navigate(self, path):
        self.visits.append(path)
        self.target = path.split("/")[2]
        self.gravatar = self.stored_email

    async def state(self):
        return {"url": self.origin + self.visits[-1], "login": self.actor}

    async def evaluate(self, js):
        if js == org.SETTINGS:
            return {
                "id": self.id,
                "namespace": self.name,
                "image_url": self.image,
                "gravatar_email": self.gravatar,
            }
        if js == org.AVATAR_FEEDBACK:
            return {
                "error": None,
                "crop": self.pending_file,
                "saved": self.receipt,
                "rejected": False,
            }
        if "defaultValue" in js:
            return self.stored_email == self.gravatar
        assert "input[name=login]" in js
        return self.form_ok

    async def query_selector_all(self, selector):
        assert selector == (
            "file-attachment input#avatar-upload-input[type=file]:enabled"
            f':is(form#edit_organization_{self.id} input:not([form]), [form="edit_organization_{self.id}"])'
        )
        return [self]

    async def send_file(self, path):
        self.events.append("upload")
        assert path.is_file()
        self.pending_file = True

    async def fill(self, pattern, value):
        if "Gravatar" in pattern:
            self.gravatar = value
        else:
            assert "Enter a new name" in pattern
            self.rename_to = value

    async def press(self, key):
        self.events.append(key)
        if key == "Backspace":
            self.gravatar = ""

    async def snapshot(self):
        return object()

    def reference(self, snapshot, pattern):
        return pattern

    async def click(self, pattern, **kwargs):
        if pattern.startswith('button "Change') or pattern in (org.SAVE, 'button "Update profile"'):
            self.writes += 1
            self.receipt = True
            if self.rename_to:
                self.name = self.rename_to
            if self.pending_file:
                self.image = self.image + "&u=" + "b" * 40
            self.stored_email = self.gravatar
            if self.swap_org:
                self.id = "999"
            if self.simulate_lost:
                raise TimeoutError
        return True

    async def wait(self, predicate):
        return await self.state()


@pytest.fixture
def client(monkeypatch):
    async def protected(page, client):
        pass

    monkeypatch.setattr(org, "protected", protected)
    return SimpleNamespace(username="owner")


async def test_avatar_file_and_verified_gravatar_readback(tmp_path, client):
    page = OrganizationPage()
    p = tmp_path / "a.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n")
    pic = await org.org_avatar(page, client, org="original", image=p)
    assert pic.changed and pic.values["image_url"] != page.baseline_image
    assert page.writes == 1 and page.events == ["upload"]
    for address, changed in [("test@example.org", True), ("test@example.org", False), ("", True)]:
        result = await org.org_avatar(page, client, org="original", gravatar_email=address)
        assert result.changed == changed and result.values["gravatar_email"] == address
    assert page.writes == 3 and page.events[-2:] == ["Control+a", "Backspace"]


async def test_rename_verifies_organization_id_after_uncertain_submission(client):
    page = OrganizationPage()
    page.simulate_lost = True
    result = await org.org_rename(page, client, org="original", new_name="new")
    assert result.changed and result.values == {
        "namespace": "new",
        "old_namespace": "original",
        "id": "12",
    }
    assert page.writes == 1 and page.visits == [org._path("original"), org._path("new")]
    assert not (await org.org_rename(page, client, org="new", new_name="new")).changed
    assert page.writes == 1


async def test_rename_same_name_different_organization_is_uncertain(client):
    page = OrganizationPage()
    page.swap_org = True
    with pytest.raises(OperationError) as err:
        await org.org_rename(page, client, org="original", new_name="new")
    assert err.value.code == "OUTCOME_UNKNOWN" and page.writes == 1


@pytest.mark.parametrize("invalid", ["actor", "form", "org"])
async def test_rename_prevents_unverified_submission(client, invalid):
    page = OrganizationPage()
    if invalid == "actor":
        page.actor = "other"
    if invalid == "org":
        page.name = "other"
    if invalid == "form":
        page.form_ok = False
    with pytest.raises(OperationError):
        await org.org_rename(page, client, org="original", new_name="new")
    assert page.writes == 0


def test_org_settings_argument_encodings():
    assert OrganizationRenameInput(org="ABC", new_name="New-Abc").new_name == "new-abc"
    for invalid in ("../../bad", "a--b"):
        with pytest.raises(ValidationError):
            OrganizationRenameInput(org="abc", new_name=invalid)
    with pytest.raises(ValidationError):
        OrganizationAvatarInput(org="abc", gravatar_email="missing-at-sign")
    with pytest.raises(ValidationError):
        OrganizationAvatarInput(org="abc", image=Path("file"), gravatar_email="photo@example.org")


def test_org_default_label_action_arguments():
    assert (
        DefaultLabelsInput(org="abc", action="create", name="qa", color="Ab00ff").color == "#ab00ff"
    )
    for args in [
        dict(action="edit"),
        dict(action="create", name="x", color="ff"),
        dict(action="delete", name="qa", description="extra"),
        dict(action="list", name="qa"),
    ]:
        with pytest.raises(ValidationError):
            DefaultLabelsInput(org="abc", **args)


class LabelsPage(OrganizationPage):
    def __init__(self):
        super().__init__()
        self.labels = []
        self.editor = None
        self.label_writes = 0
        self.wrong_form = False

    async def evaluate(self, js):
        if js.startswith(org_labels.LABELS):
            return {"labels": self.labels, "editor": self.editor}
        return await super().evaluate(js)

    async def navigate(self, path):
        self.editor = None
        await super().navigate(path)

    async def snapshot(self):
        labels = (
            ["Save changes" if self.labels else "Create label"]
            if self.editor
            else ["Edit", "Delete"]
        )
        refs = tuple(
            SnapshotReference("test", "test", "main", f"e{i}") for i, _ in enumerate(labels)
        )
        return BrowserSnapshot(
            "\n".join(f'- button "{t}" [ref=e{i}]' for i, t in enumerate(labels)), "test", refs
        )

    async def click(self, action, **kwargs):
        path = "/organizations/original/settings/labels"
        if isinstance(action, str) and "New label" in action:
            self.editor = {
                "action": path if not self.wrong_form else "/other",
                "name": "",
                "description": "",
                "color": "#000000",
                "ready": True,
            }
        elif action in ('textbox "Color"', 'textbox "Label name"'):
            pass
        elif action.ref == "e0" and self.editor is None:
            self.editor = {**self.labels[0], "action": path + "/9", "ready": True}
        elif action.ref == "e1":
            self.labels.clear()
            self.label_writes += 1
        else:
            self.labels = [{k: self.editor[k] for k in ("name", "color", "description")}]
            self.labels[0].update(id="9", prompt=org_labels.DELETE_PROMPT)
            self.editor = None
            self.label_writes += 1
        return True

    async def fill(self, pattern, value):
        key = next(
            k
            for k, t in (("name", "Label name"), ("color", "Color"), ("description", "Description"))
            if t in pattern
        )
        self.editor[key] = value

    async def press(self, key):
        if key == "Enter":
            await self.click(SimpleNamespace(ref="submit"))
        elif key == "Control+a":
            self.editor["color"] = "#"
        else:
            self.editor["color"] += key


async def test_org_default_label_lifecycle(client, monkeypatch):
    page = LabelsPage()

    async def confirm(page, action, *, path, prompt):
        assert (
            path == "/organizations/original/settings/repository-defaults"
            and prompt == org_labels.DELETE_PROMPT
        )
        await page.browser.click(action)

    monkeypatch.setattr(org_labels, "confirm_click", confirm)

    async def run(action, **kwargs):
        return await org_labels.org_default_labels(
            page, client, org="original", action=action, **kwargs
        )

    assert (await run("list")).values["labels"] == []
    created = await run("create", name="Triaged", description="Ready for QA", color="#f0f0f0")
    assert created.changed and created.values["labels"][0]["description"] == "Ready for QA"
    assert not (await run("edit", name="triaged", description="Ready for QA")).changed
    with pytest.raises(OperationError) as error:
        await run("create", name="triaged")
    assert error.value.code == "NAME_CONFLICT"
    edited = await run("edit", name="Triaged", new_name="Verified", description="")
    assert edited.values["labels"] == [
        {"id": "9", "name": "Verified", "description": "", "color": "#f0f0f0"}
    ]
    assert (await run("delete", name="verified")).values["labels"] == []
    assert page.label_writes == 3


async def test_wrong_default_label_form_stops_before_writing(client):
    page = LabelsPage()
    page.wrong_form = True
    with pytest.raises(OperationError) as error:
        await org_labels.org_default_labels(
            page, client, org="original", action="create", name="test"
        )
    assert error.value.code == "UI_CHANGED" and page.label_writes == 0


class ArchivePage(OrganizationPage):
    def __init__(self):
        super().__init__()
        self.archived = False
        self.open_dialog = False
        self.confirmed_name = ""
        self.unrelated_prompt = False

    async def evaluate(self, expression):
        if expression.startswith(org_policies.ARCHIVE):
            verb = "unarchive" if self.archived else "archive"
            return {
                "id": self.id,
                "archived": self.archived,
                "open": self.open_dialog,
                "text": "Different action"
                if self.unrelated_prompt
                else f"Type in the name of the organization to confirm that you want to {verb} this organization.",
                "submit": f"I understand the consequences, {verb} this organization",
                "enabled": self.confirmed_name == "original",
                "value": self.confirmed_name,
            }
        return await super().evaluate(expression)

    async def click(self, pattern, **kwargs):
        if "I\\ understand" in pattern:
            assert self.confirmed_name == "original"
            self.archived = not self.archived
            self.writes += 1
            self.confirmed_name = ""
            self.open_dialog = False
        else:
            self.open_dialog = True
        return True

    async def fill(self, pattern, value):
        self.confirmed_name = value


async def test_org_archive_unarchive_confirmation_and_noop(client, monkeypatch):
    page = ArchivePage()
    monkeypatch.setattr(org_policies, "protected", org.protected)
    for name, expected in [("org_archive", True), ("org_archive", True), ("org_unarchive", False)]:
        prior = page.archived
        res = await getattr(org_policies, name)(page, client, org="original")
        assert res.values["archived"] == expected and res.changed == (prior != expected)
    assert page.writes == 2
    page.unrelated_prompt = True
    with pytest.raises(OperationError) as exc:
        await org_policies.org_archive(page, client, org="original")
    assert exc.value.code == "UI_CHANGED" and page.writes == 2


class SettingsControlPage(OrganizationPage):
    def __init__(self, spec, value):
        super().__init__()
        self.spec = spec
        self.value = self.persisted = value
        self.events = []
        self.disabled = False

    async def navigate(self, path):
        await super().navigate(path)
        self.value = self.persisted

    async def evaluate(self, expression):
        if expression == org.SETTINGS:
            return await super().evaluate(expression)
        if "form?.querySelector" in expression:
            return {
                "value": self.value,
                "disabled": self.disabled,
                "index": 0,
                "count": 1,
                "pending": False,
            }
        return {"document": self.writes}

    async def snapshot(self):
        ref = SnapshotReference("org", "org", "main", "e3")
        return BrowserSnapshot(
            f'- button "{self.spec.button}" [ref=e3]\nYour default branch name will be {self.value}',
            "org",
            (ref,),
        )

    async def click(self, pattern, **kwargs):
        if isinstance(pattern, str):
            if pattern.startswith("checkbox"):
                self.value = not self.value
        else:
            await self.commit()
        return True

    async def commit(self):
        self.persisted = self.value
        self.writes += 1

    async def press(self, key):
        self.events.append(key)
        if key == "Enter":
            await self.commit()

    async def fill(self, pattern, value):
        self.value = value


@pytest.mark.parametrize(
    "spec,initial,replacement",
    [
        (org.TEAM_CREATION, True, False),
        (org.DEFAULT_BRANCH, "main", "trunk"),
        *((policy, False, True) for policy in org.MEMBER_CONTROLS.values()),
    ],
)
async def test_org_control_change_is_reread_and_unchanged_state_skips_submission(
    client, spec, initial, replacement
):
    page = SettingsControlPage(spec, initial)
    assert not (await org._org_control(page, client, "original", spec, initial)).changed
    res = await org._org_control(page, client, "original", spec, replacement)
    assert res.changed and res.values[spec.key] == replacement and page.writes == 1
    if spec == org.DEFAULT_BRANCH:
        assert page.events == ["Enter"]


class CommentPage(OrganizationPage):
    current = True
    menu = False

    async def evaluate(self, expression):
        assert expression.startswith(org_policies.COMMENTS)
        options = [
            {
                "text": name + " by default",
                "policy": name.lower() + "_by_default",
                "disabled": False,
                "visible": self.menu,
            }
            for name in ("Enabled", "Disabled")
        ]
        return {"id": self.id, "enabled": self.current, "options": options}

    async def click(self, pattern, **kwargs):
        if pattern.startswith("menuitemradio"):
            self.current = "Enabled" in pattern
            self.writes += 1
        else:
            self.menu = True
        return True


async def test_commit_comment_policy_changes_selected_organization(client, monkeypatch):
    monkeypatch.setattr(org_policies, "protected", org.protected)
    page = CommentPage()
    assert not (
        await org_policies.org_commit_comments(page, client, org="original", enabled=True)
    ).changed
    result = await org_policies.org_commit_comments(page, client, org="original", enabled=False)
    assert result.changed and not result.values["enabled"] and page.writes == 1


class DiscussionPage(OrganizationPage):
    saved = False
    selected = "Choose a repository"
    staged = False
    lost = False
    source = "Choose a repository"

    async def navigate(self, path):
        await super().navigate(path)
        self.staged = self.saved
        self.source = self.selected

    async def evaluate(self, expr):
        if expr.startswith(org_discussions.FORM):
            return dict(
                enabled=self.staged,
                label=self.source,
                disabled=False,
                saveReady=True,
                pickerVisible=self.staged,
            )
        return await super().evaluate(expr)

    async def click(self, pattern):
        if "checkbox" in pattern:
            self.staged = not self.staged
        elif "menuitem" in pattern:
            self.source = "Example"
        elif '"Save"' in pattern:
            self.saved = self.staged
            if not self.lost:
                self.selected = self.source
            self.writes += 1
        return True

    async def fill(self, pattern, value):
        assert "Search for a repository" in pattern and value == "example"

    def reference(self, snapshot, pattern):
        return object()


def test_named_member_policies_and_discussions_source():
    group = click.Group()
    calls = []
    register_org_commands(group, common, lambda ctx, op, args, **options: calls.append((op, args)))
    for key in org.MEMBER_CONTROLS:
        result = CliRunner().invoke(group, [key, "--org", "example", "--owners-only"])
        assert result.exit_code == 0, result.output
        assert calls[-1] == (
            "org.member-permission",
            dict(org="example", policy=key, allow_members=False),
        )
    result = CliRunner().invoke(
        group, ["discussions-source", "--org", "example", "--repository", "example/news"]
    )
    assert result.exit_code == 0, result.output
    assert calls[-1] == ("org.discussions", dict(org="example", repository="example/news"))


async def test_org_discussions_enable_and_source_require_persisted_owner_and_exact_repository(
    client, monkeypatch
):
    from unittest.mock import AsyncMock

    async def submit(page, action):
        await action()

    monkeypatch.setattr(org_discussions, "submit_once", submit)
    page = DiscussionPage()
    page.snapshot = AsyncMock()
    with pytest.raises(ValidationError):
        OrgDiscussionsInput(org="original", repository="wrong/example")
    with pytest.raises(ValidationError):
        OrgDiscussionsInput(org="original", enabled=False, repository="original/example")
    with pytest.raises(OperationError) as error:
        await org_discussions.org_discussions(page, client, org="original", enabled=True)
    assert error.value.code == "INVALID_INPUT"
    res = await org_discussions.org_discussions(
        page, client, org="original", enabled=True, repository="original/Example"
    )
    assert res.changed and res.values["repository"] == "original/example"
    assert not (
        await org_discussions.org_discussions(
            page, client, org="original", repository="original/example"
        )
    ).changed
    assert (
        await org_discussions.org_discussions(page, client, org="original", enabled=False)
    ).changed
    page.selected = "example-tools"
    page.lost = True
    with pytest.raises(OperationError) as error:
        await org_discussions.org_discussions(
            page, client, org="original", enabled=True, repository="original/example"
        )
    assert error.value.code == "OUTCOME_UNKNOWN"
