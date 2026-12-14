"""GitHub route policy over the selected shared engine and repository."""

from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import cast

from website_cli.browser.dom import proxy_parts
from website_cli.browser.engine import (
    BrowserPolicyProvider,
    BrowserSessionPolicy,
    DefaultBrowserSessionEngine,
    owned_process_exited,
)
from website_cli.config import Settings, resolve_settings
from website_cli.processes import ProcessIdentity, verify_process_receipt
from website_cli.runtime import ExecutionRuntime, OperationContext
from website_cli.sessions.browser_repository import BrowserSessionRepository
from website_cli.sessions.coordination import canonical_profile
from website_cli.sessions.models import BrowserInstance, SessionKey
from website_cli.sessions.store import SessionRecord

from .errors import fail
from .proxy_file import proxy_endpoint_fingerprint

PUBLIC_BACKENDS = {"chrome": "zendriver", "camoufox": "camoufox"}


def normalize_proxy(value: str) -> str:
    proxy, username, password = proxy_parts(value)
    if username is not None or password is not None:
        raise fail("ROUTE_UNVERIFIED", "Use a proxy URL without credentials for GitHub.")
    return proxy


async def selected_record(runtime: ExecutionRuntime, key: SessionKey) -> SessionRecord | None:
    engine = runtime.browser_engine
    if engine is None and runtime.browser_manager is None:
        engine = runtime.get_browser_engine()
    repository = getattr(engine, "repository", None)
    if repository is None:
        return None
    value = await repository.load(key)
    if not isinstance(value, SessionRecord):
        raise fail(
            "CAPABILITY_UNSUPPORTED", "Selected repository lacks a compatible browser record."
        )
    return value


async def verify_context_route(context: OperationContext, runtime: ExecutionRuntime) -> None:
    proxy = context.assignment.proxy.value if context.assignment.proxy else None
    record = await selected_record(runtime, context.session)
    if record is not None:
        if context.browser is None or record.instance != context.browser.instance:
            raise fail(
                "ROUTE_UNVERIFIED", "Selected handle differs from its verified saved browser."
            )
        require_saved_route(
            record, context.browser_debug.cdp, proxy=proxy,
            inherit_host=context.settings.route_intent == "inherit", active=context.browser.instance,
        )
        return
    # Custom managers keep their own authority, but must explicitly attest route evidence.
    verify = getattr(runtime.browser_manager, "verify_github_route", None)
    if not callable(verify) or not await verify(context, proxy):
        raise fail(
            "CAPABILITY_UNSUPPORTED", "Selected manager cannot verify the GitHub browser route."
        )


def require_saved_route(
    record: SessionRecord,
    endpoint: str | None = None,
    *,
    proxy: str | None = None,
    inherit_host: bool = True,
    match_route: bool = True,
    active: BrowserInstance | None = None,
) -> bool:
    """Verify the saved binding and return whether the launch inherited host routing."""
    instance = record.instance
    saved = record.settings.get("browser_binding")
    binding = saved if isinstance(saved, dict) else {}
    inherited = binding.get("inherits_host_route") is True
    saved_fingerprint = binding.get("route_fingerprint")
    if inherited:
        recorded_route = saved_fingerprint is None and binding.get("route_verified") is False
    else:
        recorded_route = binding.get("route_verified") is True
    fingerprint = sha256(proxy.encode()).hexdigest() if proxy else None
    matches = saved_fingerprint == fingerprint and (proxy is not None or inherited == inherit_host)
    if (
        instance is None
        or not recorded_route
        or saved_fingerprint != record.settings.get("route_fingerprint")
        or (match_route and endpoint is None and not matches)
        or instance.profile is None
        or binding.get("profile") != canonical_profile(instance.profile)
        or instance.kind not in PUBLIC_BACKENDS
        or binding.get("kind") != instance.kind
        or binding.get("backend") != PUBLIC_BACKENDS[instance.kind]
        or instance.ownership != "managed"
        or (endpoint is not None and instance.endpoint != endpoint)
    ):
        raise fail("ROUTE_UNVERIFIED", "Browser lacks a verified saved GitHub route binding.")
    if instance.kind == "camoufox":
        if active != instance or endpoint is not None or instance.endpoint is not None:
            raise fail("ROUTE_UNVERIFIED", "Camoufox needs its current operation-owned browser.")
        return inherited
    if instance.pid is None or not instance.start_identity:
        raise fail("ROUTE_UNVERIFIED", "Chrome lacks a verified process receipt.")
    try:
        verify_process_receipt(ProcessIdentity(instance.id, instance.pid, instance.start_identity))
    except Exception:
        raise fail("ROUTE_UNVERIFIED", "Saved browser process receipt no longer matches.") from None
    return inherited


