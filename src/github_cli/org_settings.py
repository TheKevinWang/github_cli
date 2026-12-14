import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

import click
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from website_cli.operations import OperationBinding

from .accounts import USERNAME
from .models import ProfileResult
from .workflows.org_discussions import org_discussions
from .workflows.org_labels import LabelAction, org_default_labels
from .workflows.org_oauth import org_oauth_restrictions
from .workflows.org_pins import Audience, org_pins, validate_organization_pins
from .workflows.org_policies import org_archive, org_commit_comments, org_unarchive
from .workflows.org_settings import (
    MEMBER_CONTROLS,
    org_avatar,
    org_default_branch,
    org_member_permission,
    org_rename,
    org_team_creation,
)
from .workflows.org_token_policy import TokenKind, TokenPolicy, org_token_policy
from .workflows.profile_avatar import validate_avatar_image


class OrganizationSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    org: str

    @field_validator("org")
    @classmethod
    def namespace(cls, value: str) -> str:
        if not USERNAME.fullmatch(value) or "--" in value:
            raise ValueError("Invalid organization namespace.")
        return value.casefold()


class OrganizationPinsInput(OrganizationSettingsInput):
    audience: Audience
    items: list[str] | None = Field(default=None, max_length=6)

    @model_validator(mode="after")
    def valid_repositories(self) -> "OrganizationPinsInput":
        self.items = validate_organization_pins(self.org, self.items)
        return self


class OrganizationTokenPolicyInput(OrganizationSettingsInput):
    kind: TokenKind
    policy: TokenPolicy
    allowed: bool | None = None
    required: bool | None = None
    maximum_days: int | None = Field(default=None, ge=1, le=366)
    unlimited: bool = False

    @model_validator(mode="after")
    def matching_policy(self) -> "OrganizationTokenPolicyInput":
        if self.policy == "approval" and self.kind == "classic":
            raise ValueError("Approval applies to fine-grained tokens.")
        if (
            self.allowed is not None
            and self.policy != "access"
            or self.required is not None
            and self.policy != "approval"
        ):
            raise ValueError("The supplied option selects a different token policy.")
        if (
            (self.maximum_days is not None or self.unlimited)
            and self.policy != "lifetime"
            or self.unlimited
            and self.maximum_days is not None
        ):
            raise ValueError("Choose a maximum in days or unlimited for the lifetime policy.")
        return self


class OrganizationAvatarInput(OrganizationSettingsInput):
    image: Path | None = None
    gravatar_email: str | None = None

    @model_validator(mode="after")
    def valid_action(self) -> "OrganizationAvatarInput":
        if self.image is not None:
            if self.gravatar_email is not None:
                raise ValueError("Choose a local picture or a Gravatar email.")
            self.image = validate_avatar_image(self.image)
        if self.gravatar_email and not re.fullmatch(
            r"[^\s@]+@[^\s@]+\.[^\s@]+", self.gravatar_email
        ):
            raise ValueError("Enter a valid Gravatar email or an empty string to clear it.")
        return self


class OrganizationRenameInput(OrganizationSettingsInput):
    new_name: str

    @field_validator("new_name")
    @classmethod
    def valid_new_name(cls, value: str) -> str:
        return cls.namespace(value)


class TeamCreationInput(OrganizationSettingsInput):
    allow_members: bool | None = None


MemberPolicy = Literal[
    "issue-deletion",
    "repository-visibility-changes",
    "repository-deletion-transfer",
    "project-visibility-changes",
    "repository-app-installation",
    "ruleset-branch-rename",
]


class MemberPermissionInput(TeamCreationInput):
    policy: MemberPolicy


class OrgDiscussionsInput(OrganizationSettingsInput):
    enabled: bool | None = None
    repository: str | None = None

    @model_validator(mode="after")
    def source(self) -> "OrgDiscussionsInput":
        if self.repository is not None and (
            self.enabled is False
            or not re.fullmatch(re.escape(self.org) + r"/[A-Za-z0-9._-]+", self.repository, re.I)
        ):
            raise ValueError(
                "Use an organization-owned source in the form OWNER/REPO when enabling Discussions."
            )
        return self


