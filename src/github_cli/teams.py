"""Organization team settings exposed through the GitHub website."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self, cast

import click
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from website_cli.operations import OperationBinding

from .accounts import USERNAME
from .models import ProfileResult
from .workflows.profile_avatar import validate_avatar_image
from .workflows.team_settings import team_avatar, team_parent_request


class TeamInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    org: str
    team: str

    @field_validator("org")
    @classmethod
    def namespace(cls, value: str) -> str:
        if not USERNAME.fullmatch(value) or "--" in value:
            raise ValueError("Supply a GitHub organization login.")
        return value.casefold()

    @field_validator("team", "parent", check_fields=False)
    @classmethod
    def slug(cls, value: str | None) -> str | None:
        if value is not None and (
            not re.fullmatch(r"[\w-][\w.-]{0,99}", value, re.ASCII) or value.endswith(".")
        ):
            raise ValueError("Supply the team slug from its GitHub URL.")
        return value.casefold() if value is not None else None


class TeamAvatarInput(TeamInput):
    image: Path | None = None

    @field_validator("image")
    @classmethod
    def picture(cls, value: Path | None) -> Path | None:
        return validate_avatar_image(value) if value is not None else None


class TeamParentInput(TeamInput):
    parent: str | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.parent == self.team:
            raise ValueError("Select a different team as parent.")
        return self


TEAM_WORKFLOWS = {"team.avatar": team_avatar, "team.parent-request": team_parent_request}


def team_bindings(factory: Callable[..., OperationBinding]) -> tuple[OperationBinding, ...]:
    return (
        factory("team.avatar", TeamAvatarInput, ProfileResult),
        factory("team.parent-request", TeamParentInput, ProfileResult),
    )


class TeamClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def team_avatar(self, org: str, team: str, *, image: Path | None = None) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["team.avatar"], {"org": org, "team": team, "image": image}
            ),
        )

    async def team_parent_request(
        self, org: str, team: str, *, parent: str | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["team.parent-request"], {"org": org, "team": team, "parent": parent}
            ),
        )


def register_team_commands(
    root_group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @root_group.group("team")
    def teams() -> None:
        """Manage a team's profile and parent-team requests."""

    @teams.command("avatar")
    @click.option("--org", required=True, help="Organization login.")
    @click.option("--team", required=True, help="Team slug.")
    @click.option(
        "--file",
        "image",
        type=click.Path(path_type=Path, dir_okay=False, exists=True),
        help="Upload a local PNG, GIF or JPEG.",
    )
    @common
    @click.pass_context
    def avatar(
        ctx: click.Context, /, org: str, team: str, image: Path | None, **options: Any
    ) -> None:
        """Read the team's current avatar or upload a picture."""
        run(ctx, "team.avatar", {"org": org, "team": team, "image": image}, **options)

    @teams.command("parent-request")
    @click.option("--org", required=True, help="Organization login.")
    @click.option("--team", required=True, help="Child team's slug.")
    @click.option(
        "--parent", help="Proposed parent team's slug. Omit to read the current relationship."
    )
    @common
    @click.pass_context
    def parent_request(
        ctx: click.Context, /, org: str, team: str, parent: str | None, **options: Any
    ) -> None:
        """Request a parent team. GitHub applies the change immediately when permitted."""
        run(ctx, "team.parent-request", {"org": org, "team": team, "parent": parent}, **options)
