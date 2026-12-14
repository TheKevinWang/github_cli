import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

import click
from website_cli import SuppliedAccount
from website_cli.cli import CommandOptions
from website_cli.errors import OperationError
from website_cli.output import serialize
from website_cli.run_logging import steps

from .account_settings import register_account_cli
from .accounts import USERNAME, load_accounts, select_account
from .api import GitHubClient
from .browser_policy import configure_owned, private_trace
from .errors import fail
from .inbox_triage import register_inbox_triage_commands
from .inbox_view import register_inbox_view_commands
from .models import ClientOptions, PatCreateResult
from .operations import WEBSITE_WORKFLOWS
from .org_settings import register_org_commands
from .project_settings import register_project_cli
from .proxy_file import ProxyFile
from .replies import register_reply_commands
from .repo_settings import register_repo_commands
from .search import register_search_commands
from .successors import register_successor_commands
from .teams import register_team_commands
from .token_admin import register_token_admin_commands

F = TypeVar("F", bound=Callable[..., Any])


def common(function: F) -> F:
    decorators = [
        click.option(
            "--account-file", type=click.Path(path_type=Path, dir_okay=False),
            help="Select all accounts in this file unless --account is given.",
        ),
        click.option("--account", multiple=True, help="Repeat to select several GitHub sessions."),
        click.option("--concurrency", type=click.IntRange(min=1), help="Maximum simultaneous accounts."),
        click.option("--stop-on-error", is_flag=True, help="Stop starting accounts after a failure."),
        click.option("--proxy", help="Use an explicit Chrome proxy endpoint."),
        click.option("--proxy-file", type=click.Path(path_type=Path, dir_okay=False),
                     help="Use one proxy endpoint per saved GitHub session."),
        click.option(
            "--proxy-source", type=click.Choice(["supplied", "spinneret"]),
            help="Use a supplied proxy or lease a public Spinneret proxy for this operation.",
        ),
        click.option("--json", "json_output", is_flag=True),
        click.option("--headless", is_flag=True),
        click.option("--email-timeout", type=click.FloatRange(min=0.001), default=300),
        click.option("--poll-interval", type=click.FloatRange(min=0.001), default=5),
        click.option(
            "--operation-timeout", type=click.FloatRange(min=0.001, max=86400), default=600
        ),
        click.option(
            "--step-timeout",
            type=click.FloatRange(min=0.001, max=86400),
            help="Time limit in seconds for each named website action.",
        ),
    ]
    for decorator in reversed(decorators):
        function = decorator(function)
    return function


def selected_accounts(
    root: CommandOptions, names: tuple[str, ...], account_file: Path | None, *, use_default_file: bool
) -> list[SuppliedAccount]:
    if root.authenticate:
        raise fail("INVALID_INPUT", "GitHub commands authenticate their selected accounts as needed.")
    if root.accounts:
        if account_file is not None or names or root.account is not None:
            raise fail("INVALID_INPUT", "Use either --accounts-file or the GitHub account options.")
        accounts = []
        for account in root.accounts:
            username = account.login or account.key
            if (
                account.site != "github"
                or not USERNAME.fullmatch(username)
                or account.key.casefold() != username.casefold()
                or (account.session is not None and account.session.casefold() != username.casefold())
            ):
                raise fail("INVALID_INPUT", "GitHub account keys and sessions must match their username.")
            accounts.append(SuppliedAccount("github", username.casefold(), username,
                                            username.casefold(), account.secrets))
        if not accounts:
            raise fail("INVALID_INPUT", "The accounts file contains no GitHub accounts.")
        return accounts
    if names and root.account is not None:
        raise fail("INVALID_INPUT", "Select all accounts on the GitHub command.")
    names = names or ((root.account,) if root.account is not None else ())
    if any(not USERNAME.fullmatch(name) for name in names):
        raise fail("INVALID_INPUT", "Invalid GitHub session username.")
    if len({name.casefold() for name in names}) != len(names):
        raise fail("INVALID_INPUT", "Duplicate GitHub account selection.")
    path = account_file
    if path is None and use_default_file:
        default_file = Path("github_acc.txt")
        if default_file.exists():
            path = default_file
    if path is not None:
        records = load_accounts(path)
        if names or account_file is None:
            records = [select_account(records, name) for name in names or (None,)]
        return [record.to_supplied_account() for record in records]
    if not names:
        raise fail("INVALID_INPUT", "Select --account USERNAME or supply --account-file PATH.")
    return [SuppliedAccount("github", name.casefold(), name, name.casefold()) for name in names]