class OrganizationToggleInput(OrganizationSettingsInput):
    enabled: bool | None = None


class DefaultBranchInput(OrganizationSettingsInput):
    branch: str | None = None

    @field_validator("branch")
    @classmethod
    def branch_name(cls, value: str | None) -> str | None:
        from .operations import DefaultBranchInput as PersonalDefaultBranchInput

        return PersonalDefaultBranchInput.branch_name(value)


class DefaultLabelsInput(OrganizationSettingsInput):
    action: LabelAction = "list"
    name: str | None = Field(default=None, min_length=1, max_length=50)
    new_name: str | None = Field(default=None, min_length=1, max_length=50)
    color: str | None = None
    description: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def valid_label(self) -> "DefaultLabelsInput":
        edits = any(value is not None for value in (self.new_name, self.color, self.description))
        if self.action == "list" and (self.name is not None or edits):
            raise ValueError("Choose an action for a label change.")
        if self.action != "list" and (self.name is None or not self.name.strip()):
            raise ValueError("Supply the label name.")
        if self.new_name is not None and (self.action != "edit" or not self.new_name.strip()):
            raise ValueError("Renaming requires an edit action and a nonempty name.")
        if self.action == "delete" and edits:
            raise ValueError("Delete takes only the current label name.")
        if self.color is not None:
            if not re.fullmatch(r"#?[a-fA-F0-9]{6}", self.color):
                raise ValueError("Use a six-digit hex color.")
            self.color = "#" + self.color.lstrip("#").lower()
        return self


ORG_WORKFLOWS = {
    "org.token-policy": org_token_policy,
    "org.oauth-restrictions": org_oauth_restrictions,
    "org.pins": org_pins,
    "org.discussions": org_discussions,
    "org.member-permission": org_member_permission,
    "org.avatar": org_avatar,
    "org.rename": org_rename,
    "org.team-creation": org_team_creation,
    "org.default-branch": org_default_branch,
    "org.default-labels": org_default_labels,
    "org.archive": org_archive,
    "org.unarchive": org_unarchive,
    "org.commit-comments": org_commit_comments,
}


