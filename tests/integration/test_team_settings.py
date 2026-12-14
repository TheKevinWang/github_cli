import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.teams import TeamParentInput
from github_cli.workflows import team_settings as teams
from github_cli.workflows.profile_avatar import AVATAR_FEEDBACK
from github_cli.workflows.settings_save import SAVE_MARKER


class TeamPage:
    origin = "https://github.com"
    timeout = 0.035

    def __init__(self):
        self.browser = self
        self.tab = self
        self.actor = "owner"
        self.base = "/orgs/acme/teams/child"
        self.path = ""
        self.current = None
        self.pending = None
        self.staged = None
        self.menu = False
        self.dialog = False
        self.sent = False
        self.pending_only = False
        self.save_receipts = 0
        self.retains = True
        self.wrong_confirmation = False
        self.picture = "https://avatars.githubusercontent.com/u/1?v=4"
        self.team_id = "19"
        self.uploaded = False
        self.crop = False
        self.patterns = []

    async def state(self):
        return {"url": self.origin + self.path, "login": self.actor}

    async def navigate(self, path):
        assert path in [self.base, self.base + "/edit"]
        self.path = path
        self.menu = self.dialog = False
        self.staged = self.current

    async def evaluate(self, script):
        if script == SAVE_MARKER:
            return self.save_receipts
        if script.startswith(teams.SETTINGS_LINK):
            return self.base + "/edit"
        if script.startswith(teams.PARENT):
            return {
                "teamId": self.team_id,
                "current": self.staged,
                "pending": self.pending,
                "opener": "Select a parent team",
                "save": "Save changes",
                "options": [
                    {
                        "slug": "parent",
                        "visible": self.menu,
                        "role": "menuitemradio",
                        "label": "Parent team",
                    },
                    {
                        "slug": "parent-tools",
                        "visible": self.menu,
                        "role": "menuitemradio",
                        "label": "Parent tools",
                    },
                ],
            }
        if script.startswith(teams.CONFIRM_PARENT):
            return "Confirm changes" if self.dialog and not self.wrong_confirmation else None
        if script.startswith(teams.TEAM_AVATAR):
            return {"image": self.picture, "id": self.team_id, "custom": None}
        if script == AVATAR_FEEDBACK:
            return {"error": None, "crop": self.crop}
        raise AssertionError(script)

    async def snapshot(self):
        ref = SnapshotReference("x", "x", "main", "e1")
        return BrowserSnapshot('- button "Upload new picture" [ref=e1]', "x", (ref,))

    def reference(self, snap, pattern):
        return snap.references[0] if re.search(pattern, snap.text) else None

    async def query_selector_all(self, selector):
        assert selector == (
            f'file-attachment[data-alambic-owner-type=Team][data-alambic-owner-id="{self.team_id}"] '
            "input#team-avatar-input[type=file]:enabled"
        )
        return [self]

    async def send_file(self, path):
        assert path.is_file()
        self.uploaded = True
        self.crop = True

    async def click(self, pattern):
        for label in [
            'button "Select a parent team"',
            'menuitemradio "Parent team"',
            'button "Save changes"',
            'button "Confirm changes"',
            'button "Set new team avatar"',
        ]:
            if re.search(pattern, label):
                break
        else:
            raise AssertionError(pattern)
        self.patterns.append(label)
        if "Select a parent team" in label:
            self.menu = True
        elif label.startswith("menuitemradio"):
            assert self.menu
            self.staged = "parent"
        elif "Save changes" in label:
            self.dialog = True
            self.save_receipts += 1
        elif "Confirm changes" in label:
            assert self.dialog and self.staged == "parent"
            self.sent = True
            self.save_receipts += 1
            if self.retains:
                if self.pending_only:
                    self.pending = self.staged
                else:
                    self.current = self.staged
        elif "Set new team avatar" in label:
            assert self.uploaded and self.crop
            self.crop = False
            self.save_receipts += 1
            if self.retains:
                self.picture = "https://avatars.githubusercontent.com/t/19?v=4"
        return True


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(teams, "protected", protected)
    return SimpleNamespace(username="owner")


@pytest.mark.parametrize("pending", [True, False])
async def test_confirmed_parent_distinguishes_request_from_applied_relation(client, pending):
    p = TeamPage()
    p.pending_only = pending
    before = await teams.team_parent_request(p, client, org="acme", team="child")
    assert not before.changed and before.values["parent"] is None
    saved = await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    assert saved.changed and p.sent
    assert saved.values["pending_parent" if pending else "parent"] == "parent"
    assert not (
        await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    ).changed
    assert p.save_receipts == 2


async def test_parent_verifies_unchanged_target_and_does_not_replay(client):
    p = TeamPage()
    p.retains = False
    with pytest.raises(OperationError) as exc:
        await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    assert exc.value.code == "OUTCOME_UNKNOWN" and p.sent and p.save_receipts == 2
    p = TeamPage()
    p.wrong_confirmation = True
    with pytest.raises(OperationError):
        await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    assert not p.sent


async def test_waits_for_the_selected_option_to_reach_the_parent_field(client):
    class DelayedSelection(TeamPage):
        timeout = 0.5

        async def evaluate(self, script):
            data = await super().evaluate(script)
            if script.startswith(teams.PARENT) and self.staged and not self.sent:
                if not getattr(self, "selection_seen", False):
                    self.selection_seen = True
                    data["current"] = None
            return data

    p = DelayedSelection()
    saved = await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    assert saved.changed and p.selection_seen and p.save_receipts == 2


@pytest.mark.parametrize(
    ("option", "code"),
    [
        ("unknown", "TEAM_UNAVAILABLE"),
        ("conflict", "REQUEST_EXISTS"),
        ("actor", "ACCOUNT_MISMATCH"),
    ],
)
async def test_unavailable_target_pending_conflict_or_wrong_actor_stops_before_mutation(
    client, option, code
):
    p = TeamPage()
    if option == "conflict":
        p.pending = "another"
    if option == "actor":
        p.actor = "someone-else"
    with pytest.raises(OperationError) as exc:
        await teams.team_parent_request(
            p,
            client,
            org="acme",
            team="child",
            parent="different" if option == "unknown" else "parent",
        )
    assert exc.value.code == code and not p.save_receipts


async def test_upload_validates_scoped_team_and_persisted_image(client, tmp_path: Path):
    p = TeamPage()
    image = tmp_path / "avatar.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
    assert not (await teams.team_avatar(p, client, org="acme", team="child")).changed
    saved = await teams.team_avatar(p, client, org="acme", team="child", image=image)
    assert (
        p.uploaded
        and saved.changed
        and saved.values["image_url"] == p.picture
        and p.save_receipts == 1
    )


async def test_missing_team_identity_refuses_avatar_and_parent_edit(client):
    p = TeamPage()
    p.team_id = None
    with pytest.raises(OperationError) as error:
        await teams.team_avatar(p, client, org="acme", team="child")
    assert error.value.code == "UI_CHANGED"
    with pytest.raises(OperationError) as error:
        await teams.team_parent_request(p, client, org="acme", team="child", parent="parent")
    assert error.value.code == "UI_CHANGED" and not p.save_receipts


@pytest.mark.parametrize(
    ("org", "child", "parent"),
    [
        ("acme/other", "child", "parent"),
        ("acme", "..", "parent"),
        ("acme", "child", "child"),
        ("acme", "child", "a/b"),
    ],
)
def test_team_identifiers_are_scoped(org, child, parent):
    with pytest.raises(ValidationError):
        TeamParentInput(org=org, team=child, parent=parent)