def output_data(result: object) -> object:
    data = serialize(result)
    if isinstance(result, PatCreateResult) and result.token is not None and isinstance(data, dict):
        data["token"] = result.token.value
    return data


async def perform(client: GitHubClient, operation: str, arguments: dict[str, Any]) -> object:
    if operation in WEBSITE_WORKFLOWS or operation in {
        "login", "profile.avatar", "profile.edit", "profile.pins", "profile.visibility",
        "browser.status", "browser.close",
    }:
        method = getattr(client, operation.replace(".", "_").replace("-", "_"))
    elif operation == "pat.create":
        method = client.create_pat
    elif operation == "org.create":
        method = client.create_org
    else:
        raise fail("INVALID_INPUT", "Unknown GitHub operation.")
    return await method(**arguments)


def run(ctx: click.Context, /, operation: str, arguments: dict[str, Any], **kwargs: Any) -> None:
    root: CommandOptions = ctx.find_root().obj
    json_output = kwargs["json_output"] or root.json
    names: tuple[str, ...] = kwargs["account"]
    username = names[0] if len(names) == 1 else root.account
    client: GitHubClient | None = None
    try:
        session_control = operation.startswith("browser.")
        accounts = selected_accounts(
            root, names, kwargs["account_file"], use_default_file=not session_control
        )
        if len(accounts) > 1 and root.runtime.operation_id is not None:
            raise fail("INVALID_INPUT", "An operation ID requires a single account.")
        if len(accounts) > 1 and operation == "pat.create" and arguments.get("token_output") is not None:
            raise fail(
                "INVALID_INPUT", "A single token output file requires one account. Batch tokens are returned in JSON."
            )
        proxy_path = kwargs["proxy_file"]
        proxy_file = ProxyFile.load(proxy_path) if proxy_path is not None and not session_control else None
        if kwargs["proxy_source"] is not None:
            root.runtime.explicit_settings["proxy_source"] = kwargs["proxy_source"]
        if kwargs["proxy"] is not None:
            root.runtime.explicit_settings["proxy"] = kwargs["proxy"]
        options = ClientOptions(
            headless=kwargs["headless"],
            verification_timeout=kwargs["email_timeout"],
            poll_interval=kwargs["poll_interval"],
        )
        if kwargs["step_timeout"] is not None:
            root.runtime.explicit_settings["step_timeout"] = kwargs["step_timeout"]
        configure_owned(
            root.runtime, headless=options.headless, timeout=kwargs["operation_timeout"],
            proxy_file=proxy_path is not None,
        )
        if root.runtime.trace_factory is None:
            root.runtime.trace_factory = private_trace

        def create_client(account: SuppliedAccount) -> GitHubClient:
            return GitHubClient(
                runtime=root.runtime, account=account if account.secrets else None,
                username=account.login or account.key, options=options, proxy_file=proxy_file,
            )

        if len(accounts) > 1:
            async def run_account(account: SuppliedAccount) -> object:
                return output_data(await perform(create_client(account), operation, arguments))

            batch = asyncio.run(root.runtime.run_many(
                accounts, "github", run_account,
                concurrency=kwargs.get("concurrency") or root.concurrency,
                stop_on_error=kwargs["stop_on_error"] or root.stop_on_error,
            ))
            click.echo(json.dumps({
                "ok": batch.ok, "site": "github", "operation": operation,
                "data": serialize(batch),
            }, ensure_ascii=False))
            if not batch.ok:
                raise click.exceptions.Exit(1)
            return
        username = accounts[0].login or accounts[0].key
        client = create_client(accounts[0])

        async def record_and_deliver() -> None:
            async with root.runtime.run_logger.operation(
                "github",
                operation,
                client.session.name,
            ):
                result = await perform(client, operation, arguments)
                envelope = {
                    "ok": True,
                    "site": "github",
                    "operation": operation,
                    "account": username,
                    "session": client.session.name,
                    "data": output_data(result),
                }
                async with steps.action("deliver_output"):
                    try:
                        if (
                            isinstance(result, PatCreateResult)
                            and result.token is not None
                            and not json_output
                        ):
                            click.echo(result.token.value)
                        else:
                            click.echo(json.dumps(envelope, ensure_ascii=False))
                    except (OSError, UnicodeError):
                        error = fail(
                            "TOKEN_DELIVERY_FAILED"
                            if isinstance(result, PatCreateResult)
                            else "OUTPUT_FAILED",
                            "Output delivery failed; recover the result from the retained browser.",
                            unknown=True,
                        )
                        if isinstance(result, PatCreateResult):
                            from dataclasses import replace

                            error.result = replace(result, token=None, delivery="failed")  # type: ignore[attr-defined]
                        raise error from None

        asyncio.run(record_and_deliver())
    except OperationError as error:
        envelope = {
            "ok": False,
            "site": "github",
            "operation": operation,
            "account": username,
            "session": client.session.name if client else None,
            "error": error.as_dict(),
        }
        if hasattr(error, "result"):
            envelope["data"] = serialize(error.result)
        try:
            click.echo(json.dumps(envelope, ensure_ascii=False))
        except (OSError, UnicodeError):
            click.echo(error.code + ": " + error.message, err=True)
        raise click.exceptions.Exit(
            error.exit_code or (2 if error.code == "INVALID_INPUT" else 1)
        ) from None
    except KeyboardInterrupt:
        raise click.exceptions.Exit(130) from None


