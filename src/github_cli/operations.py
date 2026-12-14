from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from website_cli.operations import ExecutionHooks, OperationBinding, OperationSpec
from website_cli.output import serialize
from website_cli.runtime import OperationContext

from .account_settings import ACCOUNT_WORKFLOWS, account_settings_bindings
from .accounts import USERNAME
from .delivery import validate_destination
from .errors import adapt_error, fail
from .inbox_triage import TRIAGE_WORKFLOWS, triage_bindings
from .inbox_view import INBOX_VIEW_WORKFLOWS, inbox_view_bindings
from .models import LoginResult, OrganizationCreateResult, PatCreateResult, ProfileResult
from .org_settings import ORG_WORKFLOWS, org_settings_bindings
from .project_settings import PROJECT_WORKFLOWS, project_settings_bindings
from .replies import REPLY_INPUTS, REPLY_WORKFLOWS
from .repo_settings import REPO_WORKFLOWS, RepositoryInput, repo_settings_bindings
from .search import SEARCH_WORKFLOWS, search_bindings
from .successors import SUCCESSOR_WORKFLOWS, successor_bindings
from .teams import TEAM_WORKFLOWS, team_bindings
from .token_admin import PAT_ADMIN_WORKFLOWS, token_admin_bindings
from .workflows.account_lifecycle import account_delete, account_rename
from .workflows.achievements import achievement_hide, achievement_list, achievement_show
from .workflows.email_pushes import block_email_pushes
from .workflows.email_settings import backup_email, primary_email
from .workflows.profile_activity import activity_overview
from .workflows.repo_restore import deleted_list, repo_restore
from .workflows.repository_defaults import commit_comments, default_branch
from .workflows.saved_replies import ReplyResult
from .workflows.vigilant_mode import vigilant_mode


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class DefaultBranchInput(LoginInput):
    name: str | None = None

    @field_validator("name")
    @classmethod
    def branch_name(cls, value: str | None) -> str | None:
        if value is not None and (
            not value
            or value.startswith(("-", "/"))
            or value.endswith((".", "/"))
            or any(not c.isprintable() or c in " ~^:?*[\\" for c in value)
            or any(token in value for token in ("..", "//", "@{"))
            or any(part.startswith(".") or part.endswith(".lock") for part in value.split("/"))
        ):
            raise ValueError("Supply a valid Git branch name.")
        return value


class AvatarInput(LoginInput):
    image: Path | None = None
    reset: bool = False

    @model_validator(mode="after")
    def check_image(self) -> "AvatarInput":
        if self.image is not None:
            if self.reset:
                raise ValueError("Choose upload or reset.")
            from .workflows.profile_avatar import validate_avatar_image

            self.image = validate_avatar_image(self.image)
        return self


class EnabledInput(LoginInput):
    enabled: bool | None = None


class EmailChoiceInput(LoginInput):
    value: str | None = Field(default=None, min_length=1)


class AccountRenameInput(LoginInput):
    new_name: str

    @field_validator("new_name")
    @classmethod
    def validate_username(cls, value: str) -> str:
        if not USERNAME.fullmatch(value) or "--" in value:
            raise ValueError("Supply a valid GitHub username.")
        return value


class AccountDeletionInput(LoginInput):
    confirm_username: str = Field(min_length=1)
    confirmation_text: str = Field(min_length=1)


class AchievementInput(LoginInput):
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=150)


class RepoOwnerInput(LoginInput):
    owner: str | None = None

    @field_validator("owner")
    @classmethod
    def owner_login(cls, value: str | None) -> str | None:
        if value is not None and not USERNAME.fullmatch(value):
            raise ValueError("Supply a valid repository owner.")
        return value


class RestoreRepoInput(RepositoryInput):
    repository_id: int | None = Field(default=None, gt=0)


class ProfileEditInput(LoginInput):
    pronouns: str | None = None
    timezone: str | None = None
    show_local_time: bool | None = None


class PinsInput(LoginInput):
    items: list[str] | None = Field(default=None, max_length=6)

    @field_validator("items")
    @classmethod
    def unique_items(cls, value: list[str] | None) -> list[str] | None:
        from .workflows.profile_pins import validate_pins

        return validate_pins(value)


