"""CLI, typed client, and operation declarations for personal preferences."""

import re
from collections.abc import Callable
from typing import Any, ClassVar, Self, cast

import click
from pydantic import BaseModel, ConfigDict, model_validator
from website_cli.operations import OperationBinding

from .accounts import USERNAME
from .inbox import FILTER_WORKFLOWS, InboxClientMixin, filter_bindings, register_filter_cli
from .workflows.account_settings import (
    ACCESSIBILITY,
    APPEARANCE,
    NOTIFICATIONS,
    AccountPreferenceResult,
    account_accessibility,
    account_appearance,
    account_notifications,
    account_routing,
)


class PreferenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    allowed: ClassVar[set[str]]
    setting: str | None = None
    value: str | None = None

    @model_validator(mode="after")
    def selected(self) -> Self:
        if self.setting is None and self.value is not None:
            raise ValueError("Select a setting before assigning a value.")
        if self.setting is not None and self.setting not in self.allowed:
            raise ValueError("Unknown personal preference.")
        if self.value is not None and (
            len(self.value) > 320 or not all(c.isprintable() for c in self.value)
        ):
            raise ValueError("Invalid setting value.")
        return self


class AppearanceInput(PreferenceInput):
    allowed = set(APPEARANCE)


class AccessibilityInput(PreferenceInput):
    allowed = set(ACCESSIBILITY)


class NotificationInput(PreferenceInput):
    allowed = set(NOTIFICATIONS)


class RoutingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    organization: str | None = None
    email: str | None = None
    remove: bool = False

    @model_validator(mode="after")
    def target(self) -> Self:
        if self.organization is not None and not USERNAME.fullmatch(self.organization):
            raise ValueError("Invalid organization.")
        if (self.remove or self.email is not None) and self.organization is None:
            raise ValueError("Select an organization.")
        if self.email is not None and (
            self.remove or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email)
        ):
            raise ValueError("Choose a verified email or remove the route.")
        return self


ACCOUNT_WORKFLOWS = {
    **FILTER_WORKFLOWS,
    "account.appearance": account_appearance,
    "account.accessibility": account_accessibility,
    "account.notifications": account_notifications,
    "account.routing": account_routing,
}


def account_settings_bindings(
    binding_factory: Callable[[str, type[BaseModel], type[Any]], OperationBinding],
) -> list[OperationBinding]:
    return [
        binding_factory("account.appearance", AppearanceInput, AccountPreferenceResult),
        binding_factory("account.accessibility", AccessibilityInput, AccountPreferenceResult),
        binding_factory("account.notifications", NotificationInput, AccountPreferenceResult),
        binding_factory("account.routing", RoutingInput, AccountPreferenceResult),
        *filter_bindings(binding_factory),
    ]


class AccountSettingsClientMixin(InboxClientMixin):
    async def _account_setting(self, name: str, **arguments: object) -> AccountPreferenceResult:
        from .operations import OPERATIONS

        return cast(
            AccountPreferenceResult, await self._execute(OPERATIONS["account." + name], arguments)
        )

    async def account_appearance(
        self, *, setting: str | None = None, value: str | None = None
    ) -> AccountPreferenceResult:
        return await self._account_setting("appearance", setting=setting, value=value)

    async def account_accessibility(
        self, *, setting: str | None = None, value: str | None = None
    ) -> AccountPreferenceResult:
        return await self._account_setting("accessibility", setting=setting, value=value)

    async def account_notifications(
        self, *, setting: str | None = None, value: str | None = None
    ) -> AccountPreferenceResult:
        return await self._account_setting("notifications", setting=setting, value=value)

    async def account_routing(
        self, *, organization: str | None = None, email: str | None = None, remove: bool = False
    ) -> AccountPreferenceResult:
        return await self._account_setting(
            "routing", organization=organization, email=email, remove=remove
        )