class GitHubBrowserPolicy:
    def __init__(
        self,
        selected: BrowserPolicyProvider,
        runtime: ExecutionRuntime,
        repository: BrowserSessionRepository,
    ) -> None:
        self.selected, self.runtime = selected, runtime
        self.repository = repository

    def checked(
        self,
        policy: BrowserSessionPolicy,
        record: SessionRecord,
        *,
        operation: bool,
    ) -> BrowserSessionPolicy:
        options = policy.options
        if PUBLIC_BACKENDS.get(options.kind) != policy.backend:
            raise fail(
                "CAPABILITY_UNSUPPORTED", "Select a supported public GitHub browser backend."
            )
        endpoint = self.runtime.browser_debug.cdp if operation else None
        if record.instance is not None or endpoint is not None:
            require_saved_route(
                record, endpoint, proxy=options.proxy,
                inherit_host=options.route_intent == "inherit", match_route=operation,
            )
        if endpoint is not None:
            return replace(
                policy,
                lifetime="session",
                options=replace(options, proxy=None, route_intent="inherit"),
            )
        return replace(
            policy,
            lifetime="operation" if options.kind == "camoufox" else "session",
            options=replace(options, route_intent="proxy") if options.proxy else options,
        )

    async def for_operation(
        self, context: OperationContext, record: SessionRecord
    ) -> BrowserSessionPolicy:
        policy = await self.selected.for_operation(context, record)
        if context.settings.proxy_source == "spinneret":
            if record.instance is not None:
                raise fail(
                    "REBIND_REQUIRED", "Close the saved browser before using a Spinneret lease."
                )
            assignment = context.assignment
            if (
                assignment.proxy is None
                or not assignment.lease_groups
                or policy.options.proxy != assignment.proxy.value
            ):
                raise fail("ROUTE_UNVERIFIED", "Spinneret did not assign a leased browser proxy.")
            policy = self.checked(policy, record, operation=True)
            endpoint = proxy_endpoint_fingerprint(normalize_proxy(assignment.proxy.value))
            profile = policy.options.profile or self.repository.owned_profile_root(context.session)
            keys = (
                *policy.coordination_keys,
                "profile:" + canonical_profile(profile),
                "github-leased-proxy:" + endpoint,
            )
            return replace(policy, lifetime="operation", coordination_keys=keys)
        return self.checked(policy, record, operation=True)

    async def for_session(self, key: SessionKey, record: SessionRecord) -> BrowserSessionPolicy:
        policy = await self.selected.for_session(key, record)
        if record.instance is not None and await owned_process_exited(record.instance):
            # Closed browsers have no live route to verify. The engine rechecks
            # absence under its physical lock before discarding the binding.
            return policy
        return self.checked(policy, record, operation=False)


def github_settings(runtime: ExecutionRuntime) -> Settings:
    return resolve_settings(
        runtime.configuration,
        "github",
        explicit=runtime.explicit_settings,
        environment=runtime.environment,
    )


