import asyncio
import logging
import re
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from website_cli import SecretValue, StepTimeoutError, SuppliedAccount
from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..auth.totp import fresh_code
from ..errors import fail
from ..models import LoginResult
from ..site import Page

if TYPE_CHECKING:
    from ..api import GitHubClient


logger = logging.getLogger(__name__)


def secret(account: SuppliedAccount | None, name: str, client: "GitHubClient") -> str | None:
    if account is None:
        return None
    item = account.resolve(client.runtime.environment).secrets.get(name)
    return item.value if isinstance(item, SecretValue) else None


def check_identity(state: dict[str, object], username: str, *, required: bool = False) -> bool:
    login = str(state.get("login") or "")
    if login and login.casefold() != username.casefold():
        raise fail("ACCOUNT_MISMATCH", "The visible GitHub account differs from the selection.")
    if required and not login:
        raise fail("AUTH_REQUIRED", "GitHub identity could not be confirmed.")
    return bool(login)


def needs_email_verification(state: dict[str, object]) -> bool:
    return any(state.get(key) for key in ("device", "address", "emailPrompt"))


async def wait_for_email_verification(
    page: Page, client: "GitHubClient", state: dict[str, object]
) -> None:
    if client.options.headless:
        raise fail("INTERACTION_REQUIRED", "Use a visible browser to complete email verification.")
    send_label = state.get("emailSend")
    if isinstance(send_label, str) and send_label:
        await page.click(r'button "' + re.escape(send_label) + '"', optional=True)
    logger.warning("Complete email verification in the browser. Waiting for GitHub to confirm it.")
    steps.event("step.waiting", reason="email_verification")

    def finished(current: dict[str, object]) -> bool:
        signed_in = check_identity(current, client.username)
        next_step = any(current.get(key) for key in ("password", "totp", "blocked", "twofaReminder"))
        return not needs_email_verification(current) and (signed_in or next_step)

    try:
        await page.wait(finished, timeout=client.options.verification_timeout)
    except (StepTimeoutError, TimeoutError):
        raise fail(
            "VERIFICATION_TIMEOUT", "Email verification did not complete before the timeout."
        ) from None


async def _wait_for_totp(page: Page, username: str, *, navigating: bool) -> None:
    def resolved(state: dict[str, object]) -> bool:
        check_identity(state, username)
        return not state.get("totp") or bool(state.get("invalidCode"))

    if not navigating:
        await page.wait(resolved)
        return
    # The new document's execution context may take several polls to appear.
    async with asyncio.timeout(page.timeout):
        while True:
            await asyncio.sleep(0.2)
            try:
                await page.wait(resolved)
                return
            except OperationError:
                raise
            except Exception:
                continue


