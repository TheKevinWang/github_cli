"""GitHub Projects chart and built-in workflow commands."""

from collections.abc import Callable
from typing import Any, Literal, Self, cast

import click
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from website_cli.operations import OperationBinding

from .accounts import USERNAME
from .workflows.project_settings import ProjectSettingsResult, project_chart, project_workflow

ChartAction = Literal["list", "show", "create", "duplicate", "rename", "configure", "delete"]
WorkflowAction = Literal["list", "show", "enable", "disable", "rename", "configure"]


class ProjectInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    project: int = Field(gt=0)
    organization: str | None = None

    @field_validator("organization")
    @classmethod
    def valid_org(cls, v: str | None) -> str | None:
        if v is not None and not USERNAME.fullmatch(v):
            raise ValueError("Invalid organization.")
        return v

    @field_validator(
        "name",
        "workflow",
        "layout",
        "x_axis",
        "group_by",
        "y_axis",
        "number_field",
        "status",
        "trigger_status",
        "repository",
        check_fields=False,
    )
    @classmethod
    def single_line(cls, v: str | None) -> str | None:
        if v is not None and (not v.strip() or not v.isprintable()):
            raise ValueError("Expected a nonempty single line.")
        return v


class ChartInput(ProjectInput):
    action: ChartAction
    chart: str | None = Field(default=None, pattern=r"^(default|[1-9][0-9]*)$")
    name: str | None = None
    layout: str | None = None
    x_axis: str | None = None
    group_by: str | None = None
    y_axis: str | None = None
    number_field: str | None = None
    query: str | None = None

    @model_validator(mode="after")
    def requested(self) -> Self:
        if (self.action not in ("list", "create")) != (self.chart is not None):
            raise ValueError("Select a chart only for operations on an existing chart.")
        if self.action == "rename" and not self.name:
            raise ValueError("Supply a chart name.")
        if self.chart == "default" and self.action not in ("show", "duplicate"):
            raise ValueError("Duplicate a default chart before changing it.")
        if self.name is not None and self.action not in ("create", "duplicate", "rename"):
            raise ValueError("Unexpected name.")
        if (self.action == "configure") != any(
            v is not None
            for v in (
                self.layout,
                self.x_axis,
                self.group_by,
                self.y_axis,
                self.number_field,
                self.query,
            )
        ):
            raise ValueError("Supply chart fields for configure.")
        return self


class WorkflowInput(ProjectInput):
    action: WorkflowAction
    workflow: str | None = None
    name: str | None = None
    status: str | None = None
    trigger_status: str | None = None
    content_types: list[Literal["issue", "pull request"]] | None = None
    query: str | None = None
    repository: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
    enable: bool = False

    @model_validator(mode="after")
    def selected(self) -> Self:
        if (self.action != "list") != (self.workflow is not None):
            raise ValueError("Select a workflow.")
        if (self.action == "rename") != (self.name is not None):
            raise ValueError("Supply a new name when renaming.")
        if (self.action == "configure") != any(
            v is not None
            for v in (
                self.status,
                self.trigger_status,
                self.content_types,
                self.query,
                self.repository,
            )
        ):
            raise ValueError("Supply workflow fields for configure.")
        if self.enable and self.action != "configure":
            raise ValueError("Enable applies to configuration.")
        if self.content_types is not None and (
            not self.content_types or len(set(self.content_types)) != len(self.content_types)
        ):
            raise ValueError("Specify distinct content types.")
        return self


PROJECT_WORKFLOWS = {"project.chart": project_chart, "project.workflow": project_workflow}


