from collections.abc import Callable
from typing import Any, cast

import click
from pydantic import BaseModel, ConfigDict, Field
from website_cli.operations import OperationBinding

from .workflows.token_admin import TokenAdminResult, TokenKind, pat_list, pat_revoke


class TokenListInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: TokenKind | None = None


class TokenRevokeInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: TokenKind
    token_id: int = Field(gt=0)


PAT_ADMIN_WORKFLOWS = {"pat.list": pat_list, "pat.revoke": pat_revoke}


def token_admin_bindings(factory: Callable[..., OperationBinding]) -> tuple[OperationBinding, ...]:
    return (
        factory("pat.list", TokenListInput, TokenAdminResult),
        factory("pat.revoke", TokenRevokeInput, TokenAdminResult),
    )


class TokenAdminClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def pat_list(self, kind: TokenKind | None = None) -> TokenAdminResult:
        from .operations import OPERATIONS

        return cast(TokenAdminResult, await self._execute(OPERATIONS["pat.list"], {"kind": kind}))

    async def pat_revoke(self, kind: TokenKind, token_id: int) -> TokenAdminResult:
        from .operations import OPERATIONS

        return cast(
            TokenAdminResult,
            await self._execute(OPERATIONS["pat.revoke"], {"kind": kind, "token_id": token_id}),
        )


def register_token_admin_commands(
    pat_group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    kinds = click.Choice(["classic", "fine-grained"])

    @pat_group.command("list")
    @click.option("--kind", type=kinds, help="Limit the inventory to one token type.")
    @common
    @click.pass_context
    def show(ctx: click.Context, /, kind: TokenKind | None, **options: Any) -> None:
        """List the IDs and names of personal access tokens you own."""
        run(ctx, "pat.list", {"kind": kind}, **options)

    @pat_group.command("revoke")
    @click.option("--kind", type=kinds, required=True)
    @click.option(
        "--id",
        "token_id",
        type=click.IntRange(min=1),
        required=True,
        help="Token ID from pat list.",
    )
    @common
    @click.pass_context
    def revoke(ctx: click.Context, /, kind: TokenKind, token_id: int, **options: Any) -> None:
        """Permanently delete the selected personal access token."""
        run(ctx, "pat.revoke", {"kind": kind, "token_id": token_id}, **options)
