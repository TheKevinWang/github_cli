"""Repository discussion category and section commands."""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

import click
from pydantic import field_validator, model_validator

from .repository import RepositoryInput, RepositorySettingsResult

Action = Literal["list", "create", "update", "delete"]
Format = Literal["open", "question", "announcement", "poll"]


class DiscussionInput(RepositoryInput):
    action: Action = "list"
    name: str | None = None
    new_name: str | None = None
    emoji: str | None = None

    @field_validator("name", "new_name", "emoji")
    @classmethod
    def nonempty(cls, text: str | None) -> str | None:
        if text is not None and (not text.strip() or text != text.strip() or "\n" in text):
            raise ValueError("Use a nonempty, single-line name or emoji.")
        return text

    @field_validator("emoji")
    @classmethod
    def shortcode(cls, text: str | None) -> str | None:
        if text is not None and not re.fullmatch(r"[a-zA-Z0-9_+-]+", text.strip(":")):
            raise ValueError("Use a GitHub emoji shortcode such as :bulb:.")
        return text

    @model_validator(mode="after")
    def validate_action(self) -> "DiscussionInput":
        if (self.action == "list") != (self.name is None):
            raise ValueError("Supply a name for the selected change.")
        fields = self.model_dump(exclude={"repository", "action", "name"}, exclude_none=True)
        if self.action == "list" and fields:
            raise ValueError("Editing options require a change action.")
        if self.action != "update" and self.new_name is not None:
            raise ValueError("A new name is only used for an update.")
        if self.action == "delete" and fields.keys() - {"move_to"}:
            raise ValueError("Editing options cannot be used when deleting.")
        if self.action == "update" and not fields:
            raise ValueError("Supply at least one change.")
        return self


class CategoryInput(DiscussionInput):
    description: str | None = None
    format: Format | None = None
    section: str | None = None
    move_to: str | None = None

    @model_validator(mode="after")
    def validate_destination(self) -> "CategoryInput":
        if (self.action == "delete") != (self.move_to is not None):
            raise ValueError("Deleting a category requires a destination category.")
        if self.move_to is not None and (
            not self.move_to.strip() or self.move_to.casefold() == str(self.name).casefold()
        ):
            raise ValueError("Select a different destination category.")
        return self


class SectionInput(DiscussionInput):
    categories: list[str] | None = None

    @field_validator("categories")
    @classmethod
    def distinct_categories(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and (
            any(not name.strip() for name in values)
            or len({name.casefold() for name in values}) != len(values)
        ):
            raise ValueError("Provide distinct, nonempty category names.")
        return values


class DiscussionClientMixin:
    if TYPE_CHECKING:

        async def _repo_setting(
            self, operation: str, parameters: dict[str, object]
        ) -> RepositorySettingsResult: ...

    async def repo_discussion_categories(
        self,
        repository: str,
        *,
        action: Action = "list",
        name: str | None = None,
        new_name: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
        format: Format | None = None,
        section: str | None = None,
        move_to: str | None = None,
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.discussion-categories",
            {
                "repository": repository,
                "action": action,
                "name": name,
                "new_name": new_name,
                "emoji": emoji,
                "description": description,
                "format": format,
                "section": section,
                "move_to": move_to,
            },
        )

    async def repo_discussion_sections(
        self,
        repository: str,
        *,
        action: Action = "list",
        name: str | None = None,
        new_name: str | None = None,
        emoji: str | None = None,
        categories: list[str] | None = None,
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.discussion-sections",
            {
                "repository": repository,
                "action": action,
                "name": name,
                "new_name": new_name,
                "emoji": emoji,
                "categories": categories,
            },
        )


def register_discussion_commands(
    repo: click.Group, common: Callable[..., Any], run: Callable[..., Any]
) -> None:
    @repo.group("discussion-categories")
    def categories() -> None:
        """Manage the categories available for discussions."""

    @repo.group("discussion-sections")
    def sections() -> None:
        """Manage sections and their discussion categories."""

    def register(group: click.Group, action: str) -> None:
        category = group is categories
        operation = "repo.discussion-categories" if category else "repo.discussion-sections"
        parameters = set(
            (
                "name",
                "new_name",
                "emoji",
                "description",
                "format",
                "section",
                "move_to",
                "categories",
            )
        )

        @common
        @click.pass_context
        def command(ctx: click.Context, /, repository: str, **options: Any) -> None:
            data: dict[str, Any] = {"repository": repository, "action": action}
            for key in parameters & options.keys():
                data[key] = options.pop(key)
            if category and options.pop("no_section", False):
                if data.get("section") is not None:
                    raise click.UsageError("Choose --section or --no-section.")
                data["section"] = ""
            if not category and "categories" in data:
                empty = options.pop("clear_categories")
                if data["categories"] and empty:
                    raise click.UsageError("Choose --category or --clear-categories.")
                data["categories"] = (
                    list(data["categories"]) if (data["categories"] or empty) else None
                )
            run(ctx, operation, data, **options)

        cmd = command
        if action in ("create", "update"):
            cmd = click.option("--emoji", help="GitHub emoji shortcode.")(cmd)
            if action == "update":
                cmd = click.option("--new-name")(cmd)
            if category:
                cmd = click.option("--description")(cmd)
                cmd = click.option(
                    "--format", type=click.Choice(["open", "question", "announcement", "poll"])
                )(cmd)
                cmd = click.option("--section", help="Put this category in the named section.")(cmd)
                cmd = click.option(
                    "--no-section", is_flag=True, help="Remove the section assignment."
                )(cmd)
            else:
                cmd = click.option(
                    "--category",
                    "categories",
                    multiple=True,
                    help="Include this category. Repeat to select more.",
                )(cmd)
                cmd = click.option(
                    "--clear-categories", is_flag=True, help="Remove all category assignments."
                )(cmd)
        if category and action == "delete":
            cmd = click.option(
                "--move-to", required=True, help="Destination for existing discussions."
            )(cmd)
        if action != "list":
            cmd = click.argument("name")(cmd)
        cmd = click.argument("repository", metavar="OWNER/REPOSITORY")(cmd)
        group.command(action)(cmd)

    for group in (categories, sections):
        for action in ("list", "create", "update", "delete"):
            register(group, action)
