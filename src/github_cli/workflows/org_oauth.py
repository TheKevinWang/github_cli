"""Manage an organization's policy for member-authorized OAuth applications."""

import json
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from website_cli.run_logging import logged_step

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected
from .org_policies import _inspect
from .org_settings import _open
from .settings_save import submit_once

if TYPE_CHECKING:
    from ..api import GitHubClient


POLICY = r"""(org => {
  const visible = e => !!e.getClientRects().length;
  const label = e => (e.getAttribute('aria-label') || e.innerText || '').trim();
  const headings = [...document.querySelectorAll('h1,h2,h3')].filter(visible);
  if (!headings.some(h => /^Third-party application access policy$/i.test(label(h)))) return null;
  const controls = [...document.querySelectorAll('summary,button,a[href]')].filter(visible)
    .filter(e => /^(Remove restrictions|Set\s?up application access restrictions)$/i.test(label(e)));
  if (controls.length !== 1) return null;
  const control = controls[0];
  const url = control.tagName === 'A' ? new URL(control.href) : null;
  if (url && (url.origin !== location.origin ||
      !['/organizations/'+org+'/', '/orgs/'+org+'/'].some(p=>url.pathname.startsWith(p)))) return null;
  return {restricted:/^Remove restrictions$/i.test(label(control)), opener:label(control),
          destination:url?.pathname || location.pathname};
})"""

CONFIRM = r"""(target => {
  const forms = [...document.forms].filter(f => f.method === 'post' && f.getClientRects().length &&
    new URL(f.action).origin === location.origin && new URL(f.action).pathname === target.path);
  const buttons = forms.flatMap(f => [...f.querySelectorAll('button[type=submit],input[type=submit]')])
    .filter(b=> !b.disabled && b.getClientRects().length &&
      (b.innerText || b.value || '').trim().toLowerCase() === target.label.toLowerCase());
  return buttons.length === 1;
})"""


@logged_step("organization_oauth_restrictions", section=True)
async def org_oauth_restrictions(
    page: Page, client: "GitHubClient", *, org: str, enabled: bool | None = None
) -> ProfileResult:
    identity = await _open(page, client, org)
    path = f"/organizations/{org}/settings/oauth_application_policy"
    inspect = POLICY + "(" + json.dumps(org) + ")"
    await page.navigate(path)
    before = await _inspect(page, client, path, inspect)

    def result(restricted: bool, changed: bool) -> ProfileResult:
        return ProfileResult(
            "org.oauth-restrictions",
            changed,
            {"namespace": org, "id": identity.id, "enabled": restricted},
        )

    if enabled is None or before["restricted"] == enabled:
        return result(before["restricted"], False)
    await page.click(r'(?:button|link) "' + re.escape(before["opener"]) + '"')
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path != before["destination"]:
        raise fail("UI_CHANGED", "The OAuth access confirmation opened on an unexpected page.")
    label = (
        "Restrict third-party application access"
        if enabled
        else "Yes, remove application restrictions"
    )
    target = {"path": f"/orgs/{org}/application_access", "label": label}
    if not await page.evaluate(CONFIRM + "(" + json.dumps(target) + ")"):
        raise fail("UI_CHANGED", "GitHub did not confirm the requested organization access policy.")
    await submit_once(page, lambda: page.click('button "' + re.escape(label) + '"'))
    try:
        await page.navigate(path)
        await protected(page, client)
        after = await _inspect(page, client, path, inspect)
        if after["restricted"] == enabled:
            return result(enabled, True)
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "Re-read the organization's OAuth access policy before retrying.",
        unknown=True,
    )
