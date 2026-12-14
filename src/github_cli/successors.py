from collections.abc import Callable
from typing import Any, cast

import click
from pydantic import BaseModel, ConfigDict, field_validator
from website_cli.operations import OperationBinding

from .accounts import USERNAME
from .workflows.successors import (
    SuccessorResult,
    successor_invite,
    successor_remove,
    successor_show,
)


class SuccessorShowInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SuccessorTargetInput(SuccessorShowInput):
    username: str

    @field_validator("username")
    @classmethod
    def login(cls, value: str) -> str:
        if not USERNAME.fullmatch(value) or "--" in value:
            raise ValueError("Supply an exact GitHub username.")
        return value.casefold()


SUCCESSOR_WORKFLOWS = {
    "account.successor.show": successor_show,
    "account.successor.invite": successor_invite,
    "account.successor.remove": successor_remove,
}


def successor_bindings(
    binding_factory: Callable[..., OperationBinding],
) -> tuple[OperationBinding, ...]:
    return (
        binding_factory("account.successor.show", SuccessorShowInput, SuccessorResult),
        binding_factory("account.successor.invite", SuccessorTargetInput, SuccessorResult),
        binding_factory("account.successor.remove", SuccessorTargetInput, SuccessorResult),
    )


class SuccessorClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def account_successor_show(self) -> SuccessorResult:
        from .operations import OPERATIONS

        return cast(SuccessorResult, await self._execute(OPERATIONS["account.successor.show"], {}))

    async def account_successor_invite(self, username: str) -> SuccessorResult:
        from .operations import OPERATIONS

        return cast(
            SuccessorResult,
            await self._execute(OPERATIONS["account.successor.invite"], {"username": username}),
        )

    async def account_successor_remove(self, username: str) -> SuccessorResult:
        from .operations import OPERATIONS

        return cast(
            SuccessorResult,
            await self._execute(OPERATIONS["account.successor.remove"], {"username": username}),
        )


def register_successor_commands(
    account_group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @account_group.group("successor")
    def successor() -> None:
        """Manage the successor for the selected personal account's repositories."""

    @successor.command("show")
    @common
    @click.pass_context
    def show(ctx: click.Context, /, **options: Any) -> None:
        """Look up the designated successor or pending invitation."""
        run(ctx, "account.successor.show", {}, **options)

    @successor.command("invite")
    @click.option("--username", required=True, help="Exact GitHub login to invite.")
    @common
    @click.pass_context
    def invite(ctx: click.Context, /, username: str, **options: Any) -> None:
        """Invite a user to become your GitHub successor."""
        run(ctx, "account.successor.invite", {"username": username}, **options)

    @successor.command("remove")
    @click.option("--username", required=True, help="Current successor's exact GitHub login.")
    @common
    @click.pass_context
    def remove(ctx: click.Context, /, username: str, **options: Any) -> None:
        """Remove a designation or cancel a pending invitation."""
        run(ctx, "account.successor.remove", {"username": username}, **options)
