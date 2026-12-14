from collections.abc import Callable
from typing import Any, Literal, cast

import click
from pydantic import BaseModel, ConfigDict
from website_cli.operations import OperationBinding

from .workflows.inbox_view import OPTIONS, InboxViewResult, inbox_group, inbox_query, inbox_sort


class QueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: Literal["all", "unread"] | None = None


class SortInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: Literal["newest", "oldest"] | None = None


class GroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: Literal["date", "repository"] | None = None


INBOX_VIEW_WORKFLOWS = {
    "account.inbox-view.query": inbox_query,
    "account.inbox-view.sort": inbox_sort,
    "account.inbox-view.group": inbox_group,
}


def inbox_view_bindings(factory: Callable[..., OperationBinding]) -> tuple[OperationBinding, ...]:
    return (
        factory("account.inbox-view.query", QueryInput, InboxViewResult),
        factory("account.inbox-view.sort", SortInput, InboxViewResult),
        factory("account.inbox-view.group", GroupInput, InboxViewResult),
    )


class InboxViewClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def _inbox_view(self, setting: str, value: str | None) -> InboxViewResult:
        from .operations import OPERATIONS

        return cast(
            InboxViewResult,
            await self._execute(OPERATIONS["account.inbox-view." + setting], {"value": value}),
        )

    async def account_inbox_view_query(
        self, value: Literal["all", "unread"] | None = None
    ) -> InboxViewResult:
        return await self._inbox_view("query", value)

    async def account_inbox_view_sort(
        self, value: Literal["newest", "oldest"] | None = None
    ) -> InboxViewResult:
        return await self._inbox_view("sort", value)

    async def account_inbox_view_group(
        self, value: Literal["date", "repository"] | None = None
    ) -> InboxViewResult:
        return await self._inbox_view("group", value)


def register_inbox_view_commands(
    account_group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @account_group.group("inbox-view")
    def inbox_view() -> None:
        """Read or change how notifications appear in your personal inbox."""

    def register(setting: str, help_text: str) -> None:
        @inbox_view.command(setting, help=help_text)
        @click.option(
            "--value",
            type=click.Choice(list(OPTIONS[setting])),
            help="Omit to read the current preference.",
        )
        @common
        @click.pass_context
        def command(ctx: click.Context, /, value: str | None, **options: Any) -> None:
            run(ctx, "account.inbox-view." + setting, {"value": value}, **options)

    register("query", "Show all notifications or unread notifications by default.")
    register("sort", "Order notifications from newest or oldest first.")
    register("group", "Group inbox notifications by date or repository.")
