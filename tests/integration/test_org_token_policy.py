import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import click
import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from website_cli.errors import OperationError

from github_cli.api import GitHubClient
from github_cli.cli import common
from github_cli.org_settings import OrganizationTokenPolicyInput, register_org_commands
from github_cli.workflows import org_token_policy as policy


class TokenPage:
    timeout = 0.05

    def __init__(self):
        self.browser = SimpleNamespace(click=self.save)
        self.actor = "owner"
        self.writes = []
        self.saved = {
            kind: {"access": True, "approval": True, "lifetime": None}
            for kind in ("classic", "fine-grained")
        }
        self.lost = False
        self.prompt = policy.POLICY_CONFIRM

    async def navigate(self, path):
        self.path = path
        self.kind = "classic" if path.endswith("?tab=classic") else "fine-grained"
        self.staged = dict(self.saved[self.kind])
        limit = self.staged["lifetime"]
        self.enforced = bool(limit)
        self.options = ["7", "30", "60", "90", "366", "custom"]
        self.selected = str(limit or 7)
        self.custom = str(limit or "")
        if self.selected not in self.options:
            self.selected = "custom"

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def snapshot(self):
        refs = [SimpleNamespace(ref="e" + str(i)) for i in range(3)]
        return SimpleNamespace(
            text="\n".join(f'button "Save" [ref={r.ref}]' for r in refs), references=refs
        )

    async def evaluate(self, expr):
        assert expr.startswith(policy.FORM)
        scope = json.loads(expr[len(policy.FORM) + 1 : -1])
        key = scope["policy"]
        self.key = key
        assert (
            scope["tab"]
            == ("Tokens (classic)" if self.kind == "classic" else "Fine-grained tokens")
            and scope["id"] == "4"
        )
        meta = dict(
            index={"access": 0, "approval": 1, "lifetime": 2}[key],
            count=3,
            ready=True,
            prompt=self.prompt,
        )
        if key == "lifetime":
            assert scope["discriminator"] == (
                "classic" if self.kind == "classic" else "fine_grained"
            )
            return {
                **meta,
                "enforced": self.enforced,
                "checkLabel": "Must expire",
                "checkDisabled": False,
                "selectVisible": self.enforced,
                "selectDisabled": False,
                "selectLabel": "Maximum lifetime",
                "selected": self.selected,
                "options": self.options,
                "customVisible": self.selected == "custom" and self.enforced,
                "customLabel": "Custom limit",
                "custom": self.custom,
                "min": "1",
                "max": "366",
            }
        assert scope["action"].endswith(
            {
                "approval": "auto-approve",
                "access": "restrict-legacy-access" if self.kind == "classic" else "restrict-access",
            }[key]
        )
        labels = (
            ("Allow access via token", "Restrict access via token")
            if key == "access"
            else ("Require administrator approval", "Do not require administrator approval")
        )
        return {
            **meta,
            "active": "disable" if self.staged[key] else "enable",
            "options": [
                dict(value=value, label=label, disabled=False)
                for value, label in zip(("disable", "enable"), labels, strict=True)
            ],
        }

    async def click(self, pattern):
        if re.search(pattern, 'checkbox "Must expire"'):
            self.enforced = not self.enforced
        elif "combobox" in pattern:
            pass
        elif "radio" in pattern:
            self.staged[self.key] = bool(
                re.search(pattern, 'radio "Allow access via tokens"')
                or re.search(pattern, 'radio "Require administrator approval"')
            )
        else:
            raise AssertionError(pattern)

    async def fill(self, pattern, days):
        assert self.selected == "custom" and re.search(pattern, 'spinbutton "Custom limit"')
        self.custom = days

    async def press(self, key):
        if key == "Home":
            self.selected = self.options[0]
        if key == "ArrowDown":
            self.selected = self.options[self.options.index(self.selected) + 1]

    async def save(self, ref):
        assert ref.ref == {"access": "e0", "approval": "e1", "lifetime": "e2"}[self.key]
        self.writes.append((self.kind, self.key))
        if self.key == "lifetime":
            self.staged["lifetime"] = (
                int(self.custom if self.selected == "custom" else self.selected)
                if self.enforced
                else None
            )
        if not self.lost:
            self.saved[self.kind][self.key] = self.staged[self.key]