def register_account_cli(
    command: click.Group,
    common: Callable[..., Any],
    run: Callable[..., None],
) -> click.Group:
    account = command.commands.get("account")
    if account is None:
        account = click.Group("account", help="Manage personal GitHub account settings.")
        command.add_command(account)
    if not isinstance(account, click.Group):
        raise TypeError("Expected an account command group.")

    def preference(name: str, choices: list[str], description: str) -> None:
        @click.group(name, help=description, invoke_without_command=True)
        @click.option(
            "--setting",
            type=click.Choice(choices),
            help="Read one preference and its available values.",
        )
        @click.option(
            "--value",
            help="Set the selected preference. For multiple notification channels use a comma-separated list; an empty string clears all.",
        )
        @common
        @click.pass_context
        def invoke(
            ctx: click.Context, /, setting: str | None, value: str | None, **kwargs: Any
        ) -> None:
            if ctx.invoked_subcommand is None:
                run(ctx, "account." + name, {"setting": setting, "value": value}, **kwargs)
            elif setting is not None or value is not None:
                raise click.UsageError("Pass --value to the named preference command.")

        def add_setting(key: str) -> None:
            @invoke.command(key, help=f"Read {key}, list its choices, or save a value.")
            @click.option("--value", help="Use a value from the listed choices.")
            @common
            @click.pass_context
            def named(ctx: click.Context, /, value: str | None, **kwargs: Any) -> None:
                if ctx.parent:
                    for option in kwargs:
                        if ctx.get_parameter_source(option) == click.core.ParameterSource.DEFAULT:
                            kwargs[option] = ctx.parent.params[option]
                run(ctx, "account." + name, {"setting": key, "value": value}, **kwargs)

        for key in choices:
            add_setting(key)
        if name == "notifications":
            register_filter_cli(invoke, common, run)
        account.add_command(invoke)

    preference(
        "appearance",
        list(APPEARANCE),
        "Read or change GitHub theme, contrast, emoji, tab size and Markdown font preferences.",
    )
    preference(
        "accessibility",
        list(ACCESSIBILITY),
        "Read or change keyboard, motion, content, editor and assistive-technology preferences.",
    )
    preference(
        "notifications",
        list(NOTIFICATIONS),
        "Read or choose personal notification channels, events, default email, and delivery switches.",
    )

    @click.group(
        "routing",
        invoke_without_command=True,
        help="Read, set, or remove personal notification email routes for organizations.",
    )
    @click.option("--organization")
    @click.option("--email", help="An address already verified on this account.")
    @click.option(
        "--remove",
        is_flag=True,
        help="Return the selected organization to the default notification address.",
    )
    @common
    @click.pass_context
    def routing(
        ctx: click.Context,
        /,
        organization: str | None,
        email: str | None,
        remove: bool,
        **kwargs: Any,
    ) -> None:
        if ctx.invoked_subcommand is None:
            run(
                ctx,
                "account.routing",
                {"organization": organization, "email": email, "remove": remove},
                **kwargs,
            )
        elif organization or email or remove:
            raise click.UsageError("Pass routing arguments to the named action.")

    @routing.command("list", help="Read the current custom notification routes.")
    @common
    @click.pass_context
    def list_routes(ctx: click.Context, /, **kwargs: Any) -> None:
        run(
            ctx, "account.routing", {"organization": None, "email": None, "remove": False}, **kwargs
        )

    @routing.command(
        "set", help="Route one organization's notifications to an already verified address."
    )
    @click.option("--organization", required=True)
    @click.option("--email", required=True)
    @common
    @click.pass_context
    def set_route(ctx: click.Context, /, organization: str, email: str, **kwargs: Any) -> None:
        run(
            ctx,
            "account.routing",
            {"organization": organization, "email": email, "remove": False},
            **kwargs,
        )

    @routing.command(
        "remove", help="Return one organization's notifications to your default address."
    )
    @click.option("--organization", required=True)
    @common
    @click.pass_context
    def remove_route(ctx: click.Context, /, organization: str, **kwargs: Any) -> None:
        run(
            ctx,
            "account.routing",
            {"organization": organization, "email": None, "remove": True},
            **kwargs,
        )

    account.add_command(routing)
    return account
