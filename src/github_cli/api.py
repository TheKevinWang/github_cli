from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import cast

from website_cli import ExecutionRuntime, RunLogger, SecretValue, SuppliedAccount
from website_cli.browser.engine import DefaultSessionLifecycle
from website_cli.errors import OperationError
from website_cli.operations import OperationBinding
from website_cli.sessions.models import SessionKey
from website_cli.sessions.store import SessionRecord

from .account_settings import AccountSettingsClientMixin
from .accounts import USERNAME, GitHubAccountRecord
from .browser_policy import (
    configure_owned,
    github_settings,
    install_browser_policy,
    normalize_proxy,
    private_trace,
    require_saved_route,
    selected_record,
    validate_runtime,
)
from .errors import fail
from .inbox_triage import InboxTriageClientMixin
from .inbox_view import InboxViewClientMixin
from .mail.base import EmailVerifier
from .models import (
    BrowserCloseResult,
    BrowserStatusResult,
    ClientOptions,
    LoginResult,
    OrganizationCreateResult,
    PatCreateResult,
    ProfileResult,
)
from .operations import (
    LOGIN,
    OPERATIONS,
    ORG_CREATE,
    PAT_CREATE,
    PROFILE_AVATAR,
    PROFILE_EDIT,
    PROFILE_PINS,
    PROFILE_VISIBILITY,
)
from .org_settings import OrgSettingsClientMixin
from .project_settings import ProjectSettingsClientMixin
from .proxy_file import FileProxyAssignments, ProxyFile
from .replies import ReplyClientMixin
from .repo_settings import RepoSettingsClientMixin
from .search import SavedSearchClientMixin
from .successors import SuccessorClientMixin
from .teams import TeamClientMixin
from .token_admin import TokenAdminClientMixin