async def test_token_policies_are_scoped_to_kind_and_verified_after_submission(monkeypatch):
    page = TokenPage()
    client = SimpleNamespace(username="owner")
    monkeypatch.setattr(policy, "_open", AsyncMock(return_value=SimpleNamespace(id="4")))

    async def submit(p, fn):
        await fn()

    async def confirm(p, ref, *, path, prompt):
        assert p.path == path and prompt == policy.POLICY_CONFIRM
        await p.browser.click(ref)

    monkeypatch.setattr(policy, "submit_once", submit)
    monkeypatch.setattr(policy, "confirm_click", confirm)

    async def act(kind, selector, **kwargs):
        return await policy.org_token_policy(
            page, client, org="org", kind=kind, policy=selector, **kwargs
        )

    assert (await act("classic", "access", allowed=False)).values["allowed"] is False
    assert not (await act("classic", "access", allowed=False)).changed
    assert (await act("fine-grained", "access")).values["allowed"] is True
    assert (await act("fine-grained", "approval", required=False)).values["required"] is False
    assert (await act("fine-grained", "lifetime", maximum_days=30)).values["maximum_days"] == 30
    assert (await act("classic", "lifetime", maximum_days=21)).values["maximum_days"] == 21
    assert (await act("classic", "lifetime", unlimited=True)).values["maximum_days"] is None
    page.prompt = "Different confirmation"
    writes = list(page.writes)
    with pytest.raises(OperationError) as unexpected:
        await act("classic", "access", allowed=True)
    assert unexpected.value.code == "UI_CHANGED" and page.writes == writes
    page.prompt = policy.POLICY_CONFIRM
    page.lost = True
    with pytest.raises(OperationError) as err:
        await act("classic", "access", allowed=True)
    assert err.value.code == "OUTCOME_UNKNOWN"
    page.actor = "other"
    with pytest.raises(OperationError) as err:
        await act("classic", "access", allowed=True)
    assert err.value.code == "ACCOUNT_MISMATCH"


async def test_token_policy_commands_and_normal_client(monkeypatch):
    group = click.Group()
    calls = []
    register_org_commands(group, common, lambda ctx, name, args, **opts: calls.append((name, args)))
    assert set(group.commands["token-policy"].commands) == {
        "classic-access",
        "classic-lifetime",
        "fine-grained-access",
        "fine-grained-approval",
        "fine-grained-lifetime",
    }
    assert (
        CliRunner()
        .invoke(group, ["token-policy", "classic-lifetime", "--org", "org", "--days", "21"])
        .exit_code
        == 0
    )
    assert calls[-1] == (
        "org.token-policy",
        dict(org="org", kind="classic", policy="lifetime", maximum_days=21, unlimited=False),
    )
    client = GitHubClient.__new__(GitHubClient)
    run = AsyncMock()
    monkeypatch.setattr(client, "_execute", run)
    await client.org_token_policy("Example", kind="fine-grained", policy="approval", required=True)
    op, args = run.await_args.args
    assert op.spec.name == "org.token-policy" and op.argument_codec.decode(args)["org"] == "example"
    for rest in (
        dict(policy="approval"),
        dict(policy="access", maximum_days=3),
        dict(policy="lifetime", maximum_days=367),
        dict(policy="lifetime", maximum_days=21, unlimited=True),
    ):
        with pytest.raises(ValidationError):
            OrganizationTokenPolicyInput(org="example", kind="classic", **rest)


async def test_token_policy_requires_native_confirmation_support_before_saving(monkeypatch):
    page = TokenPage()
    monkeypatch.setattr(policy, "_open", AsyncMock(return_value=SimpleNamespace(id="4")))

    async def submit(p, click):
        await click()

    monkeypatch.setattr(policy, "submit_once", submit)
    with pytest.raises(OperationError) as err:
        await policy.org_token_policy(
            page,
            SimpleNamespace(username="owner"),
            org="org",
            kind="fine-grained",
            policy="access",
            allowed=False,
        )
    assert err.value.code == "CAPABILITY_UNSUPPORTED" and not page.writes