@logged_step("challenges", section=True)
async def challenges(
    page: Page, account: SuppliedAccount | None, client: "GitHubClient", requested_at: datetime
) -> str:
    method = "session"
    password_used = False
    totp_attempts = 0
    email_used = False
    for _ in range(12):
        state = await page.state()
        check_identity(state, client.username)
        steps.event("authentication.observed", state=state, totp_attempts=totp_attempts)
        if state.get("captcha") and not state.get("hardBlocked") and state.get("blocked"):
            try:
                state = await page.wait(
                    lambda s: not s.get("blocked"), timeout=min(5, page.timeout)
                )
            except (StepTimeoutError, TimeoutError):
                pass
        if state.get("blocked"):
            steps.event("step.waiting", reason="manual_interaction", browser_retained=True)
            raise fail(
                "INTERACTION_REQUIRED", "Complete the security challenge in the retained browser."
            )
        if state.get("invalidPassword"):
            raise fail(
                "AUTH_REQUIRED", "GitHub rejected the supplied login; no password retry was made."
            )
        if state.get("twofaReminder"):
            await page.click(r'button "skip 2FA verification"')
            await page.wait(lambda s: not s.get("twofaReminder"))
            continue
        if state.get("totp"):
            seed = secret(account, "totp", client)
            if not seed or totp_attempts >= 2:
                raise fail(
                    "INTERACTION_REQUIRED", "Complete authenticator verification in the browser."
                )
            if totp_attempts:
                await asyncio.sleep(30 - time.time() % 30 + 0.05)
            code = await fresh_code(seed)
            await page.fill(
                r'(textbox|spinbutton).*"(Authentication code|Enter the verification code|6.digit.*|Code|One.time.*)"',
                code,
            )
            # GitHub can auto-submit as the sixth digit is typed.
            try:
                after_fill = await page.state()
            except OperationError:
                raise
            except Exception:
                # Navigation can destroy the JavaScript context between filling
                # the code and reading the form. Reconcile by waiting below.
                after_fill = None
            if after_fill is not None:
                check_identity(after_fill, client.username)
                if after_fill.get("totp"):
                    await page.click(r'button "(Verify|Continue|Confirm|Verify code)"', optional=True)
            totp_attempts += 1
            method = "totp"
            try:
                await _wait_for_totp(page, client.username, navigating=after_fill is None)
            except (StepTimeoutError, TimeoutError):
                raise fail(
                    "INTERACTION_REQUIRED", "Authenticator outcome is unclear; inspect the browser."
                ) from None
            continue
        if needs_email_verification(state):
            if email_used:
                raise fail(
                    "INTERACTION_REQUIRED",
                    "Email verification did not complete; inspect the browser.",
                )
            verifier = client.verifier
            if verifier is None or not (state.get("device") or state.get("address")):
                await wait_for_email_verification(page, client, state)
                email_used = True
                method = "email"
                continue
            from ..mail.base import EmailChallenge, validate_link

            recipient = secret(account, "email", client)
            if not recipient:
                raise fail(
                    "INTERACTION_REQUIRED",
                    "Email verification requires the expected account email.",
                )
            challenge = EmailChallenge(
                "device" if state.get("device") else "address",
                recipient,
                client.username,
                requested_at,
            )
            deadline = asyncio.get_running_loop().time() + client.options.verification_timeout
            value = await verifier.verify(
                challenge, deadline=deadline, poll_interval=client.options.poll_interval
            )
            if challenge.kind == "device":
                await page.fill(
                    r'(textbox|spinbutton).*"(Verification code|Device.*code|Code)"', value.value
                )
                if (await page.state()).get("device"):
                    await page.click(
                        r'button "(Verify|Continue|Confirm|Verify device)"', optional=True
                    )
                await page.wait(lambda s: not s.get("device"))
            else:
                path = validate_link(value.value, challenge)
                await page.navigate(path)
                await page.wait(lambda s: not s.get("address"))
            email_used = True
            method = "email"
            continue
        if state.get("password"):
            if password_used:
                raise fail(
                    "INTERACTION_REQUIRED",
                    "Password confirmation did not complete; inspect the browser.",
                )
            password = secret(account, "password", client)
            if not password:
                raise fail("AUTH_REQUIRED", "Login requires credentials from --account-file.")
            snapshot = await page.snapshot()
            if page.reference(
                snapshot, r'textbox "(Username or email address|Username|Email address)"'
            ):
                await page.fill(
                    r'textbox "(Username or email address|Username|Email address)"', client.username
                )
            await page.fill(r'textbox "(Password|Confirm password)"', password)
            old_url = str(state.get("url", ""))
            await page.click(r'button "(Sign in|Confirm|Confirm password|Verify|Continue)"')
            password_used = True
            method = "password"

            def password_changed(s: dict[str, object], old_url: str = old_url) -> bool:
                return (
                    str(s.get("url")) != old_url
                    or not s.get("password")
                    or bool(s.get("invalidPassword"))
                )

            try:
                await page.wait(password_changed)
            except (StepTimeoutError, TimeoutError):
                raise fail(
                    "INTERACTION_REQUIRED",
                    "Login outcome is unclear; inspect the retained browser.",
                ) from None
            continue
        if check_identity(state, client.username):
            return method
        raise fail(
            "INTERACTION_REQUIRED",
            "Unrecognized authentication page; inspect the retained browser.",
        )
    raise fail("INTERACTION_REQUIRED", "Authentication needs manual completion.")


@logged_step("authenticate", section=True)
async def authenticate(
    page: Page, account: SuppliedAccount | None, client: "GitHubClient"
) -> LoginResult:
    current_origin = await page.evaluate("location.origin")
    if current_origin == page.origin:
        state = await page.state()
        check_identity(state, client.username)
        if needs_email_verification(state) or any(
            state.get(key) for key in ("totp", "sudo", "twofaReminder")
        ):
            method = await challenges(page, account, client, datetime.now(UTC))
            check_identity(await page.state(), client.username, required=True)
            return LoginResult(client.username, method)
    await page.navigate("/")
    state = await page.state()
    signed_in = check_identity(state, client.username)
    email_required = needs_email_verification(state)
    if signed_in and not (email_required or state.get("sudo")):
        return LoginResult(client.username, "session")
    if not email_required:
        await page.navigate("/login")
    requested_at = datetime.now(UTC)
    method = await challenges(page, account, client, requested_at)
    check_identity(await page.state(), client.username, required=True)
    return LoginResult(client.username, method)


@logged_step("confirm_access", section=True)
async def protected(page: Page, client: "GitHubClient") -> None:
    await challenges(page, client.account, client, datetime.now(UTC))
    check_identity(await page.state(), client.username, required=True)