@click.group(help="Perform GitHub.com website tasks for an account, repository, or organization.")
def command() -> None:
    pass


@command.command("login")
@common
@click.pass_context
def login(ctx: click.Context, /, **kwargs: Any) -> None:
    run(ctx, "login", {}, **kwargs)


@command.group()
def pat() -> None:
    """Create classic personal access tokens."""


@pat.command("create")
@click.option("--name", required=True)
@click.option("--token-output", type=click.Path(path_type=Path, dir_okay=False))
@common
@click.pass_context
def pat_create(ctx: click.Context, /, name: str, token_output: Path | None, **kwargs: Any) -> None:
    run(ctx, "pat.create", {"name": name, "token_output": token_output}, **kwargs)


@command.group()
def org() -> None:
    """Create and administer standalone GitHub organizations."""


@org.command("create")
@click.option("--name", "namespace", required=True)
@click.option("--email", required=True)
@common
@click.pass_context
def org_create(ctx: click.Context, /, namespace: str, email: str, **kwargs: Any) -> None:
    run(ctx, "org.create", {"namespace": namespace, "email": email}, **kwargs)


@command.group()
def profile() -> None:
    """Read or change settings on your personal GitHub profile."""


@profile.command("avatar")
@click.option(
    "--file",
    "image",
    type=click.Path(path_type=Path, dir_okay=False, exists=True),
    help="Upload a local image.",
)
@click.option("--reset", is_flag=True, help="Restore the generated identicon.")
@common
@click.pass_context
def profile_avatar(ctx: click.Context, /, image: Path | None, reset: bool, **kwargs: Any) -> None:
    """Inspect, upload, or reset the profile picture."""
    run(ctx, "profile.avatar", {"image": image, "reset": reset}, **kwargs)


