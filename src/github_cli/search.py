"""Named searches in the personal GitHub search dialog."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import click
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator, model_validator
from website_cli.operations import OperationBinding

from .workflows import saved_searches


@dataclass(frozen=True)
class SavedSearch:
    name: str
    query: str


@dataclass(frozen=True)
class SavedSearchResult:
    operation: str
    changed: bool
    searches: list[SavedSearch]


class SearchListInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SearchNameInput(SearchListInput):
    name: str

    @field_validator("name", "query", "new_name", check_fields=False)
    @classmethod
    def nonempty_line(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and (not value.strip() or any(ord(c) < 32 for c in value)):
            raise ValueError("A saved search name or query must contain a single nonblank line.")
        if value is not None and len(value.encode("utf-16-le")) // 2 > (
            500 if info.field_name == "query" else 50
        ):
            raise ValueError("The name or query exceeds GitHub's editor limit.")
        return value


class SearchCreateInput(SearchNameInput):
    query: str


class SearchUpdateInput(SearchNameInput):
    new_name: str | None = None
    query: str | None = None

    @model_validator(mode="after")
    def has_change(self) -> "SearchUpdateInput":
        if self.new_name is None and self.query is None:
            raise ValueError("Choose a new name or query.")
        return self


SEARCH_WORKFLOWS: dict[str, Callable[..., Any]] = {
    "saved-search.list": saved_searches.search_list,
    "saved-search.create": saved_searches.search_create,
    "saved-search.update": saved_searches.search_update,
    "saved-search.delete": saved_searches.search_delete,
}


def search_bindings(
    binding_factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> list[OperationBinding]:
    models: dict[str, type[BaseModel]] = {
        "list": SearchListInput,
        "create": SearchCreateInput,
        "update": SearchUpdateInput,
        "delete": SearchNameInput,
    }
    return [
        binding_factory("saved-search." + key, model, SavedSearchResult)
        for key, model in models.items()
    ]


class SavedSearchClientMixin:
    if TYPE_CHECKING:

        async def _execute(
            self, binding: OperationBinding, arguments: dict[str, object]
        ) -> object: ...

    async def _saved_search(self, name: str, args: dict[str, object]) -> SavedSearchResult:
        from .operations import OPERATIONS

        return cast(
            SavedSearchResult, await self._execute(OPERATIONS["saved-search." + name], args)
        )

    async def saved_search_list(self) -> SavedSearchResult:
        return await self._saved_search("list", {})

    async def saved_search_create(self, name: str, query: str) -> SavedSearchResult:
        return await self._saved_search("create", {"name": name, "query": query})

    async def saved_search_update(
        self, name: str, *, new_name: str | None = None, query: str | None = None
    ) -> SavedSearchResult:
        return await self._saved_search(
            "update", {"name": name, "new_name": new_name, "query": query}
        )

    async def saved_search_delete(self, name: str) -> SavedSearchResult:
        return await self._saved_search("delete", {"name": name})


def register_search_commands(
    command: click.Group, common: Callable[..., Any], run: Callable[..., Any]
) -> None:
    @command.group("saved-search")
    def group() -> None:
        """Manage the named queries in your GitHub search dialog."""

    @group.command("list")
    @common
    @click.pass_context
    def list_searches(ctx: click.Context, /, **options: Any) -> None:
        """List saved query names and their search text."""
        run(ctx, "saved-search.list", {}, **options)

    @group.command("create")
    @click.argument("name")
    @click.option("--query", required=True)
    @common
    @click.pass_context
    def create(ctx: click.Context, /, name: str, query: str, **options: Any) -> None:
        """Save a named GitHub search query."""
        run(ctx, "saved-search.create", {"name": name, "query": query}, **options)

    @group.command("update")
    @click.argument("name")
    @click.option("--new-name")
    @click.option("--query")
    @common
    @click.pass_context
    def update(
        ctx: click.Context, /, name: str, new_name: str | None, query: str | None, **options: Any
    ) -> None:
        """Change a saved query's name or search text."""
        run(
            ctx,
            "saved-search.update",
            {"name": name, "new_name": new_name, "query": query},
            **options,
        )

    @group.command("delete")
    @click.argument("name")
    @common
    @click.pass_context
    def delete(ctx: click.Context, /, name: str, **options: Any) -> None:
        """Delete one saved query by name."""
        run(ctx, "saved-search.delete", {"name": name}, **options)
