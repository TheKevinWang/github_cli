"""Choose existing addresses from GitHub's autosubmitting email settings."""

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


PATH = "/settings/emails"
EMAIL_SELECT = """({kind, actor, wanted}) => {
  if (!['primary', 'backup'].includes(kind) || location.pathname !== '/settings/emails' ||
      document.querySelector('meta[name=user-login]')?.content.toLowerCase() !== actor.toLowerCase()) return null;
  const select = document.getElementById(kind + '_email_select');
  const form = select?.form;
  if (!select?.getClientRects().length || select.disabled || form?.method !== 'post' ||
      form.action.toLowerCase() !== (location.origin + '/users/' + actor + '/emails/' + kind).toLowerCase() ||
      form.dataset.autosubmit !== 'true') return null;
  const options = [...select.options].filter(o => !o.disabled && !o.hidden);
  if (wanted !== null) {
    const matches = options.filter(o => o.label === wanted);
    if (matches.length !== 1) return null;
    // Each change submits immediately. Select the exact option in one change
    // event so navigation cannot save an intermediate email address.
    select.value = matches[0].value;
    select.dispatchEvent(new Event('change', {bubbles: true}));
    return true;
  }
  return {selected: select.selectedOptions[0]?.label, choices: options.map(o => o.label)};
}"""


async def email_choice(
    page: Page, client: "GitHubClient", kind: str, value: str | None
) -> ProfileResult:
    async def control(wanted: str | None) -> Any:
        data = {"kind": kind, "actor": client.username, "wanted": wanted}
        return await page.evaluate("(" + EMAIL_SELECT + ")(" + json.dumps(data) + ")")

    async def read() -> dict[str, Any]:
        await page.navigate(PATH)
        await protected(page, client)
        state = await page.state()
        check_identity(state, client.username, required=True)
        if urlsplit(state["url"]).path != PATH:
            raise fail("UI_CHANGED", "GitHub did not display personal email settings.")
        fields = await control(None)
        if not isinstance(fields, dict) or fields.get("selected") not in fields.get("choices", []):
            raise fail("UI_CHANGED", "The email setting or its selected option is unavailable.")
        return fields

    fields = await read()
    operation = kind + "-email"
    if value is None or fields["selected"] == value:
        return ProfileResult(operation, False, fields)
    if fields["choices"].count(value) != 1:
        raise fail("INVALID_INPUT", "Select an existing choice shown by this email setting.")
    await submit_once(page, lambda: control(value))
    saved = await read()
    if saved["selected"] != value:
        raise fail(
            "OUTCOME_UNKNOWN", "Read the email setting before repeating the change.", unknown=True
        )
    return ProfileResult(operation, True, saved)


async def primary_email(
    page: Page, client: "GitHubClient", *, value: str | None = None
) -> ProfileResult:
    return await email_choice(page, client, "primary", value)


async def backup_email(
    page: Page, client: "GitHubClient", *, value: str | None = None
) -> ProfileResult:
    return await email_choice(page, client, "backup", value)