class GitHubClient(
    AccountSettingsClientMixin,
    InboxViewClientMixin,
    InboxTriageClientMixin,
    OrgSettingsClientMixin,
    ProjectSettingsClientMixin,
    RepoSettingsClientMixin,
    ReplyClientMixin,
    SavedSearchClientMixin,
    SuccessorClientMixin,
    TeamClientMixin,
    TokenAdminClientMixin,
):
    def __init__(
        self,
        *,
        runtime: ExecutionRuntime | None = None,
        account: GitHubAccountRecord | SuppliedAccount | None = None,
        username: str | None = None,
        options: ClientOptions | None = None,
        proxy_file: ProxyFile | None = None,
        verifier: EmailVerifier | None = None,
        run_logger: RunLogger | None = None,
    ) -> None:
        self.options = options or ClientOptions()
        self.proxy_file = proxy_file
        supplied = (
            account.to_supplied_account() if isinstance(account, GitHubAccountRecord) else account
        )
        login = username or (supplied.login or supplied.key if supplied else None)
        if login is None or not USERNAME.fullmatch(login):
            raise fail("INVALID_INPUT", "Select a GitHub account username.")
        if supplied and (
            supplied.site != "github"
            or supplied.key != login.casefold()
            or supplied.session not in (None, login.casefold())
            or (supplied.login is not None and supplied.login.casefold() != login.casefold())
        ):
            raise fail("INVALID_INPUT", "Account identity/session does not match the selection.")
        self.username = login
        self.session = SessionKey("github", login.casefold())
        self.account = supplied
        self.verifier = verifier
        self.runtime = (
            runtime
            if runtime is not None
            else ExecutionRuntime(
                settings={"timeout": 600},
                trace_factory=private_trace,
                run_logger=run_logger,
            )
        )
        if runtime is not None and run_logger is not None and run_logger is not runtime.run_logger:
            raise fail("INVALID_INPUT", "Configure logging on the supplied runtime.")
        if runtime is None:
            configure_owned(
                self.runtime, headless=self.options.headless, proxy_file=proxy_file is not None
            )
        if self.account is not None:
            from .auth.totp import validate_secret

            resolved = self.account.resolve(self.runtime.environment)
            seed = resolved.secrets.get("totp")
            if isinstance(seed, SecretValue):
                validate_secret(seed.value)
        for value in (
            self.options.step_timeout,
            self.options.verification_timeout,
            self.options.poll_interval,
        ):
            import math

            if not math.isfinite(value) or value <= 0:
                raise fail("INVALID_INPUT", "Timeouts and polling interval must be positive.")

    async def _execute(self, binding: OperationBinding, arguments: dict[str, object]) -> object:
        async with self.runtime.run_logger.operation(
            "github", binding.spec.name, self.session.name
        ):
            return await self._execute_bound(binding, arguments)

    async def _execute_bound(
        self, binding: OperationBinding, arguments: dict[str, object]
    ) -> object:
        # Validate codecs before runtime policy, provider acquisition, or browser effects.
        binding.argument_codec.decode(arguments)
        settings = validate_runtime(self.runtime, proxy_file=self.proxy_file is not None)
        if settings.browser_kind == "camoufox" and binding.spec.name != "login":
            raise fail("CAPABILITY_UNSUPPORTED", "This operation needs a retained Chrome browser.")
        active = binding
        if self.account is not None:
            active = replace(
                binding,
                spec=replace(
                    binding.spec, resource_needs=binding.spec.resource_needs | {"account"}
                ),
            )
        if settings.proxy_source == "spinneret":
            install_browser_policy(self.runtime)
            return await self._execute_with_proxy(active, arguments, None, leased=True)
        if self.runtime.browser_debug.cdp and self.proxy_file is None:
            return await self._execute_with_proxy(active, arguments, None)
        assignments = FileProxyAssignments(self.runtime)
        async with assignments.session_guard(self.session):
            proxy = None
            created = False
            if self.proxy_file is not None:
                bound_route = None
                record = await selected_record(self.runtime, self.session)
                if record is not None and record.instance is not None:
                    require_saved_route(record, self.runtime.browser_debug.cdp, match_route=False)
                    saved = record.settings.get("route_fingerprint")
                    if not isinstance(saved, str):
                        raise fail(
                            "REBIND_REQUIRED",
                            "Close the saved browser before changing its proxy route.",
                        )
                    bound_route = saved
                proxy, created = await assignments.assign(
                    self.session, self.proxy_file, bound_route=bound_route
                )
            elif settings.proxy is not None:
                proxy = SecretValue(normalize_proxy(settings.proxy))
            try:
                result = await self._execute_with_proxy(active, arguments, proxy)
            except OperationError as error:
                uncertain = (
                    isinstance(error.details, dict) and error.details.get("cleanup_unverified") is True
                )
                if created and error.outcome == "not_started" and not uncertain:
                    try:
                        await self._release_if_unused(assignments)
                    except Exception:
                        self.runtime.diagnostics("Could not reconcile the file proxy reservation.")
                raise
            if created:
                await self._release_if_unused(assignments)
            return result

    async def _release_if_unused(self, assignments: FileProxyAssignments) -> None:
        # The session guard spans allocation, execution, and this final read.
        record = await selected_record(self.runtime, self.session)
        if record is not None and record.instance is None:
            await assignments.release(self.session)

    async def _execute_with_proxy(
        self,
        binding: OperationBinding,
        arguments: dict[str, object],
        proxy: SecretValue | None,
        *,
        leased: bool = False,
    ) -> object:
        record = await selected_record(self.runtime, self.session)
        endpoint = self.runtime.browser_debug.cdp
        if record is not None and (record.instance is not None or endpoint):
            if leased:
                raise fail(
                    "REBIND_REQUIRED", "Close the saved browser before using a Spinneret lease."
                )
            inherited = require_saved_route(record, endpoint, match_route=False)
            if endpoint is None or proxy is not None:
                fingerprint = sha256(proxy.value.encode()).hexdigest() if proxy else None
                inherit_host = (
                    proxy is None and github_settings(self.runtime).route_intent == "inherit"
                )
                if (
                    fingerprint != record.settings.get("route_fingerprint")
                    or inherited != inherit_host
                ):
                    raise fail(
                        "REBIND_REQUIRED", "Close the saved browser before changing its proxy route."
                    )
        elif endpoint:
            raise fail(
                "CAPABILITY_UNSUPPORTED", "Selected repository cannot verify CDP route evidence."
            )
        return await self.runtime.execute(
            binding,
            arguments,
            session=self.session,
            account=self.account,
            proxy=proxy if endpoint is None else None,
            services=self,
        )

    async def login(self) -> LoginResult:
        return cast(LoginResult, await self._execute(LOGIN, {}))

    async def create_pat(self, name: str, *, token_output: Path | None = None) -> PatCreateResult:
        return cast(
            PatCreateResult,
            await self._execute(PAT_CREATE, {"name": name, "token_output": token_output}),
        )

    async def create_org(self, namespace: str, email: str) -> OrganizationCreateResult:
        return cast(
            OrganizationCreateResult,
            await self._execute(ORG_CREATE, {"namespace": namespace, "email": email}),
        )

    async def profile_avatar(
        self, *, image: Path | None = None, reset: bool = False
    ) -> ProfileResult:
        return cast(
            ProfileResult, await self._execute(PROFILE_AVATAR, {"image": image, "reset": reset})
        )

    async def profile_edit(
        self,
        *,
        pronouns: str | None = None,
        timezone: str | None = None,
        show_local_time: bool | None = None,
    ) -> ProfileResult:
        return cast(
            ProfileResult,
            await self._execute(
                PROFILE_EDIT,
                {
                    "pronouns": pronouns,
                    "timezone": timezone,
                    "show_local_time": show_local_time,
                },
            ),
        )

    async def profile_pins(self, *, items: list[str] | None = None) -> ProfileResult:
        return cast(ProfileResult, await self._execute(PROFILE_PINS, {"items": items}))

    async def profile_visibility(
        self,
        *,
        private: bool | None = None,
        private_contributions: bool | None = None,
        achievements: bool | None = None,
    ) -> ProfileResult:
        return cast(
            ProfileResult,
            await self._execute(
                PROFILE_VISIBILITY,
                {
                    "private": private,
                    "private_contributions": private_contributions,
                    "achievements": achievements,
                },
            ),
        )

    async def _setting(self, operation: str, **arguments: object) -> ProfileResult:
        return cast(ProfileResult, await self._execute(OPERATIONS[operation], arguments))

    async def account_default_branch(self, name: str | None = None) -> ProfileResult:
        """Read or set the initial branch name for newly created personal repositories."""
        return await self._setting("account.default-branch", name=name)

    async def account_commit_comments(self, enabled: bool | None = None) -> ProfileResult:
        """Read or set the commit comment default for personal repositories."""
        return await self._setting("account.commit-comments", enabled=enabled)

    async def account_primary_email(self, value: str | None = None) -> ProfileResult:
        return await self._setting("account.primary-email", value=value)

    async def account_backup_email(self, value: str | None = None) -> ProfileResult:
        return await self._setting("account.backup-email", value=value)

    async def account_block_email_pushes(self, enabled: bool | None = None) -> ProfileResult:
        """Read or set private-email push protection when GitHub offers it."""
        return await self._setting("account.block-email-pushes", enabled=enabled)

    async def account_vigilant_mode(self, enabled: bool | None = None) -> ProfileResult:
        return await self._setting("account.vigilant-mode", enabled=enabled)

    async def profile_activity_overview(self, enabled: bool | None = None) -> ProfileResult:
        return await self._setting("profile.activity-overview", enabled=enabled)

    async def profile_achievement_list(self) -> ProfileResult:
        return await self._setting("profile.achievement.list")

    async def profile_achievement_hide(self, slug: str) -> ProfileResult:
        return await self._setting("profile.achievement.hide", slug=slug)

    async def profile_achievement_show(self, slug: str) -> ProfileResult:
        return await self._setting("profile.achievement.show", slug=slug)

    async def account_rename(self, new_name: str) -> ProfileResult:
        """Rename the authenticated personal account."""
        return await self._setting("account.rename", new_name=new_name)

    async def account_delete(
        self, *, confirm_username: str, confirmation_text: str
    ) -> ProfileResult:
        """Permanently close the selected account after the website's confirmations."""
        return await self._setting(
            "account.delete", confirm_username=confirm_username, confirmation_text=confirmation_text
        )

    async def repo_deleted_list(self, owner: str | None = None) -> ProfileResult:
        return await self._setting("repo.deleted-list", owner=owner)

    async def repo_restore(
        self, repository: str, *, repository_id: int | None = None
    ) -> ProfileResult:
        return await self._setting(
            "repo.restore", repository=repository, repository_id=repository_id
        )

    async def _browser_control(self, action: str) -> SessionRecord:
        if github_settings(self.runtime).proxy_source == "spinneret":
            # The public provider allocates finite leases. Browser records stay local.
            self.runtime.require_idle_browser(self.session)
            lifecycle = self.runtime.session_lifecycle or DefaultSessionLifecycle(self.runtime)
            async with self.runtime.run_logger.operation(
                "github", "session." + action, self.session.name
            ):
                record = await lifecycle.control(action, self.session)
        else:
            record = await self.runtime.session_control(action, self.session)
        if not isinstance(record, SessionRecord):
            raise fail("CAPABILITY_UNSUPPORTED", "Selected lifecycle returned unsupported status.")
        return record

    async def browser_status(self) -> BrowserStatusResult:
        record = await self._browser_control("status")
        instance = record.instance
        return BrowserStatusResult(
            self.session.name,
            instance.endpoint if instance else None,
            record.liveness,
            instance.ownership if instance else None,
        )

    async def browser_close(self) -> BrowserCloseResult:
        assignments = FileProxyAssignments(self.runtime)
        async with assignments.session_guard(self.session):
            record = await self._browser_control("close")
            if record.instance is None:
                await assignments.release(self.session)
            return BrowserCloseResult(self.session.name, record.liveness, record.instance is None)