def validate_sources(runtime: ExecutionRuntime, *, proxy_file: bool) -> Settings:
    settings = github_settings(runtime)
    if (
        settings.account_source != "supplied"
        or settings.proxy_source not in {"supplied", "spinneret"}
        or runtime.host_local
    ):
        raise fail(
            "CAPABILITY_UNSUPPORTED",
            "GitHub requires supplied accounts and a supported proxy source.",
        )
    if PUBLIC_BACKENDS.get(settings.browser_kind) != settings.browser_backend:
        raise fail("CAPABILITY_UNSUPPORTED", "Select a supported public GitHub browser backend.")
    if settings.browser_kind == "camoufox" and runtime.browser_debug.capabilities:
        raise fail("CAPABILITY_UNSUPPORTED", "Camoufox login uses an operation-owned browser.")
    if proxy_file or settings.proxy_source == "spinneret":
        if settings.proxy is not None or settings.route_intent == "direct":
            raise fail(
                "INVALID_INPUT",
                "The selected proxy source conflicts with an explicit browser route.",
            )
        if proxy_file and settings.proxy_source != "supplied":
            raise fail("INVALID_INPUT", "Choose either --proxy-file or Spinneret.")
    elif settings.proxy is not None:
        normalize_proxy(settings.proxy)
        if settings.route_intent == "direct":
            raise fail("ROUTE_UNVERIFIED", "The supplied proxy conflicts with a direct route.")
    return settings


def configure_owned(
    runtime: ExecutionRuntime, *, headless: bool, timeout: float = 600, proxy_file: bool = False
) -> None:
    """Configure the session lifetime for a product-owned runtime."""
    settings = validate_sources(runtime, proxy_file=proxy_file)
    if runtime.artifacts.policy.trace is not None:
        raise fail("CAPABILITY_UNSUPPORTED", "Use --log-dir for named browser action diagnostics.")
    if runtime.browser_debug.cdp and (settings.proxy or settings.route_intent == "direct"):
        raise fail("ROUTE_UNVERIFIED", "CDP must inherit the saved browser route.")
    runtime.explicit_settings.update(headless=headless, timeout=timeout)
    install_browser_policy(runtime)


def install_browser_policy(runtime: ExecutionRuntime) -> None:
    engine = runtime.get_browser_engine()
    if isinstance(engine, DefaultBrowserSessionEngine) and not isinstance(
        engine.policy_provider, GitHubBrowserPolicy
    ):
        engine.policy_provider = GitHubBrowserPolicy(
            engine.policy_provider, runtime, engine.repository
        )


def validate_runtime(runtime: ExecutionRuntime, *, proxy_file: bool = False) -> Settings:
    settings = validate_sources(runtime, proxy_file=proxy_file)
    if settings.proxy_source == "spinneret" and (
        settings.resource_lifetime != "operation"
        or runtime.browser_debug.capabilities
        or not runtime.enforce_deadline
    ):
        raise fail(
            "CAPABILITY_UNSUPPORTED",
            "Public Spinneret leases require an operation-owned browser and deadline.",
        )
    if runtime.browser_debug.cdp:
        if settings.proxy is not None or settings.route_intent != "inherit":
            raise fail("ROUTE_UNVERIFIED", "CDP must inherit the verified saved browser route.")
    if runtime.artifacts.policy.trace is not None:
        if runtime.trace_factory is None or not getattr(
            runtime.trace_factory, "redacted_trace", False
        ):
            raise fail("CAPABILITY_UNSUPPORTED", "Sensitive operations require redacted tracing.")
    return settings


def private_trace(context: OperationContext, path: Path) -> AbstractAsyncContextManager[None]:
    try:
        from website_cli.browser.models import TracePrivacyOptions
        from website_cli.browser.protocol import RedactedTraceBrowserHandle
    except ImportError:
        raise fail(
            "CAPABILITY_UNSUPPORTED", "Selected core lacks redacted trace negotiation."
        ) from None

    handle = context.browser
    method = getattr(handle, "with_redacted_trace", None)
    if not callable(method):
        raise fail("CAPABILITY_UNSUPPORTED", "Selected browser lacks redacted tracing.")
    return cast(RedactedTraceBrowserHandle, handle).with_redacted_trace(
        str(path), output_dir=path.parent, privacy=TracePrivacyOptions()
    )


private_trace.redacted_trace = True  # type: ignore[attr-defined]
