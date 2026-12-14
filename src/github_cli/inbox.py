from collections.abc import Callable
from typing import Any, Self, cast

import click
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from website_cli.operations import OperationBinding

from .workflows.inbox_filters import (
    InboxFilterResult,
    filters_create,
    filters_delete,
    filters_edit,
    filters_list,
)


class FilterInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("name", "query", check_fields=False)
    @classmethod
    def text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or not value.isprintable()):
            raise ValueError("Provide a nonempty single-line value.")
        return value


class FilterCreate(FilterInput):
    name: str
    query: str


class FilterId(FilterInput):
    filter_id: str = Field(pattern=r"^[A-Za-z0-9_=-]+$")


class FilterEdit(FilterId):
    name: str | None = None
    query: str | None = None

    @model_validator(mode="after")
    def has_change(self) -> Self:
        if self.name is None and self.query is None:
            raise ValueError("Supply a name or query.")
        return self


FILTER_WORKFLOWS = {
    "account.filters.list": filters_list,
    "account.filters.create": filters_create,
    "account.filters.edit": filters_edit,
    "account.filters.delete": filters_delete,
}


def filter_bindings(
    factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> list[OperationBinding]:
    return [
        factory("account.filters.list", FilterInput, InboxFilterResult),
        factory("account.filters.create", FilterCreate, InboxFilterResult),
        factory("account.filters.edit", FilterEdit, InboxFilterResult),
        factory("account.filters.delete", FilterId, InboxFilterResult),
    ]


class InboxClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def _inbox_filters(self, operation: str, **args: object) -> InboxFilterResult:
        from .operations import OPERATIONS

        return cast(
            InboxFilterResult, await self._execute(OPERATIONS["account.filters." + operation], args)
        )

    async def account_filters_list(self) -> InboxFilterResult:
        return await self._inbox_filters("list")

    async def account_filters_create(self, *, name: str, query: str) -> InboxFilterResult:
        return await self._inbox_filters("create", name=name, query=query)

    async def account_filters_edit(
        self, *, filter_id: str, name: str | None = None, query: str | None = None
    ) -> InboxFilterResult:
        return await self._inbox_filters("edit", filter_id=filter_id, name=name, query=query)

    async def account_filters_delete(self, *, filter_id: str) -> InboxFilterResult:
        return await self._inbox_filters("delete", filter_id=filter_id)


def register_filter_cli(
    group: click.Group, common: Callable[..., Any], run: Callable[..., None]
) -> None:
    @group.group("filters", help="Manage your private notification inbox filters.")
    def filters() -> None:
        pass

    @filters.command("list", help="List saved filter IDs, names, and queries.")
    @common
    @click.pass_context
    def show(ctx: click.Context, /, **kwargs: Any) -> None:
        run(ctx, "account.filters.list", {}, **kwargs)

    @filters.command("create", help="Create a named notification-inbox query.")
    @click.option("--name", required=True)
    @click.option("--query", required=True)
    @common
    @click.pass_context
    def create(ctx: click.Context, /, name: str, query: str, **kwargs: Any) -> None:
        run(ctx, "account.filters.create", {"name": name, "query": query}, **kwargs)

    @filters.command("edit", help="Update a saved filter's name or query by ID.")
    @click.option("--id", "filter_id", required=True)
    @click.option("--name")
    @click.option("--query")
    @common
    @click.pass_context
    def edit(
        ctx: click.Context, /, filter_id: str, name: str | None, query: str | None, **kwargs: Any
    ) -> None:
        run(
            ctx,
            "account.filters.edit",
            {"filter_id": filter_id, "name": name, "query": query},
            **kwargs,
        )

    @filters.command("delete", help="Remove one private inbox filter by ID.")
    @click.option("--id", "filter_id", required=True)
    @common
    @click.pass_context
    def delete(ctx: click.Context, /, filter_id: str, **kwargs: Any) -> None:
        run(ctx, "account.filters.delete", {"filter_id": filter_id}, **kwargs)