@profile.command("edit")
@click.option("--pronouns", help="Pronouns to display. An empty string clears the field.")
@click.option("--timezone", help="Time zone as shown in GitHub’s settings.")
@click.option("--show-local-time/--hide-local-time", default=None)
@common
@click.pass_context
def profile_edit(
    ctx: click.Context,
    /,
    pronouns: str | None,
    timezone: str | None,
    show_local_time: bool | None,
    **kwargs: Any,
) -> None:
    """Read or edit pronouns and local-time settings."""
    run(
        ctx,
        "profile.edit",
        {"pronouns": pronouns, "timezone": timezone, "show_local_time": show_local_time},
        **kwargs,
    )


@profile.command("pins")
@click.option(
    "--item", multiple=True, help="OWNER/REPO or gist:PICKER_ID. Repeat in desired order."
)
@click.option("--clear", is_flag=True, help="Remove all profile pins.")
@common
@click.pass_context
def profile_pins(ctx: click.Context, /, item: tuple[str, ...], clear: bool, **kwargs: Any) -> None:
    """Read the pins, or replace the ordered list (up to six items)."""
    if clear and item:
        raise click.UsageError("Choose --item or --clear.")
    items = list(item) if item or clear else None
    run(ctx, "profile.pins", {"items": items}, **kwargs)


@profile.command("visibility")
@click.option("--private/--public", default=None, help="Set profile privacy.")
@click.option(
    "--show-private-contributions/--hide-private-contributions",
    "private_contributions",
    default=None,
    help="Show or hide private contribution counts.",
)
@click.option("--show-achievements/--hide-achievements", "achievements", default=None)
@common
@click.pass_context
def profile_visibility(
    ctx: click.Context,
    /,
    private: bool | None,
    private_contributions: bool | None,
    achievements: bool | None,
    **kwargs: Any,
) -> None:
    """Read or change activity and achievement visibility."""
    run(
        ctx,
        "profile.visibility",
        {
            "private": private,
            "private_contributions": private_contributions,
            "achievements": achievements,
        },
        **kwargs,
    )


@profile.command("activity-overview")
@click.option("--show/--hide", "enabled", default=None)
@common
@click.pass_context
def profile_activity_overview(ctx: click.Context, /, enabled: bool | None, **options: Any) -> None:
    """Show or hide the activity overview above the contribution timeline."""
    run(ctx, "profile.activity-overview", {"enabled": enabled}, **options)


@profile.group("achievement")
def achievements() -> None:
    """Manage the visibility of individual earned achievement badges."""


@achievements.command("list")
@common
@click.pass_context
def achievement_list(ctx: click.Context, /, **options: Any) -> None:
    """List the badge identifiers offered by the account's gallery."""
    run(ctx, "profile.achievement.list", {}, **options)


@achievements.command("hide")
@click.argument("slug")
@common
@click.pass_context
def achievement_hide(ctx: click.Context, /, slug: str, **options: Any) -> None:
    """Hide one earned badge from the public profile."""
    run(ctx, "profile.achievement.hide", {"slug": slug}, **options)


@achievements.command("show")
@click.argument("slug")
@common
@click.pass_context
def achievement_show(ctx: click.Context, /, slug: str, **options: Any) -> None:
    """Show one earned badge on the public profile."""
    run(ctx, "profile.achievement.show", {"slug": slug}, **options)


@command.group()
def browser() -> None:
    """Inspect or close saved browsers without logging in."""


@browser.command("status")
@common
@click.pass_context
def browser_status(ctx: click.Context, /, **kwargs: Any) -> None:
    run(ctx, "browser.status", {}, **kwargs)


@browser.command("close")
@common
@click.pass_context
def browser_close(ctx: click.Context, /, **kwargs: Any) -> None:
    run(ctx, "browser.close", {}, **kwargs)


register_org_commands(org, common, run)
register_team_commands(command, common, run)
register_token_admin_commands(pat, common, run)
register_reply_commands(command, common, run)
register_repo_commands(command, common, run)
register_search_commands(command, common, run)
register_project_cli(command, common, run)
account_group = register_account_cli(command, common, run)
register_successor_commands(account_group, common, run)
register_inbox_view_commands(account_group, common, run)
register_inbox_triage_commands(account_group, common, run)
repo_group = cast(click.Group, command.commands["repo"])


