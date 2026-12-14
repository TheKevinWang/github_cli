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
from github_cli.project_settings import ChartInput, WorkflowInput, register_project_cli
from github_cli.workflows import project_settings as project


def test_named_project_commands_validate_inputs():
    commands = click.Group()
    calls = []
    register_project_cli(commands, common, lambda ctx, name, args, **kw: calls.append((name, args)))
    result = CliRunner().invoke(
        commands,
        [
            "project",
            "chart",
            "set-layout",
            "--project",
            "3",
            "--organization",
            "example",
            "--chart",
            "1",
            "--layout",
            "Bar",
        ],
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "project.chart",
            dict(project=3, organization="example", action="configure", chart="1", layout="Bar"),
        )
    ]
    for bad in (
        {"action": "delete", "chart": "default"},
        {"action": "rename", "chart": "1"},
        {"action": "configure", "chart": "1", "project": 0},
        {"action": "list", "layout": "Bar"},
    ):
        with pytest.raises(ValidationError):
            ChartInput.model_validate({"project": 1, **bad})
    with pytest.raises(ValidationError):
        WorkflowInput(project=1, action="disable", workflow="W", query="is:issue")


async def test_typed_client_uses_registered_codec(monkeypatch):
    client = GitHubClient.__new__(GitHubClient)
    calls = []

    async def run(binding, args):
        calls.append((binding.spec.name, binding.argument_codec.decode(args)))
        return project.ProjectSettingsResult(False, {})

    monkeypatch.setattr(client, "_execute", run)
    await client.project_chart(project=2, action="create", name="Backlog")
    await client.project_workflow(
        project=2, action="configure", organization="dev", workflow="Triage", status="Todo"
    )
    assert [x[0] for x in calls] == ["project.chart", "project.workflow"]
    assert calls[0][1]["name"] == "Backlog" and calls[1][1]["status"] == "Todo"


class ChartPage:
    timeout = 0.2

    def __init__(self):
        self.origin = "https://github.com"
        self.saved = "Column"
        self.account = "alice"
        self.writes = 0
        self.browser = SimpleNamespace(click=self.select)
        self.ref = SimpleNamespace(ref="e11")

    async def navigate(self, path):
        self.path = path
        self.staged = self.saved
        self.panel = False

    async def state(self):
        return {"url": self.origin + self.path, "login": self.account}

    async def click(self, p):
        if re.search(p, 'button "Configure"'):
            self.panel = True
        else:
            assert self.panel and re.search(p, 'button "Layout ' + self.staged + '"')

    async def select(self, ref):
        assert ref is self.ref
        self.staged = "Bar"

    async def evaluate(self, expression):
        if expression == project.LINKS:
            index = self.path.split("/insights")[0] + "/insights"
            return [{"path": index, "name": "Burn up"}, {"path": index + "/1", "name": "Counts"}]
        if expression == project.FILTER:
            return ""
        assert expression == project.BUTTONS and self.panel
        return [{"label": "Layout " + self.staged, "value": self.staged}]

    async def snapshot(self):
        return SimpleNamespace(text='- menuitemradio "Bar" [ref=e11]')

    def reference(self, snap, p):
        assert re.search(p, snap.text)
        return self.ref


async def test_chart_changes_only_requested_field_and_reads_persisted_state(monkeypatch):
    monkeypatch.setattr(project, "protected", AsyncMock())
    page = ChartPage()

    async def save(p, pattern):
        assert re.search(pattern, 'button "Save"')
        p.writes += 1
        p.saved = p.staged

    monkeypatch.setattr(project, "_send", save)
    client = SimpleNamespace(username="alice")
    args = dict(project=8, organization="group", action="configure", chart="1", layout="Bar")
    changed = await project.project_chart(page, client, **args)
    assert (
        changed.changed
        and changed.values["layout"] == "Bar"
        and page.path == "/orgs/group/projects/8/insights/1"
    )
    assert not (await project.project_chart(page, client, **args)).changed and page.writes == 1
    page.account = "wrong"
    with pytest.raises(OperationError) as error:
        await project.project_chart(page, client, **args)
    assert error.value.code == "ACCOUNT_MISMATCH" and page.writes == 1