def org_settings_bindings(
    binding_factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> tuple[OperationBinding, ...]:
    return (
        binding_factory("org.token-policy", OrganizationTokenPolicyInput, ProfileResult),
        binding_factory("org.pins", OrganizationPinsInput, ProfileResult),
        binding_factory("org.discussions", OrgDiscussionsInput, ProfileResult),
        binding_factory("org.member-permission", MemberPermissionInput, ProfileResult),
        binding_factory("org.avatar", OrganizationAvatarInput, ProfileResult),
        binding_factory("org.rename", OrganizationRenameInput, ProfileResult),
        binding_factory("org.team-creation", TeamCreationInput, ProfileResult),
        binding_factory("org.default-branch", DefaultBranchInput, ProfileResult),
        binding_factory("org.default-labels", DefaultLabelsInput, ProfileResult),
        binding_factory("org.archive", OrganizationSettingsInput, ProfileResult),
        binding_factory("org.unarchive", OrganizationSettingsInput, ProfileResult),
        binding_factory("org.commit-comments", OrganizationToggleInput, ProfileResult),
        binding_factory("org.oauth-restrictions", OrganizationToggleInput, ProfileResult),
    )


class OrgSettingsClientMixin:
    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        raise NotImplementedError

    async def org_token_policy(
        self,
        org: str,
        *,
        kind: TokenKind,
        policy: TokenPolicy,
        allowed: bool | None = None,
        required: bool | None = None,
        maximum_days: int | None = None,
        unlimited: bool = False,
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.token-policy"],
                dict(
                    org=org,
                    kind=kind,
                    policy=policy,
                    allowed=allowed,
                    required=required,
                    maximum_days=maximum_days,
                    unlimited=unlimited,
                ),
            ),
        )

    async def org_oauth_restrictions(
        self, org: str, *, enabled: bool | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.oauth-restrictions"], {"org": org, "enabled": enabled}
            ),
        )

    async def org_pins(
        self, org: str, *, audience: Audience, items: list[str] | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.pins"], dict(org=org, audience=audience, items=items)
            ),
        )

    async def org_discussions(
        self, org: str, *, enabled: bool | None = None, repository: str | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.discussions"], dict(org=org, enabled=enabled, repository=repository)
            ),
        )

    async def org_member_permission(
        self, org: str, *, policy: MemberPolicy, allow_members: bool | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.member-permission"],
                dict(org=org, policy=policy, allow_members=allow_members),
            ),
        )

    async def org_archive(self, org: str) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(ProfileResult, await self._execute(OPERATIONS["org.archive"], {"org": org}))

    async def org_unarchive(self, org: str) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(ProfileResult, await self._execute(OPERATIONS["org.unarchive"], {"org": org}))

    async def org_commit_comments(self, org: str, *, enabled: bool | None = None) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.commit-comments"], {"org": org, "enabled": enabled}
            ),
        )

    async def org_avatar(
        self, org: str, *, image: Path | None = None, gravatar_email: str | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.avatar"],
                {"org": org, "image": image, "gravatar_email": gravatar_email},
            ),
        )

    async def org_rename(self, org: str, new_name: str) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(OPERATIONS["org.rename"], {"org": org, "new_name": new_name}),
        )

    async def org_team_creation(
        self, org: str, *, allow_members: bool | None = None
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.team-creation"], {"org": org, "allow_members": allow_members}
            ),
        )

    async def org_default_branch(self, org: str, *, branch: str | None = None) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(OPERATIONS["org.default-branch"], {"org": org, "branch": branch}),
        )

    async def org_default_labels(
        self,
        org: str,
        *,
        action: LabelAction = "list",
        name: str | None = None,
        new_name: str | None = None,
        color: str | None = None,
        description: str | None = None,
    ) -> ProfileResult:
        from .operations import OPERATIONS

        return cast(
            ProfileResult,
            await self._execute(
                OPERATIONS["org.default-labels"],
                {
                    "org": org,
                    "action": action,
                    "name": name,
                    "new_name": new_name,
                    "color": color,
                    "description": description,
                },
            ),
        )


