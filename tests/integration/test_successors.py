from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.successors import SuccessorTargetInput
from github_cli.workflows import successors as s
from github_cli.workflows.settings_save import SAVE_MARKER


class SuccessionPage:
    origin = "https://github.com"
    timeout = 0.04

    def __init__(self):
        self.browser = self
        self.actor = "owner"
        self.status = "none"
        self.username = None
        self.entered = ""
        self.choices = []
        self.writes = 0
        self.visits = 0
        self.bad_selection = False
        self.lost = False
        self.persist = True

    async def navigate(self, path):
        assert path == s.PATH
        self.visits += 1
        self.choices = []
        self.entered = ""

    async def state(self):
        return {"url": self.origin + s.PATH, "login": self.actor}

    async def evaluate(self, expression):
        if expression == SAVE_MARKER:
            return self.writes
        assert expression == s.STATE
        return {
            "status": self.status,
            "username": self.username,
            "search": True,
            "ready": bool(self.entered),
            "entered": self.entered,
            "options": self.choices,
            "removal": {"label": "Remove successor", "prompt": None} if self.username else None,
        }

    async def fill(self, pattern, value):
        assert pattern == s.SEARCH
        self.choices = [value + "-other", value]

    async def snapshot(self):
        names = (
            [("option", "e1"), ("option", "e2")]
            if self.choices
            else [('button "Remove successor"', "e3")]
        )
        return BrowserSnapshot(
            "\n".join(f"- {name} [ref={ref}]" for name, ref in names),
            "test",
            tuple(SnapshotReference("test", "test", "main", ref) for _, ref in names),
        )

    def reference(self, snapshot, pattern):
        return snapshot.references[0]

    async def click(self, control):
        if not isinstance(control, str) and control.ref == "e2":
            self.entered = self.choices[int(not self.bad_selection)]
            self.choices = []
            return True
        self.writes += 1
        if self.persist:
            if isinstance(control, str):
                assert control == 'button "Add Successor"'
                self.username = self.entered
                self.status = "pending"
            else:
                assert control.ref == "e3"
                self.username = None
                self.status = "none"
        if self.lost:
            raise TimeoutError
        return True


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(s, "protected", protected)
    return SimpleNamespace(username="owner")


async def test_invite_selects_exact_search_result_and_reloads(client):
    page = SuccessionPage()
    assert not (await s.successor_show(page, client)).changed
    invited = await s.successor_invite(page, client, username="candidate")
    assert invited == s.SuccessorResult("pending", "candidate", True)
    assert page.visits == 3 and page.writes == 1
    assert not (await s.successor_invite(page, client, username="Candidate")).changed
    with pytest.raises(OperationError) as err:
        await s.successor_invite(page, client, username="other")
    assert err.value.code == "SUCCESSOR_EXISTS" and page.writes == 1


@pytest.mark.parametrize("status", ["pending", "designated"])
async def test_remove_requires_current_login_and_verifies_absence(client, status):
    page = SuccessionPage()
    page.username = "candidate"
    page.status = status
    with pytest.raises(OperationError) as err:
        await s.successor_remove(page, client, username="other")
    assert err.value.code == "SUCCESSOR_MISMATCH" and page.writes == 0
    removed = await s.successor_remove(page, client, username="candidate")
    assert removed == s.SuccessorResult("none", None, True) and page.writes == 1
    assert not (await s.successor_remove(page, client, username="candidate")).changed


async def test_mismatched_selection_stops_before_invitation(client):
    page = SuccessionPage()
    page.bad_selection = True
    with pytest.raises(OperationError) as err:
        await s.successor_invite(page, client, username="candidate")
    assert err.value.code == "UI_CHANGED" and page.writes == 0


@pytest.mark.parametrize("persisted", [True, False])
async def test_lost_reply_is_reconciled_without_second_invitation(client, persisted):
    page = SuccessionPage()
    page.lost = True
    page.persist = persisted
    if persisted:
        assert (await s.successor_invite(page, client, username="candidate")).changed
    else:
        with pytest.raises(OperationError) as err:
            await s.successor_invite(page, client, username="candidate")
        assert err.value.code == "OUTCOME_UNKNOWN"
    assert page.writes == 1 and page.visits == 2


async def test_rejects_self_and_actor_switch(client):
    page = SuccessionPage()
    with pytest.raises(OperationError) as err:
        await s.successor_invite(page, client, username="Owner")
    assert err.value.code == "INVALID_INPUT" and page.visits == 0
    page.actor = "different"
    with pytest.raises(OperationError) as err:
        await s.successor_invite(page, client, username="candidate")
    assert err.value.code == "ACCOUNT_MISMATCH" and page.writes == 0


@pytest.mark.parametrize(
    "invalid", ["", "@candidate", "candidate@example.test", "owner/repo", "two--hyphens"]
)
def test_user_argument_accepts_only_exact_logins(invalid):
    with pytest.raises(ValidationError):
        SuccessorTargetInput(username=invalid)
