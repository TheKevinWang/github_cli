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
from github_cli.repo_reports import ReportsInput, register_report_commands
from github_cli.workflows import repo_reports as reports

BASE = "/example/tools/settings/reported-content"
ITEM = "https://github.com/example/tools/issues/2#issuecomment-13"
OTHER = "https://github.com/example/tools/issues/2#issuecomment-130"


class Page:
    def __init__(self):
        self.actor = "alice"
        self.browser = SimpleNamespace(click=self.raw_click)
        self.saved = {"unresolved": [OTHER, ITEM], "resolved": []}
        self.permission = "Prior contributors and collaborators"
        self.lost = False
        self.writes = []

    async def navigate(self, path):
        self.path = path
        self.menu = None
        self.staged = self.permission

    async def state(self):
        return {"url": "https://github.com" + self.path, "login": self.actor}

    async def evaluate(self, expr):
        if expr == reports.NAV:
            return [BASE]
        assert expr == reports.MODULE
        state = "resolved" if self.path.endswith("?resolved") else "unresolved"
        items = self.saved[state]
        return {
            "tabs": {"resolved": BASE + "?resolved", "unresolved": BASE},
            "active": state,
            "empty": not items,
            "permission": {
                "kind": "radio",
                "current": self.staged,
                "choices": [
                    {"label": s, "disabled": False}
                    for s in ("Disabled", "Prior contributors and collaborators")
                ],
                "saveIndex": 0,
                "saveCount": 1,
                "disabled": False,
                "saveReady": self.staged != self.permission,
            },
            "rows": [
                {
                    "url": u,
                    "index": i,
                    "count": len(items),
                    "menu": "Show options",
                    "actions": (
                        ["Mark as resolved" if state == "unresolved" else "Mark as unresolved"]
                        if self.menu == u
                        else []
                    ),
                }
                for i, u in enumerate(items)
            ],
        }

    async def snapshot(self):
        rows = (await self.evaluate(reports.MODULE))["rows"]
        pairs = [('button "Show options"', "e" + str(30 + i)) for i in range(len(rows))] + [
            ('button "Save"', "e4")
        ]
        return SimpleNamespace(
            text="\n".join(f"- {label} [ref={ref}]" for label, ref in pairs),
            references=[SimpleNamespace(ref=r) for _, r in pairs],
        )

    async def raw_click(self, ref):
        if ref.ref == "e4":
            self.writes.append("permission")
            if not self.lost:
                self.permission = self.staged
        else:
            self.menu = (await self.evaluate(reports.MODULE))["rows"][int(ref.ref[1:]) - 30]["url"]

    async def click(self, pattern):
        if re.search(pattern, 'radio "Disabled"'):
            self.staged = "Disabled"
            return
        assert self.menu
        dst = "resolved" if "as resolved" in pattern else "unresolved"
        src = "unresolved" if dst == "resolved" else "resolved"
        self.writes.append(self.menu)
        if not self.lost:
            self.saved[src].remove(self.menu)
            self.saved[dst].append(self.menu)


@pytest.fixture
def scene(monkeypatch):
    async def opening(p, c, repository):
        assert repository == "example/tools"

    async def submit(p, fn):
        await fn()

    monkeypatch.setattr(reports, "open_repository", opening)
    monkeypatch.setattr(reports, "submit_once", submit)
    return Page(), SimpleNamespace(username="alice")


async def test_exact_report_resolution_and_unresolve(scene):
    page, client = scene

    async def act(action, **kw):
        return await reports.repo_reports(
            page, client, repository="example/tools", action=action, **kw
        )

    assert (await act("list")).values["content_urls"] == [OTHER, ITEM]
    assert (await act("resolve", content_url=ITEM)).changed
    assert not (await act("resolve", content_url=ITEM)).changed
    assert (await act("show", content_url=ITEM)).values["state"] == "resolved"
    assert (await act("unresolve", content_url=ITEM)).changed
    assert page.writes == [ITEM, ITEM]
    page.lost = True
    with pytest.raises(OperationError) as e:
        await act("resolve", content_url=ITEM)
    assert e.value.code == "OUTCOME_UNKNOWN"
    page.saved["resolved"] = [ITEM]
    with pytest.raises(OperationError) as e:
        await act("resolve", content_url=ITEM)
    assert e.value.code == "UI_CHANGED"


async def test_reporting_permission_requires_saved_readback_and_account(scene):
    page, client = scene
    args = dict(repository="example/tools", action="permissions", permission="Disabled")
    assert (await reports.repo_reports(page, client, **args)).changed
    assert not (await reports.repo_reports(page, client, **args)).changed
    page.actor = "bob"
    with pytest.raises(OperationError) as e:
        await reports.repo_reports(page, client, **args)
    assert e.value.code == "ACCOUNT_MISMATCH" and page.writes == ["permission"]


async def test_report_list_walks_explicit_next_pages_and_rejects_a_loop(scene, monkeypatch):
    page, client = scene
    evaluate = page.evaluate
    loop = False

    async def paginated(expr):
        data = await evaluate(expr)
        if expr == reports.MODULE and page.path.startswith(BASE) and "?resolved" not in page.path:
            if "?page=2" in page.path:
                data["rows"] = data["rows"][1:]
                data["next"] = [BASE] if loop else []
            else:
                data["rows"] = data["rows"][:1]
                data["next"] = [BASE + "?page=2"]
        return data

    monkeypatch.setattr(page, "evaluate", paginated)
    assert (
        await reports.repo_reports(page, client, repository="example/tools", action="list")
    ).values["content_urls"] == [OTHER, ITEM]
    loop = True
    with pytest.raises(OperationError) as failure:
        await reports.repo_reports(page, client, repository="example/tools", action="list")
    assert failure.value.code == "UI_CHANGED"


async def test_typed_client_registration_and_cli(monkeypatch):
    client = GitHubClient.__new__(GitHubClient)
    run = AsyncMock()
    monkeypatch.setattr(client, "_execute", run)
    await client.repo_reports("example/tools", action="show", content_url=ITEM)
    binding, kwargs = run.await_args.args
    assert (
        binding.spec.name == "repo.reports"
        and binding.argument_codec.decode(kwargs)["content_url"] == ITEM
    )
    with pytest.raises(ValidationError):
        ReportsInput(
            repository="example/tools",
            action="show",
            content_url=ITEM.replace("tools", "elsewhere"),
        )
    group = click.Group()
    results = []
    register_report_commands(
        group, common, lambda ctx, name, args, **opts: results.append((name, args))
    )
    result = CliRunner().invoke(
        group, ["reports", "resolve", "example/tools", "--content-url", ITEM]
    )
    assert result.exit_code == 0, result.output
    assert results == [
        ("repo.reports", dict(repository="example/tools", action="resolve", content_url=ITEM))
    ]
