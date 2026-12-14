"""Repository maintainer controls for contributor reports."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, Self
from urllib.parse import urlsplit

import click
from pydantic import model_validator

from .repository import RepositoryInput, RepositorySettingsResult

ReportAction = Literal["permissions", "list", "show", "resolve", "unresolve"]
ReportState = Literal["unresolved", "resolved"]


class ReportsInput(RepositoryInput):
    action: ReportAction
    permission: str | None = None
    state: ReportState | None = None
    content_url: str | None = None

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if self.permission is not None and (
            self.action != "permissions" or not self.permission.strip()
        ):
            raise ValueError("Choose a reporting permission only for permissions.")
        if self.state is not None and self.action != "list":
            raise ValueError("Choose a state only when listing reports.")
        if (self.action in ("show", "resolve", "unresolve")) != (self.content_url is not None):
            raise ValueError("Select the exact reported content URL shown in reports list.")
        if self.content_url is not None:
            url = urlsplit(self.content_url)
            parts = url.path.strip("/").split("/")
            if (
                url.scheme != "https"
                or url.netloc != "github.com"
                or len(parts) < 4
                or "/".join(parts[:2]).casefold() != self.repository.casefold()
                or parts[2] not in ("issues", "pull", "discussions", "commit", "releases")
                or any(s in (".", "..") for s in parts)
                or not self.content_url.isprintable()
            ):
                raise ValueError("Use the exact GitHub URL for content in the selected repository.")
        return self


class ReportsClientMixin:
    if TYPE_CHECKING:

        async def _repo_setting(
            self, name: str, args: dict[str, Any]
        ) -> RepositorySettingsResult: ...

    async def repo_reports(
        self,
        repository: str,
        *,
        action: ReportAction = "list",
        state: ReportState | None = None,
        content_url: str | None = None,
        permission: str | None = None,
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.reports",
            dict(
                repository=repository,
                action=action,
                state=state,
                content_url=content_url,
                permission=permission,
            ),
        )


def register_report_commands(
    repo: click.Group, common: Callable[..., Any], run: Callable[..., Any]
) -> None:
    @repo.group("reports", help="Manage contributor reports in a public organization repository.")
    def group() -> None:
        pass

    def add(action: str, description: str) -> None:
        @common
        @click.pass_context
        def invoke(ctx: click.Context, /, repository: str, **opts: Any) -> None:
            args = {"repository": repository, "action": action}
            for key in ("permission", "state", "content_url"):
                if key in opts:
                    args[key] = opts.pop(key)
            run(ctx, "repo.reports", args, **opts)

        command = click.argument("repository", metavar="OWNER/REPOSITORY")(invoke)
        if action == "permissions":
            command = click.option(
                "--permission", help="Exact reporting permission shown by this repository."
            )(command)
        elif action == "list":
            command = click.option(
                "--state", type=click.Choice(["unresolved", "resolved"]), default="unresolved"
            )(command)
        else:
            command = click.option(
                "--content-url", required=True, help="Exact URL from the repository's report list."
            )(command)
        group.command(action, help=description)(command)

    add(
        "permissions",
        "Read or set who can report disruptive content to the repository administrators.",
    )
    add("list", "List reported content links in the open or resolved queue.")
    add("show", "Locate one report by its GitHub content link.")
    add("resolve", "Mark the selected report as resolved.")
    add("unresolve", "Return the selected report to the open queue.")
