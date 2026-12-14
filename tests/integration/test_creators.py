from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from website_cli import SecretValue
from website_cli.errors import OperationError

from github_cli.workflows import organization, pat


class PatPage:
    timeout = 0.001
    origin = "https://github.com"

    def __init__(self, *, missing=False, lost=False, change=False):
        self.missing, self.lost, self.change = missing, lost, change
        self.submissions = 0
        self.selected = False
        self.checked = False
        self.visits = []

    async def navigate(self, path):
        self.visits.append(path)

    async def fill(self, pattern, value):
        pass

    async def state(self):
        return {"login": "alice", "url": "https://github.com/settings/tokens"}

    async def click(self, pattern, **kwargs):
        if "checkbox" in pattern:
            self.checked = True
        if 'button "Generate token"' == pattern:
            self.submissions += 1
            if self.lost:
                raise TimeoutError
        return True

    async def press(self, key):
        if key == "Enter":
            self.selected = True

    async def evaluate(self, expression):
        if expression == pat.EXPIRATION:
            return (
                []
                if self.missing
                else [
                    {
                        "selected": int(self.selected),
                        "options": [
                            {"text": "30 days", "disabled": False},
                            {"text": "No expiration", "disabled": False},
                        ],
                    }
                ]
            )
        if expression == pat.CUSTOM_EXPIRATION:
            return {"selected": False, "fields": []}
        if expression == pat.SCOPES:
            return [{"name": "repo", "checked": self.checked, "disabled": False}]
        if expression == pat.TOKEN:
            return "ghp_SyntheticTokenValue12345678901234567890"
        raise AssertionError("Unknown read-only fixture expression")

    async def wait(self, predicate, **kwargs):
        return await self.state()


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        return None

    monkeypatch.setattr(pat, "protected", protected)
    monkeypatch.setattr(organization, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_pat_full_selection_and_result_only_secret(client):
    page = PatPage()
    result = await pat.create_pat(page, client, "fixture", None)
    assert result.token is not None and result.creation == "confirmed"
    assert page.submissions == 1 and page.checked and page.selected
    assert result.requested_scopes == result.observed_scopes == ("repo",)
    assert "SyntheticToken" not in repr(result)


async def test_pat_lost_reply_never_replays(client):
    page = PatPage(lost=True)
    with pytest.raises(OperationError) as caught:
        await pat.create_pat(page, client, "fixture", None)
    assert caught.value.code == "OUTCOME_UNKNOWN" and caught.value.outcome == "unknown"
    assert page.submissions == 1


async def test_pat_file_failure_separates_creation_and_delivery(
    client, tmp_path: Path, monkeypatch
):
    page = PatPage()
    path = tmp_path / "token"

    async def extract(page):
        path.write_text("concurrent writer", encoding="utf-8")
        return SecretValue("ghp_SyntheticTokenValue12345678901234567890")

    monkeypatch.setattr(pat, "extract_token", extract)
    with pytest.raises(OperationError) as caught:
        await pat.create_pat(page, client, "fixture", path)
    assert caught.value.code == "TOKEN_DELIVERY_FAILED"
    assert caught.value.result.creation == "confirmed"
    assert caught.value.result.delivery == "failed"
    assert caught.value.result.token is None
    assert page.submissions == 1
    assert path.read_text() == "concurrent writer"


async def test_pat_missing_expiry_no_submit(client):
    page = PatPage(missing=True)
    with pytest.raises(OperationError):
        await pat.create_pat(page, client, "fixture", None)
    assert page.submissions == 0


class OrgPage:
    origin = "https://github.com"

    def __init__(self, *, conflict=False, free=True, lost=False):
        self.conflict, self.free, self.lost = conflict, free, lost
        self.submissions = 0

    async def navigate(self, path):
        pass

    async def fill(self, pattern, value):
        pass

    async def state(self):
        return {"login": "alice", "conflict": self.conflict}

    async def snapshot(self):
        return SimpleNamespace(text="")

    async def evaluate(self, expression):
        return {"free": self.free, "name": "fixture-team", "email": "alice@example.test"}

    async def click(self, pattern, **kwargs):
        if "Next" in pattern:
            self.submissions += 1
            if self.lost:
                raise TimeoutError
        return False


@pytest.mark.parametrize("draft,expected", [("", "NAME_CONFLICT"), ("other-org", "INVALID_INPUT")])
async def test_resume_verified_free_form_preserves_page_and_draft(
    client, monkeypatch, draft, expected
):
    page = OrgPage()
    page.state = AsyncMock(
        return_value={
            "url": "https://github.com/account/organizations/new?plan=free",
            "login": "alice",
            "conflict": True,
        }
    )
    page.navigate = AsyncMock()
    page.fill = AsyncMock()
    page.evaluate = AsyncMock(return_value=draft)
    monkeypatch.setattr(organization, "protected", AsyncMock())
    with pytest.raises(OperationError) as error:
        await organization.create_organization(page, client, "fixture-team", "alice@example.test")
    assert error.value.code == expected
    page.navigate.assert_not_awaited()
    assert page.fill.await_count == (0 if draft else 2)
    assert page.submissions == 0


@pytest.mark.parametrize(
    "url,login,authenticate",
    [
        ("https://github.com/account/organizations/new?plan=free", "alice", False),
        ("https://github.com/account/organizations/new?plan=free", "", True),
        ("https://github.com/account/organizations/new?plan=team", "alice", True),
        ("https://example.test/account/organizations/new?plan=free", "alice", True),
    ],
)
async def test_org_dispatch_preserves_only_authenticated_free_signup(
    tmp_path, monkeypatch, url, login, authenticate
):
    from website_cli import ExecutionRuntime

    from github_cli import GitHubClient
    from github_cli.operations import handle

    client = GitHubClient(runtime=ExecutionRuntime(root=tmp_path), username="alice")
    context = SimpleNamespace(
        spec=SimpleNamespace(name="org.create"),
        services=client,
        browser=object(),
        settings=SimpleNamespace(step_timeout=1),
    )
    page = OrgPage()
    page.state = AsyncMock(return_value={"url": url, "login": login})
    page.evaluate = AsyncMock(return_value=url.partition("/account/")[0])
    login_flow = AsyncMock()
    form = AsyncMock()
    monkeypatch.setattr("github_cli.site.Page", lambda *args: page)
    monkeypatch.setattr("github_cli.browser_policy.verify_context_route", AsyncMock())
    monkeypatch.setattr("github_cli.workflows.login.authenticate", login_flow)
    monkeypatch.setattr(organization, "create_organization", form)
    await handle(context, {"namespace": "fixture-team", "email": "alice@example.test"})
    assert login_flow.await_count == int(authenticate)
    if not url.startswith(page.origin + "/"):
        page.state.assert_not_awaited()
    form.assert_awaited_once_with(page, client, "fixture-team", "alice@example.test")


@pytest.mark.parametrize(
    "kind,expected",
    [("conflict", "NAME_CONFLICT"), ("paid", "UI_CHANGED"), ("lost", "OUTCOME_UNKNOWN")],
)
async def test_org_conflict_paid_and_uncertain_no_replay(client, monkeypatch, kind, expected):
    async def free(page):
        return None

    monkeypatch.setattr(organization, "choose_free", free)
    page = OrgPage(conflict=kind == "conflict", free=kind != "paid", lost=kind == "lost")
    with pytest.raises(OperationError) as caught:
        await organization.create_organization(page, client, "fixture-team", "alice@example.test")
    assert caught.value.code == expected
    assert page.submissions == (1 if kind == "lost" else 0)
