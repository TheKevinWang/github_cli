from collections.abc import Callable
from typing import Any, cast

import click
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from website_cli.operations import OperationBinding

from .workflows.saved_replies import (
    ReplyResult,
    reply_create,
    reply_delete,
    reply_edit,
    reply_list,
    reply_show,
)


class ReplyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReplyId(ReplyInput):
    reply_id: int = Field(gt=0)


class ReplyFields(ReplyInput):
    @field_validator("title", check_fields=False)
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value or "\n" in value or "\r" in value:
                raise ValueError("Supply a title on one line.")
        return value

    @field_validator("body", check_fields=False)
    @classmethod
    def validate_body(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            if not value.strip():
                raise ValueError("Supply the reply text.")
        return value


class CreateReply(ReplyFields):
    title: str
    body: str


class EditReply(ReplyId, ReplyFields):
    title: str | None = None
    body: str | None = None

    @model_validator(mode="after")
    def requested_change(self) -> "EditReply":
        if self.title is None and self.body is None:
            raise ValueError("Supply a title or body to edit.")
        return self


REPLY_WORKFLOWS = {
    "reply.list": reply_list,
    "reply.show": reply_show,
    "reply.create": reply_create,
    "reply.edit": reply_edit,
    "reply.delete": reply_delete,
}
REPLY_INPUTS: dict[str, type[BaseModel]] = {
    "reply.list": ReplyInput,
    "reply.show": ReplyId,
    "reply.create": CreateReply,
    "reply.edit": EditReply,
    "reply.delete": ReplyId,
}


class ReplyClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def _reply(self, action: str, **arguments: Any) -> ReplyResult:
        from .operations import OPERATIONS

        return cast(ReplyResult, await self._execute(OPERATIONS["reply." + action], arguments))

    async def reply_list(self) -> ReplyResult:
        return await self._reply("list")

    async def reply_show(self, reply_id: int) -> ReplyResult:
        return await self._reply("show", reply_id=reply_id)

    async def reply_create(self, title: str, body: str) -> ReplyResult:
        return await self._reply("create", title=title, body=body)

    async def reply_edit(
        self, reply_id: int, *, title: str | None = None, body: str | None = None
    ) -> ReplyResult:
        return await self._reply("edit", reply_id=reply_id, title=title, body=body)

    async def reply_delete(self, reply_id: int) -> ReplyResult:
        return await self._reply("delete", reply_id=reply_id)


def register_reply_commands(
    group: click.Group, common: Callable[..., Any], run: Callable[..., Any]
) -> None:
    @group.group("reply")
    def reply() -> None:
        """Manage private saved replies for use in comments."""

    @reply.command("list")
    @common
    @click.pass_context
    def list_replies(ctx: click.Context, /, **options: Any) -> None:
        """List the titles and IDs of your saved replies."""
        run(ctx, "reply.list", {}, **options)

    @reply.command("show")
    @click.argument("reply_id", type=click.IntRange(min=1))
    @common
    @click.pass_context
    def show(ctx: click.Context, /, reply_id: int, **options: Any) -> None:
        """Read the Markdown source of a saved reply."""
        run(ctx, "reply.show", {"reply_id": reply_id}, **options)

    @reply.command("create")
    @click.option("--title", required=True)
    @click.option("--body", required=True, help="Markdown text.")
    @common
    @click.pass_context
    def create(ctx: click.Context, /, title: str, body: str, **options: Any) -> None:
        """Create a saved reply in your account settings."""
        run(ctx, "reply.create", {"title": title, "body": body}, **options)

    @reply.command("edit")
    @click.argument("reply_id", type=click.IntRange(min=1))
    @click.option("--title")
    @click.option("--body", help="Replacement Markdown text.")
    @common
    @click.pass_context
    def edit(
        ctx: click.Context, /, reply_id: int, title: str | None, body: str | None, **options: Any
    ) -> None:
        """Change the supplied fields of one saved reply."""
        run(ctx, "reply.edit", {"reply_id": reply_id, "title": title, "body": body}, **options)

    @reply.command("delete")
    @click.argument("reply_id", type=click.IntRange(min=1))
    @common
    @click.pass_context
    def delete(ctx: click.Context, /, reply_id: int, **options: Any) -> None:
        """Delete the saved reply with this ID."""
        run(ctx, "reply.delete", {"reply_id": reply_id}, **options)
