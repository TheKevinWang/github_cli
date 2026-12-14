"""Website-only settings for a selected GitHub repository."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import click
from pydantic import BaseModel, model_validator
from website_cli.operations import OperationBinding

from .repo_discussions import (
    CategoryInput,
    DiscussionClientMixin,
    SectionInput,
    register_discussion_commands,
)
from .repo_reports import ReportsClientMixin, ReportsInput, register_report_commands
from .repository import RepositoryInput as RepositoryInput
from .repository import RepositorySettingsResult as RepositorySettingsResult
from .repository import repository_name as repository_name
from .workflows import repo_settings as workflows
from .workflows.discussion_categories import discussion_categories, discussion_sections
from .workflows.repo_reports import repo_reports
from .workflows.repository_wiki import wiki_edit_restriction


class PreviewInput(RepositoryInput):
    image: Path | None = None
    clear: bool = False

    @model_validator(mode="after")
    def validate_image(self) -> "PreviewInput":
        if self.image is not None:
            if self.clear:
                raise ValueError("Choose an image upload or removal.")
            self.image = workflows.validate_preview(self.image)
        return self


class RepositoryToggle(RepositoryInput):
    enabled: bool | None = None


class PushLimitInput(RepositoryInput):
    maximum: int | None = None
    disable: bool = False

    @model_validator(mode="after")
    def validate_limit(self) -> "PushLimitInput":
        if self.maximum is not None and (self.disable or self.maximum < 2):
            raise ValueError("Choose a limit of at least two or disable the limit.")
        return self


REPO_WORKFLOWS: dict[str, Callable[..., Any]] = {
    "repo.reports": repo_reports,
    "repo.social-preview": workflows.social_preview,
    "repo.auto-close-issues": workflows.auto_close_issues,
    "repo.archive-lfs": workflows.archive_lfs,
    "repo.push-limit": workflows.push_limit,
    "repo.review-limits": workflows.review_limits,
    "repo.wiki-edit-restriction": wiki_edit_restriction,
    "repo.discussion-categories": discussion_categories,
    "repo.discussion-sections": discussion_sections,
}


def repo_settings_bindings(
    binding_factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> list[OperationBinding]:
    models: dict[str, type[BaseModel]] = {
        "repo.reports": ReportsInput,
        "repo.social-preview": PreviewInput,
        "repo.push-limit": PushLimitInput,
        "repo.discussion-categories": CategoryInput,
        "repo.discussion-sections": SectionInput,
    }
    return [
        binding_factory(
            operation, models.get(operation, RepositoryToggle), RepositorySettingsResult
        )
        for operation in REPO_WORKFLOWS
    ]


class RepoSettingsClientMixin(DiscussionClientMixin, ReportsClientMixin):
    if TYPE_CHECKING:

        async def _execute(
            self, binding: OperationBinding, arguments: dict[str, object]
        ) -> object: ...

    async def _repo_setting(
        self, operation: str, parameters: dict[str, object]
    ) -> RepositorySettingsResult:
        from .operations import OPERATIONS

        return cast(
            RepositorySettingsResult, await self._execute(OPERATIONS[operation], parameters)
        )

    async def repo_social_preview(
        self, repository: str, *, image: Path | None = None, clear: bool = False
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.social-preview", {"repository": repository, "image": image, "clear": clear}
        )

    async def repo_auto_close_issues(
        self, repository: str, *, enabled: bool | None = None
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.auto-close-issues", {"repository": repository, "enabled": enabled}
        )

    async def repo_archive_lfs(
        self, repository: str, *, enabled: bool | None = None
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.archive-lfs", {"repository": repository, "enabled": enabled}
        )

    async def repo_review_limits(
        self, repository: str, *, enabled: bool | None = None
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.review-limits", {"repository": repository, "enabled": enabled}
        )

    async def repo_wiki_edit_restriction(
        self, repository: str, *, enabled: bool | None = None
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.wiki-edit-restriction", {"repository": repository, "enabled": enabled}
        )

    async def repo_push_limit(
        self, repository: str, *, maximum: int | None = None, disable: bool = False
    ) -> RepositorySettingsResult:
        return await self._repo_setting(
            "repo.push-limit", {"repository": repository, "maximum": maximum, "disable": disable}
        )


def register_repo_commands(
    command: click.Group, common: Callable[..., Any], run: Callable[..., Any]
) -> None:
    @command.group("repo")
    def repo() -> None:
        """Manage settings for a GitHub repository."""

    register_discussion_commands(repo, common, run)
    register_report_commands(repo, common, run)

    @repo.command("social-preview")
    @click.argument("repository", metavar="OWNER/REPOSITORY")
    @click.option(
        "--image",
        type=click.Path(path_type=Path, dir_okay=False),
        help="Upload a PNG, JPEG or GIF under 1 MB.",
    )
    @click.option("--clear", is_flag=True, help="Remove the custom preview image.")
    @common
    @click.pass_context
    def preview(
        ctx: click.Context, /, repository: str, image: Path | None, clear: bool, **options: Any
    ) -> None:
        """Read, replace or remove the repository's social sharing image."""
        run(
            ctx,
            "repo.social-preview",
            {"repository": repository, "image": image, "clear": clear},
            **options,
        )

    def register_toggle(name: str, help_text: str) -> None:
        @repo.command(name, help=help_text)
        @click.argument("repository", metavar="OWNER/REPOSITORY")
        @click.option("--enable/--disable", "enabled", default=None)
        @common
        @click.pass_context
        def toggle(
            ctx: click.Context, /, repository: str, enabled: bool | None, **options: Any
        ) -> None:
            run(ctx, "repo." + name, {"repository": repository, "enabled": enabled}, **options)

    register_toggle(
        "auto-close-issues", "Control whether merging a linked pull request closes its issues."
    )
    register_toggle("archive-lfs", "Control inclusion of Git LFS objects in source archives.")
    register_toggle("wiki-edit-restriction", "Restrict wiki editing to repository collaborators.")
    register_toggle(
        "review-limits",
        "Restrict approving and requesting changes to people explicitly granted repository access.",
    )

    @repo.command("push-limit")
    @click.argument("repository", metavar="OWNER/REPOSITORY")
    @click.option(
        "--maximum",
        type=click.IntRange(min=2),
        help="Maximum number of branch and tag updates in one push.",
    )
    @click.option("--disable", is_flag=True, help="Remove the single-push limit.")
    @common
    @click.pass_context
    def push_limit(
        ctx: click.Context, /, repository: str, maximum: int | None, disable: bool, **options: Any
    ) -> None:
        """Read or set the repository's limit on branch and tag updates per push."""
        run(
            ctx,
            "repo.push-limit",
            {"repository": repository, "maximum": maximum, "disable": disable},
            **options,
        )