@repo_group.command("deleted-list")
@click.option("--owner", help="Repository owner's login. Defaults to the selected account.")
@common
@click.pass_context
def repo_deleted_list(ctx: click.Context, /, owner: str | None, **options: Any) -> None:
    """List the repositories GitHub currently offers to restore."""
    run(ctx, "repo.deleted-list", {"owner": owner}, **options)


@repo_group.command("restore")
@click.argument("repository", metavar="OWNER/REPOSITORY")
@click.option(
    "--id", "repository_id", type=click.IntRange(min=1), help="Recovery ID from deleted-list."
)
@common
@click.pass_context
def repo_restore(
    ctx: click.Context, /, repository: str, repository_id: int | None, **options: Any
) -> None:
    """Restore a deleted repository and verify its original numeric ID."""
    run(ctx, "repo.restore", {"repository": repository, "repository_id": repository_id}, **options)


@account_group.command("default-branch")
@click.option("--name", help="Default branch name for new personal repositories.")
@common
@click.pass_context
def account_default_branch(ctx: click.Context, /, name: str | None, **options: Any) -> None:
    """Read or set the default branch name for future personal repositories."""
    run(ctx, "account.default-branch", {"name": name}, **options)


@account_group.command("commit-comments")
@click.option("--enable/--disable", "enabled", default=None)
@common
@click.pass_context
def account_commit_comments(ctx: click.Context, /, enabled: bool | None, **options: Any) -> None:
    """Read or set the default for commit comments on personal repositories."""
    run(ctx, "account.commit-comments", {"enabled": enabled}, **options)


@account_group.command("primary-email")
@click.option("--value", help="Existing email address from this account's choices.")
@common
@click.pass_context
def account_primary_email(ctx: click.Context, /, value: str | None, **options: Any) -> None:
    """Read or select the primary email address."""
    run(ctx, "account.primary-email", {"value": value}, **options)


@account_group.command("backup-email")
@click.option("--value", help="Existing email address or policy from this account's choices.")
@common
@click.pass_context
def account_backup_email(ctx: click.Context, /, value: str | None, **options: Any) -> None:
    """Read or select the backup email address or policy."""
    run(ctx, "account.backup-email", {"value": value}, **options)


@account_group.command("vigilant-mode")
@click.option("--enable/--disable", "enabled", default=None)
@common
@click.pass_context
def account_vigilant_mode(ctx: click.Context, /, enabled: bool | None, **options: Any) -> None:
    """Flag unsigned commits and tags as unverified."""
    run(ctx, "account.vigilant-mode", {"enabled": enabled}, **options)


@account_group.command("block-email-pushes")
@click.option("--enable/--disable", "enabled", default=None)
@common
@click.pass_context
def account_block_email_pushes(ctx: click.Context, /, enabled: bool | None, **options: Any) -> None:
    """Block command-line pushes that expose a private account email."""
    run(ctx, "account.block-email-pushes", {"enabled": enabled}, **options)


@account_group.command("rename")
@click.option("--new-name", required=True)
@common
@click.pass_context
def account_rename(ctx: click.Context, /, new_name: str, **options: Any) -> None:
    """Change the signed-in personal account's username."""
    run(ctx, "account.rename", {"new_name": new_name}, **options)


@account_group.command("delete")
@click.option(
    "--confirm-username", required=True, help="The username of the account to permanently close."
)
@click.option(
    "--confirmation-text",
    required=True,
    help="The exact phrase GitHub displays in its deletion dialog.",
)
@common
@click.pass_context
def account_delete(
    ctx: click.Context, /, confirm_username: str, confirmation_text: str, **options: Any
) -> None:
    """Permanently delete the selected personal account."""
    run(
        ctx,
        "account.delete",
        {"confirm_username": confirm_username, "confirmation_text": confirmation_text},
        **options,
    )


def main() -> None:
    from website_cli.cli import main as website_main

    original = sys.argv
    try:
        sys.argv = [original[0], "github", *original[1:]]
        website_main()
    finally:
        sys.argv = original


if __name__ == "__main__":
    main()
