"""Read-only classification and fresh snapshot actions for GitHub's visible UI."""

import asyncio
import re
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlsplit

from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.browser.protocol import BrowserHandle
from website_cli.run_logging import logged_step, steps

from .errors import fail

ORIGIN = "https://github.com"

# Read-only DOM inspection. Never submits a request or changes a control.
STATE = r"""(() => {
 const text = document.body?.innerText || '';
 const meta = document.querySelector('meta[name="user-login"]');
 const login = meta?.content || '';
 const address = /verify your email address|verify email address/i.test(text);
 const headings = [...document.querySelectorAll('h1,h2')].map(e => e.innerText || '').join('\n');
 const emailPrompt = /^(?:email verification|verify (?:this|your) device|device verification|check your email|verify your email|confirm your email address)[.!]?$/im.test(headings);
 const sendLabels = address || emailPrompt ? [...document.querySelectorAll('button,input[type="submit"]')]
   .filter(control => !control.disabled && control.getClientRects().length && getComputedStyle(control).visibility === 'visible')
   .map(control => (control.getAttribute('aria-label') || control.innerText || control.value || '').trim())
   .filter(label => /^(?:send (?:a |an |the )?(?:verification )?email|send (?:email verification code|(?:verification )?code (?:by|via) email)|email me (?:a |the )?(?:verification )?code)$/i.test(label))
   : [];
 return {url: location.href, login,
 password: !!document.querySelector('input[type="password"]'),
 totp: !!document.querySelector('input[name="app_otp"],input#app_totp'),
 device: !!document.querySelector('input[name="otp"],input#otp') && /device|verification|verify/i.test(text),
 sudo: /confirm access|sudo mode/i.test(text),
 address, emailPrompt, emailSend: sendLabels.length === 1 ? sendLabels[0] : '',
 twofaReminder: /Verify your two-factor authentication \(2FA\) settings/.test(text) && /skip 2FA verification/.test(text),
 hardBlocked: /verify you are human|account suspended|single sign.on is required/i.test(text) ||
 /two-factor\/(security-key|webauthn)|\/sessions\/sso/.test(location.pathname),
 captcha: [...document.querySelectorAll('iframe[src*="captcha"]')].some(e => e.getClientRects().length),
 blocked: /verify you are human|account suspended|single sign.on is required/i.test(text) ||
 ([...document.querySelectorAll('iframe[src*="captcha"]')].some(e => e.getClientRects().length) &&
 ![...document.querySelectorAll('img[alt="Account has been verified. Please continue."]')].some(e => e.getClientRects().length)) ||
 /two-factor\/(security-key|webauthn)|\/sessions\/sso/.test(location.pathname),
 invalidCode: /incorrect|invalid|expired/i.test(text) && /code/i.test(text),
 conflict: /already taken|not available|unavailable|already exists/i.test(text),
 invalidPassword: /incorrect username or password/i.test(text),
 orgCreated: /organization|organisation/i.test(text) && /dashboard|overview|repositories|invite members/i.test(text)
 }; })()"""


