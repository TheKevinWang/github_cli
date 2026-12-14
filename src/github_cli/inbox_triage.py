from collections.abc import Callable
from typing import Any, cast

import click
from pydantic import BaseModel, ConfigDict, Field
from website_cli.operations import OperationBinding

from .workflows.inbox_triage import (
    InboxTriageResult,
    View,
    inbox_list,
    inbox_mark_unread,
    inbox_save,
    inbox_unsave,
)


class InboxRowsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: View = "inbox"


class InboxRowInput(InboxRowsInput):
    thread_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_:./;=+\-]{0,199}$")


class SavedRowInput(InboxRowInput):
    view: View = "saved"


TRIAGE_WORKFLOWS = {
    "account.inbox.list": inbox_list,
    "account.inbox.save": inbox_save,
    "account.inbox.unsave": inbox_unsave,
    "account.inbox.mark-unread": inbox_mark_unread,
}


def triage_bindings(factory: Callable[..., OperationBinding]) -> tuple[OperationBinding, ...]:
    return (
        factory("account.inbox.list", InboxRowsInput, InboxTriageResult),
        factory("account.inbox.save", InboxRowInput, InboxTriageResult),
        factory("account.inbox.unsave", SavedRowInput, InboxTriageResult),
        factory("account.inbox.mark-unread", InboxRowInput, InboxTriageResult),
    )


class InboxTriageClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def _inbox_row(
        self, op: str, view: View, thread_id: str | None = None
    ) -> InboxTriageResult:
        from .operations import OPERATIONS

        args: dict[str, object] = {"view": view}
        if thread_id is not None:
            args["thread_id"] = thread_id
        return cast(InboxTriageResult, await self._execute(OPERATIONS["account.inbox." + op], args))

    async def account_inbox_list(self, *, view: View = "inbox") -> InboxTriageResult:
        return await self._inbox_row("list", view)

    async def account_inbox_save(
        self, thread_id: str, *, view: View = "inbox"
    ) -> InboxTriageResult:
        return await self._inbox_row("save", view, thread_id)

    async def account_inbox_unsave(
        self, thread_id: str, *, view: View = "saved"
    ) -> InboxTriageResult:
        return await self._inbox_row("unsave", view, thread_id)

    async def account_inbox_mark_unread(
        self, thread_id: str, *, view: View = "inbox"
    ) -> InboxTriageResult:
        return await self._inbox_row("mark-unread", view, thread_id)


def register_inbox_triage_commands(
    account_group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @account_group.group("inbox")
    def inbox() -> None:
        """Triage individual notification threads in your personal inbox."""

    views = click.Choice(["inbox", "saved", "done"])

    @inbox.command("list")
    @click.option("--view", type=views, default="inbox", show_default=True)
    @common
    @click.pass_context
    def show(ctx: click.Context, /, view: View, **options: Any) -> None:
        """List website thread IDs, titles, bookmark status, and unread status."""
        run(ctx, "account.inbox.list", {"view": view}, **options)

    def action(name: str, help_text: str) -> None:
        @inbox.command(name, help=help_text)
        @click.option(
            "--id", "thread_id", required=True, help="Exact website thread ID from inbox list."
        )
        @click.option(
            "--view",
            type=views,
            default="saved" if name == "unsave" else "inbox",
            show_default=True,
        )
        @common
        @click.pass_context
        def command(ctx: click.Context, /, thread_id: str, view: View, **options: Any) -> None:
            run(ctx, "account.inbox." + name, {"thread_id": thread_id, "view": view}, **options)

    action("save", "Bookmark one notification for later.")
    action("unsave", "Remove one notification from Saved.")
    action("mark-unread", "Mark one notification unread.")