def register_org_commands(
    org_group: click.Group, common_decorator: Callable[..., Any], run_dispatcher: Callable[..., Any]
) -> None:
    @org_group.group(
        "token-policy",
        help="Manage organization-wide policies for classic and fine-grained personal access tokens.",
    )
    def token_group() -> None:
        pass

    def token_command(kind: TokenKind, policy: TokenPolicy, summary: str) -> None:
        @common_decorator
        @click.pass_context
        def token(ctx: click.Context, /, org: str, **options: Any) -> None:
            args = {
                k: options.pop(k)
                for k in ("allowed", "required", "maximum_days", "unlimited")
                if k in options
            }
            run_dispatcher(
                ctx, "org.token-policy", dict(org=org, kind=kind, policy=policy, **args), **options
            )

        cmd = click.option("--org", required=True)(token)
        if policy == "access":
            cmd = click.option("--allow/--restrict", "allowed", default=None)(cmd)
        elif policy == "approval":
            cmd = click.option("--require-approval/--no-approval", "required", default=None)(cmd)
        else:
            cmd = click.option("--days", "maximum_days", type=click.IntRange(1, 366))(cmd)
            cmd = click.option(
                "--unlimited", is_flag=True, help="Remove the mandatory expiration limit."
            )(cmd)
        token_group.command(kind + "-" + policy, help=summary)(cmd)

    token_command(
        "classic",
        "access",
        "Allow or restrict classic personal access tokens for organization resources.",
    )
    token_command(
        "fine-grained",
        "access",
        "Allow or restrict fine-grained tokens for organization resources.",
    )
    token_command(
        "classic",
        "lifetime",
        "Set or remove the maximum lifetime for classic personal access tokens.",
    )
    token_command(
        "fine-grained",
        "lifetime",
        "Set or remove the maximum lifetime for fine-grained personal access tokens.",
    )
    token_command(
        "fine-grained",
        "approval",
        "Require or remove prior administrator approval for fine-grained token requests.",
    )

    @org_group.command(
        "oauth-restrictions", help="Require organization approval for member-authorized OAuth apps."
    )
    @click.option("--org", required=True)
    @click.option(
        "--restrict/--allow",
        "enabled",
        default=None,
        help="Use --allow to permit member-authorized OAuth apps to access organization resources.",
    )
    @common_decorator
    @click.pass_context
    def oauth_restrictions(
        ctx: click.Context, /, org: str, enabled: bool | None, **options: Any
    ) -> None:
        run_dispatcher(ctx, "org.oauth-restrictions", {"org": org, "enabled": enabled}, **options)

    @org_group.command(
        "pins",
        help="Read or replace the ordered repository pins for one organization profile audience.",
    )
    @click.option("--org", required=True, help="Organization namespace.")
    @click.option("--audience", required=True, type=click.Choice(["public", "member"]))
    @click.option(
        "--repo",
        "--item",
        "repositories",
        multiple=True,
        help="OWNER/REPO. Repeat up to six times in the desired order.",
    )
    @click.option("--clear", is_flag=True, help="Remove all pins for the selected audience.")
    @common_decorator
    @click.pass_context
    def pins(
        ctx: click.Context,
        /,
        org: str,
        audience: Audience,
        repositories: tuple[str, ...],
        clear: bool,
        **options: Any,
    ) -> None:
        if repositories and clear:
            raise click.UsageError("Choose --repo or --clear.")
        items = list(repositories) if repositories or clear else None
        run_dispatcher(ctx, "org.pins", dict(org=org, audience=audience, items=items), **options)

    @org_group.command(
        "discussions",
        help="Enable or disable organization Discussions and choose its source repository.",
    )
    @click.option("--org", required=True)
    @click.option("--enable/--disable", "enabled", default=None)
    @click.option("--repository", help="Organization-owned source in OWNER/REPO form.")
    @common_decorator
    @click.pass_context
    def discussions(
        ctx: click.Context,
        /,
        org: str,
        enabled: bool | None,
        repository: str | None,
        **options: Any,
    ) -> None:
        run_dispatcher(
            ctx, "org.discussions", dict(org=org, enabled=enabled, repository=repository), **options
        )

    @org_group.command(
        "discussions-source",
        help="Read or change the source repository for enabled organization Discussions.",
    )
    @click.option("--org", required=True)
    @click.option("--repository", help="Organization-owned source in OWNER/REPO form.")
    @common_decorator
    @click.pass_context
    def source(ctx: click.Context, /, org: str, repository: str | None, **options: Any) -> None:
        run_dispatcher(ctx, "org.discussions", dict(org=org, repository=repository), **options)

    def member_permission(name: str, description: str) -> None:
        @org_group.command(name, help=description)
        @click.option("--org", required=True, help="Organization namespace.")
        @click.option("--allow-members/--owners-only", default=None)
        @common_decorator
        @click.pass_context
        def permission(
            ctx: click.Context, /, org: str, allow_members: bool | None, **options: Any
        ) -> None:
            run_dispatcher(
                ctx,
                "org.member-permission",
                dict(org=org, policy=name, allow_members=allow_members),
                **options,
            )

    for name, control in MEMBER_CONTROLS.items():
        member_permission(name, control.label.rstrip(".") + ".")

    @org_group.command("archive")
    @click.option("--org", required=True, help="Organization namespace to archive.")
    @common_decorator
    @click.pass_context
    def archive(ctx: click.Context, /, org: str, **options: Any) -> None:
        """Archive the organization and its repositories."""
        run_dispatcher(ctx, "org.archive", {"org": org}, **options)

    @org_group.command("unarchive")
    @click.option("--org", required=True, help="Organization namespace to unarchive.")
    @common_decorator
    @click.pass_context
    def unarchive(ctx: click.Context, /, org: str, **options: Any) -> None:
        """Unarchive the organization. Its repositories stay archived."""
        run_dispatcher(ctx, "org.unarchive", {"org": org}, **options)

    @org_group.command("commit-comments")
    @click.option("--org", required=True, help="Organization namespace.")
    @click.option("--enable/--disable", "enabled", default=None)
    @common_decorator
    @click.pass_context
    def comments(ctx: click.Context, /, org: str, enabled: bool | None, **options: Any) -> None:
        """Read or change the default for comments on individual commits."""
        run_dispatcher(ctx, "org.commit-comments", {"org": org, "enabled": enabled}, **options)

    @org_group.command("avatar")
    @click.option("--org", required=True, help="Organization namespace.")
    @click.option("--file", "image", type=click.Path(path_type=Path, dir_okay=False, exists=True))
    @click.option("--gravatar-email", help="Private Gravatar email. An empty string clears it.")
    @common_decorator
    @click.pass_context
    def avatar(
        ctx: click.Context,
        /,
        org: str,
        image: Path | None,
        gravatar_email: str | None,
        **options: Any,
    ) -> None:
        """Inspect the organization's avatar, upload a picture, or change its Gravatar email."""
        run_dispatcher(
            ctx,
            "org.avatar",
            {"org": org, "image": image, "gravatar_email": gravatar_email},
            **options,
        )

    @org_group.command("rename")
    @click.option("--org", required=True, help="Current organization namespace.")
    @click.option("--new-name", required=True, help="New organization namespace.")
    @common_decorator
    @click.pass_context
    def rename(ctx: click.Context, /, org: str, new_name: str, **options: Any) -> None:
        """Change an organization's namespace and verify the new address."""
        run_dispatcher(ctx, "org.rename", {"org": org, "new_name": new_name}, **options)

    @org_group.command("team-creation")
    @click.option("--org", required=True, help="Organization namespace.")
    @click.option("--allow-members/--owners-only", default=None)
    @common_decorator
    @click.pass_context
    def teams(ctx: click.Context, /, org: str, allow_members: bool | None, **options: Any) -> None:
        """Read or change who can create teams."""
        run_dispatcher(
            ctx, "org.team-creation", {"org": org, "allow_members": allow_members}, **options
        )

    @org_group.command("default-branch")
    @click.option("--org", required=True, help="Organization namespace.")
    @click.option("--branch", help="Default branch name for new repositories.")
    @common_decorator
    @click.pass_context
    def branch_default(ctx: click.Context, /, org: str, branch: str | None, **options: Any) -> None:
        """Read or change the default branch name for new repositories."""
        run_dispatcher(ctx, "org.default-branch", {"org": org, "branch": branch}, **options)

    @org_group.group("default-labels")
    def labels() -> None:
        """Manage the labels included in newly created organization repositories."""

    def register_label(action: LabelAction, summary: str) -> None:
        @common_decorator
        @click.pass_context
        def invoke(ctx: click.Context, /, **options: Any) -> None:
            args = {
                k: options.pop(k)
                for k in ("org", "name", "new_name", "color", "description")
                if k in options
            }
            run_dispatcher(ctx, "org.default-labels", {"action": action, **args}, **options)

        invoke = click.option("--org", required=True, help="Organization namespace.")(invoke)
        if action != "list":
            invoke = click.option("--name", required=True, help="Name of the default label.")(
                invoke
            )
        if action == "edit":
            invoke = click.option("--new-name", help="Replacement label name.")(invoke)
        if action in ("create", "edit"):
            invoke = click.option("--color", help="Six-digit hexadecimal color.")(invoke)
            invoke = click.option("--description", help="An empty string clears the description.")(
                invoke
            )
        labels.command(action, help=summary)(invoke)

    register_label("list", "List the organization's default labels.")
    register_label("create", "Create a default label.")
    register_label("edit", "Rename or edit a default label.")
    register_label("delete", "Delete a default label.")