class Page:
    def __init__(
        self, browser: BrowserHandle, timeout: float = 30, *, origin: str = ORIGIN
    ) -> None:
        self.browser, self.timeout, self.origin = browser, timeout, origin

    def enable_feature_actions(self) -> None:
        """Use Chrome's accessibility tree for authenticated settings operations."""
        from importlib import import_module

        try:
            chrome_handle = import_module("website_cli_zendriver").ZendriverHandle
        except ImportError:
            return
        if isinstance(self.browser, chrome_handle):
            from .chrome_actions import ChromeFeatureActions

            self.browser = cast(BrowserHandle, ChromeFeatureActions(self.browser))

    async def evaluate(self, expression: str) -> Any:
        async with asyncio.timeout(self.timeout):
            capabilities = getattr(self.browser, "capabilities", ())
            if (
                "main_world_evaluation" in capabilities
                and "isolated_evaluation" not in capabilities
            ):
                return await self.browser.evaluate_json(expression, world="main")
            return await self.browser.evaluate_json(expression)

    async def state(self) -> dict[str, Any]:
        result = await self.evaluate(STATE)
        if not isinstance(result, dict):
            raise fail("UI_CHANGED", "Cannot classify the current GitHub page.")
        url = urlsplit(str(result.get("url", "")))
        expected = urlsplit(self.origin)
        if url.scheme != expected.scheme or url.netloc != expected.netloc:
            raise fail("INTERACTION_REQUIRED", "Unexpected origin; inspect the retained browser.")
        if result.get("captcha") and not result.get("hardBlocked"):
            # The verification widget can render its success image in an iframe.
            # Read its visible accessibility state; never interact with a CAPTCHA.
            snapshot = await self.snapshot()
            if 'img "Account has been verified. Please continue."' in snapshot.text:
                result["blocked"] = False
        return result

    @logged_step("navigate", include=("path",), timeout=lambda self, path: self.timeout)
    async def navigate(self, path: str) -> None:
        if not path.startswith("/") or path.startswith("//"):
            raise fail("INVALID_INPUT", "Invalid site navigation.")
        await self.browser.navigate(self.origin + path)

    async def snapshot(self) -> BrowserSnapshot:
        async with asyncio.timeout(self.timeout):
            return await self.browser.snapshot()

    @staticmethod
    def reference(snapshot: BrowserSnapshot, pattern: str) -> SnapshotReference | None:
        matches = []
        for line in snapshot.text.splitlines():
            if re.search(pattern, line, re.I):
                for reference in snapshot.references:
                    if re.search(r"\b" + re.escape(reference.ref) + r"\b", line):
                        matches.append(reference)
        unique = list(dict.fromkeys(matches))
        steps.observe(target=pattern, matches=len(unique), expected="one matching control")
        if len(unique) > 1:
            raise fail("UI_CHANGED", "The requested control is ambiguous; inspect the browser.")
        return unique[0] if unique else None

    @logged_step(
        "click", include=("pattern", "optional"), capture=lambda self, *a, **k: self.snapshot(),
        timeout=lambda self, *a, **k: self.timeout,
    )
    async def click(self, pattern: str, *, optional: bool = False) -> bool:
        snapshot = await self.snapshot()
        reference = self.reference(snapshot, pattern)
        if reference is None:
            if optional:
                steps.skip("Optional control is absent")
                return False
            raise fail("UI_CHANGED", "Required website control was not found.")
        await self.browser.click(reference)
        return True

    @logged_step(
        "fill", include=("pattern",), capture=lambda self, *a, **k: self.snapshot(),
        timeout=lambda self, *a, **k: self.timeout,
    )
    async def fill(self, pattern: str, value: str) -> None:
        snapshot = await self.snapshot()
        reference = self.reference(snapshot, pattern)
        if reference is None:
            raise fail("UI_CHANGED", "Required input was not found.")
        await self.browser.fill(reference, value)

    @logged_step(
        "wait_for_state", timeout=lambda self, condition, *, timeout=None: timeout or self.timeout
    )
    async def wait(
        self, condition: Callable[[dict[str, Any]], bool], *, timeout: float | None = None
    ) -> dict[str, Any]:
        polls = 0
        while True:
            state = await self.state()
            polls += 1
            steps.observe(polls=polls, observed=state)
            if polls == 1 or polls % 10 == 0:
                steps.event("step.waiting", polls=polls, observed=state)
            if condition(state):
                return state
            await asyncio.sleep(0.3)

    @logged_step("press", include=("key",), timeout=lambda self, key: self.timeout)
    async def press(self, key: str) -> None:
        method = getattr(self.browser, "press_key", None)
        if not callable(method):
            raise fail("CAPABILITY_UNSUPPORTED", "Selected browser lacks keyboard support.")
        await method(key)