async def test_chart_create_requires_new_landing_id_before_renaming(monkeypatch):
    page = ChartPage()
    monkeypatch.setattr(project, "protected", AsyncMock())
    sent = AsyncMock()
    monkeypatch.setattr(project, "_send", sent)
    renamed = AsyncMock()
    monkeypatch.setattr(project, "_rename_chart", renamed)
    monkeypatch.setattr(
        project,
        "_items",
        AsyncMock(side_effect=[{"1": "Counts"}, {"1": "Counts", "2": "Someone else's chart"}]),
    )
    with pytest.raises(OperationError) as error:
        await project.project_chart(
            page, SimpleNamespace(username="alice"), project=8, action="create", name="Mine"
        )
    assert error.value.code == "OUTCOME_UNKNOWN"
    sent.assert_awaited_once()
    renamed.assert_not_awaited()


@pytest.mark.parametrize(
    "duplicate,expected", [(True, "NAME_CONFLICT"), (False, "OUTCOME_UNKNOWN")]
)
async def test_workflow_rename_proves_original_target(monkeypatch, duplicate, expected):
    page = SimpleNamespace(timeout=0.01, click=AsyncMock(), fill=AsyncMock())
    before = {
        "id": "11",
        "repository_unavailable": False,
        "fields": {"Set value": "In Progress"},
        "filter": None,
        "repository": None,
        "enabled": True,
    }
    read = AsyncMock(return_value=("Original", before))
    monkeypatch.setattr(project, "_workflow", read)
    initial = {"11": "Original", "22": "Renamed" if duplicate else "Unrelated"}
    refreshed = {"11": "Original", "22": "Renamed"}
    rows = AsyncMock(side_effect=[initial, refreshed])
    monkeypatch.setattr(project, "_items", rows)
    for fn in ("_open", "_guard", "_send"):
        monkeypatch.setattr(project, fn, AsyncMock())
    with pytest.raises(OperationError) as error:
        await project.project_workflow(
            page,
            SimpleNamespace(username="alice"),
            project=1,
            action="rename",
            workflow="Original",
            name="Renamed",
        )
    assert error.value.code == expected
    assert page.fill.await_count == int(not duplicate)
    assert read.await_count == 1


async def test_workflow_repository_requires_exact_saved_trigger(monkeypatch):
    owner = "alice"
    requested = "alice/repo"
    fields = {project.REPOSITORY_TRIGGER: "repo-tools"}
    assert project._selected_repository(fields, owner) == "alice/repo-tools"
    assert (
        project._selected_repository({project.REPOSITORY_TRIGGER: "other/repo"}, owner)
        == "other/repo"
    )
    stale = {
        "id": "4",
        "fields": fields,
        "enabled": True,
        "repository": "alice/repo-tools",
        "filter": "",
        "repository_unavailable": False,
    }
    info = SimpleNamespace(text='button "Save workflow"\nlink "alice/repo"')
    page = SimpleNamespace(
        timeout=0.01,
        click=AsyncMock(),
        fill=AsyncMock(),
        snapshot=AsyncMock(return_value=info),
        reference=lambda snap, p: object(),
    )
    monkeypatch.setattr(project, "_workflow", AsyncMock(return_value=("Auto-add", stale)))
    monkeypatch.setattr(project, "_guard", AsyncMock())
    monkeypatch.setattr(project, "_send", AsyncMock())
    with pytest.raises(OperationError) as error:
        await project.project_workflow(
            page,
            SimpleNamespace(username=owner),
            project=1,
            action="configure",
            workflow="Auto-add",
            repository=requested,
        )
    assert error.value.code == "OUTCOME_UNKNOWN"