def project_settings_bindings(
    factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> list[OperationBinding]:
    return [
        factory("project.chart", ChartInput, ProjectSettingsResult),
        factory("project.workflow", WorkflowInput, ProjectSettingsResult),
    ]


class ProjectSettingsClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def project_chart(
        self,
        *,
        project: int,
        action: ChartAction,
        organization: str | None = None,
        chart: str | None = None,
        name: str | None = None,
        layout: str | None = None,
        x_axis: str | None = None,
        group_by: str | None = None,
        y_axis: str | None = None,
        number_field: str | None = None,
        query: str | None = None,
    ) -> ProjectSettingsResult:
        from .operations import OPERATIONS

        return cast(
            ProjectSettingsResult,
            await self._execute(
                OPERATIONS["project.chart"],
                dict(
                    project=project,
                    organization=organization,
                    action=action,
                    chart=chart,
                    name=name,
                    layout=layout,
                    x_axis=x_axis,
                    group_by=group_by,
                    y_axis=y_axis,
                    number_field=number_field,
                    query=query,
                ),
            ),
        )

    async def project_workflow(
        self,
        *,
        project: int,
        action: WorkflowAction,
        organization: str | None = None,
        workflow: str | None = None,
        name: str | None = None,
        status: str | None = None,
        trigger_status: str | None = None,
        content_types: list[str] | None = None,
        query: str | None = None,
        repository: str | None = None,
        enable: bool = False,
    ) -> ProjectSettingsResult:
        from .operations import OPERATIONS

        return cast(
            ProjectSettingsResult,
            await self._execute(
                OPERATIONS["project.workflow"],
                dict(
                    project=project,
                    organization=organization,
                    action=action,
                    workflow=workflow,
                    name=name,
                    status=status,
                    trigger_status=trigger_status,
                    content_types=content_types,
                    query=query,
                    repository=repository,
                    enable=enable,
                ),
            ),
        )


def register_project_cli(
    command: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @command.group("project", help="Manage GitHub Projects charts and built-in workflows.")
    def project_group() -> None:
        pass

    @project_group.group("chart", help="Inspect or change project Insights charts.")
    def chart_group() -> None:
        pass

    @project_group.group("workflow", help="Inspect and configure built-in project workflows.")
    def workflow_group() -> None:
        pass

    def add(
        group: click.Group, command_name: str, action: str, help_text: str, fields: dict[str, bool]
    ) -> None:
        section = "chart" if group is chart_group else "workflow"

        def callback(
            ctx: click.Context, /, project: int, organization: str | None, **kwargs: Any
        ) -> None:
            args: dict[str, Any] = {
                "project": project,
                "organization": organization,
                "action": action,
            }
            for field in fields:
                arg = kwargs.pop(field)
                args[field] = list(arg) or None if field == "content_types" else arg
            run(ctx, "project." + section, args, **kwargs)

        fn = common(click.pass_context(callback))
        for field, required in reversed(fields.items()):
            if field == "content_types":
                fn = click.option(
                    "--content-type",
                    field,
                    multiple=True,
                    type=click.Choice(["issue", "pull request"]),
                )(fn)
            elif field == "enable":
                fn = click.option(
                    "--enable",
                    is_flag=True,
                    help="Allow GitHub to turn on a workflow when saving its configuration.",
                )(fn)
            else:
                fn = click.option("--" + field.replace("_", "-"), required=required)(fn)
        fn = click.option(
            "--organization", help="Organization owner. Defaults to your personal projects."
        )(fn)
        fn = click.option(
            "--project", type=click.IntRange(min=1), required=True, help="Project number."
        )(fn)
        group.add_command(click.command(command_name, help=help_text)(fn))

    for action in ("list", "show", "create", "duplicate", "rename", "delete"):
        fields = {}
        if action not in ("list", "create"):
            fields["chart"] = True
        if action in ("create", "duplicate", "rename"):
            fields["name"] = action == "rename"
        add(chart_group, action, action, action.capitalize() + " project Insights charts.", fields)
    chart_fields = ("layout", "x_axis", "group_by", "y_axis", "number_field", "query")
    add(
        chart_group,
        "configure",
        "configure",
        "Save chart layout, fields, grouping, and data filter.",
        {"chart": True, **dict.fromkeys(chart_fields, False)},
    )
    for field in chart_fields:
        add(
            chart_group,
            "set-" + field.replace("_", "-"),
            "configure",
            "Set the chart " + field.replace("_", " ") + ".",
            {"chart": True, field: True},
        )
    for action in ("list", "show", "enable", "disable", "rename"):
        fields = {} if action == "list" else {"workflow": True}
        if action == "rename":
            fields["name"] = True
        add(
            workflow_group,
            action,
            action,
            action.capitalize() + " built-in project workflows.",
            fields,
        )
    workflow_fields = ("status", "trigger_status", "content_types", "query", "repository")
    add(
        workflow_group,
        "configure",
        "configure",
        "Save workflow conditions and actions.",
        {"workflow": True, **dict.fromkeys(workflow_fields, False), "enable": False},
    )
    for field in workflow_fields:
        add(
            workflow_group,
            "set-" + field.replace("_", "-"),
            "configure",
            "Set the workflow " + field.replace("_", " ") + ".",
            {"workflow": True, field: True, "enable": False},
        )