class VisibilityInput(LoginInput):
    private: bool | None = None
    private_contributions: bool | None = None
    achievements: bool | None = None


class PatInput(LoginInput):
    name: str = Field(min_length=1, max_length=255)
    token_output: Path | None = None

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError
        return value

    @field_validator("token_output")
    @classmethod
    def destination(cls, value: Path | None) -> Path | None:
        return validate_destination(value) if value is not None else None


class OrgInput(LoginInput):
    namespace: str
    email: str

    @field_validator("namespace")
    @classmethod
    def namespace_valid(cls, value: str) -> str:
        if not USERNAME.fullmatch(value) or "--" in value:
            raise ValueError
        return value.casefold()

    @field_validator("email")
    @classmethod
    def email_valid(cls, value: str) -> str:
        import re

        value = value.strip()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError
        return value


class Arguments:
    def __init__(self, model: type[BaseModel]) -> None:
        self.model = model

    def decode(self, value: object) -> dict[str, Any]:
        try:
            return self.model.model_validate(value).model_dump()
        except ValidationError:
            raise fail("INVALID_INPUT", "Invalid operation arguments.") from None

    def encode(self, value: object) -> object:
        return serialize(self.decode(value))


class Result:
    def __init__(self, model: type[Any]) -> None:
        self.adapter: TypeAdapter[Any] = TypeAdapter(model)

    def decode(self, value: object) -> Any:
        try:
            return self.adapter.validate_python(value)
        except ValidationError:
            raise fail("INVALID_RESULT", "Invalid operation result.", unknown=True) from None

    def encode(self, value: object) -> object:
        return serialize(self.decode(value))


async def no_host() -> None:
    raise fail("CAPABILITY_UNSUPPORTED", "The public GitHub CLI runs browser operations locally.")


async def handle(context: OperationContext, args: Mapping[str, object]) -> object:
    from .api import GitHubClient
    from .site import Page
    from .workflows.login import authenticate, check_identity
    from .workflows.organization import create_organization, is_free_signup
    from .workflows.pat import create_pat

    client = context.services
    if not isinstance(client, GitHubClient) or context.browser is None:
        raise fail("CAPABILITY_UNSUPPORTED", "A GitHub client and browser are required.")
    from .browser_policy import verify_context_route

    await verify_context_route(context, client.runtime)
    page = Page(context.browser, context.settings.step_timeout or client.options.step_timeout)
    account = client.account
    if context.spec.name == "org.create":
        current = (
            await page.state() if await page.evaluate("location.origin") == page.origin else {}
        )
        if not (
            is_free_signup(str(current.get("url", "")), page.origin)
            and check_identity(current, client.username)
        ):
            await authenticate(page, account, client)
        return await create_organization(page, client, str(args["namespace"]), str(args["email"]))
    login = await authenticate(page, account, client)
    if context.spec.name == "login":
        return login
    if context.spec.name == "pat.create":
        return await create_pat(page, client, str(args["name"]), args.get("token_output"))

    page.enable_feature_actions()
    # The registered argument codec has validated these keyword arguments.
    kwargs: dict[str, Any] = dict(args)
    if context.spec.name in WEBSITE_WORKFLOWS:
        return await WEBSITE_WORKFLOWS[context.spec.name](page, client, **kwargs)
    if context.spec.name == "profile.avatar":
        from .workflows.profile_avatar import profile_avatar

        return await profile_avatar(page, client, **kwargs)
    if context.spec.name == "profile.pins":
        from .workflows.profile_pins import profile_pins

        return await profile_pins(page, client, **kwargs)
    from .workflows.profile_settings import profile_edit, profile_visibility

    if context.spec.name == "profile.edit":
        return await profile_edit(page, client, **kwargs)
    if context.spec.name == "profile.visibility":
        return await profile_visibility(page, client, **kwargs)
    raise fail("INVALID_INPUT", "Unknown GitHub operation.")


def binding(name: str, arguments: type[BaseModel], result: type[Any]) -> OperationBinding:
    return OperationBinding(
        OperationSpec(
            "github",
            name,
            effects="authentication"
            if name == "login"
            else (
                "read"
                if name
                in {
                    "reply.list",
                    "reply.show",
                    "saved-search.list",
                    "account.filters.list",
                    "account.successor.show",
                    "account.inbox.list",
                    "repo.deleted-list",
                    "profile.achievement.list",
                    "pat.list",
                }
                else "changes_state"
            ),
            requires_browser=True,
            resource_needs=frozenset({"browser", "proxy"}),
        ),
        handle,
        Arguments(arguments),
        Result(result),
        error_adapter=adapt_error,
        execution_hooks=ExecutionHooks(before_dispatch=no_host),
    )


LOGIN = binding("login", LoginInput, LoginResult)
PAT_CREATE = binding("pat.create", PatInput, PatCreateResult)
ORG_CREATE = binding("org.create", OrgInput, OrganizationCreateResult)
PROFILE_AVATAR = binding("profile.avatar", AvatarInput, ProfileResult)
PROFILE_EDIT = binding("profile.edit", ProfileEditInput, ProfileResult)
PROFILE_PINS = binding("profile.pins", PinsInput, ProfileResult)
PROFILE_VISIBILITY = binding("profile.visibility", VisibilityInput, ProfileResult)
WEBSITE_WORKFLOWS: dict[str, Any] = {
    **ORG_WORKFLOWS,
    **REPLY_WORKFLOWS,
    **REPO_WORKFLOWS,
    **ACCOUNT_WORKFLOWS,
    **SEARCH_WORKFLOWS,
    **PROJECT_WORKFLOWS,
    **SUCCESSOR_WORKFLOWS,
    **INBOX_VIEW_WORKFLOWS,
    **TRIAGE_WORKFLOWS,
    **PAT_ADMIN_WORKFLOWS,
    **TEAM_WORKFLOWS,
    "account.default-branch": default_branch,
    "account.commit-comments": commit_comments,
    "account.primary-email": primary_email,
    "account.backup-email": backup_email,
    "account.block-email-pushes": block_email_pushes,
    "account.vigilant-mode": vigilant_mode,
    "profile.activity-overview": activity_overview,
    "profile.achievement.list": achievement_list,
    "profile.achievement.hide": achievement_hide,
    "profile.achievement.show": achievement_show,
    "account.rename": account_rename,
    "account.delete": account_delete,
    "repo.deleted-list": deleted_list,
    "repo.restore": repo_restore,
}
OPERATIONS = {
    b.spec.name: b
    for b in (
        LOGIN,
        PAT_CREATE,
        ORG_CREATE,
        PROFILE_AVATAR,
        PROFILE_EDIT,
        PROFILE_PINS,
        PROFILE_VISIBILITY,
        *org_settings_bindings(binding),
        *repo_settings_bindings(binding),
        *account_settings_bindings(binding),
        *search_bindings(binding),
        *project_settings_bindings(binding),
        *successor_bindings(binding),
        *inbox_view_bindings(binding),
        *triage_bindings(binding),
        *token_admin_bindings(binding),
        *team_bindings(binding),
        binding("account.default-branch", DefaultBranchInput, ProfileResult),
        binding("account.commit-comments", EnabledInput, ProfileResult),
        binding("account.block-email-pushes", EnabledInput, ProfileResult),
        binding("account.vigilant-mode", EnabledInput, ProfileResult),
        binding("profile.activity-overview", EnabledInput, ProfileResult),
        binding("profile.achievement.list", LoginInput, ProfileResult),
        binding("profile.achievement.hide", AchievementInput, ProfileResult),
        binding("profile.achievement.show", AchievementInput, ProfileResult),
        binding("account.rename", AccountRenameInput, ProfileResult),
        binding("account.delete", AccountDeletionInput, ProfileResult),
        binding("repo.deleted-list", RepoOwnerInput, ProfileResult),
        binding("repo.restore", RestoreRepoInput, ProfileResult),
        binding("account.primary-email", EmailChoiceInput, ProfileResult),
        binding("account.backup-email", EmailChoiceInput, ProfileResult),
        *(binding(name, schema, ReplyResult) for name, schema in REPLY_INPUTS.items()),
    )
}
