"""Personal profile fields and contribution preferences on the settings page."""

import asyncio
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


SETTINGS = "/settings/profile"
EDIT = ("pronouns", "timezone", "show_local_time")
VISIBILITY = ("private", "private_contributions", "achievements")

# Only return the profile controls we need. The settings page also contains
# contact details and hidden form tokens.
CONTROLS = r"""(() => {
  const name = e => (e.getAttribute('aria-label') ||
    [...(e.labels || [])].map(l => l.innerText).join(' ') ||
    e.placeholder || '').replace(/\s+/g, ' ').trim();
  const describe = id => {
    const e = document.getElementById(id);
    if (!e) return null;
    const result = {label: name(e), disabled: e.disabled, visible: !!e.getClientRects().length,
      value: e.type === 'checkbox' ? e.checked : e.value};
    if (e.tagName === 'SELECT') {
      result.choices = [...e.options].filter(o => !o.matches(':disabled'))
        .map(o => ({value: o.value, label: o.label.trim()}));
    }
    if (e.type === 'text') result.maxLength = e.maxLength;
    const action = e.form && new URL(e.form.action);
    result.form = action?.origin === location.origin ? action.pathname : '';
    const buttons = [...document.querySelectorAll('button, input[type="submit"]')].filter(b =>
      b.type === 'submit' && b.getClientRects().length);
    const submit = buttons.filter(b => b.form === e.form);
    if (submit.length === 1) {
      const text = b => (b.innerText || b.value).trim();
      result.submit = text(submit[0]);
      const same = buttons.filter(b => text(b) === result.submit);
      result.index = same.indexOf(submit[0]);
      result.count = same.length;
    }
    return result;
  };
  return {
    pronouns: describe('user_profile_pronouns_select'),
    custom: describe('user_profile_pronouns'),
    timezone: describe('user_profile_local_time_zone_name'),
    show_local_time: describe('user_profile_display_local_time_zone'),
    private: describe('user_private'),
    private_contributions: describe('user_show_private_contribution_count'),
    achievements: describe('user_achievements_enabled')
  };
})()"""

SAVE_MARKER = """(() => ({
  document: performance.timeOrigin,
  notice: [...document.querySelectorAll('.flash, [role="alert"]')]
    .some(e => e.getClientRects().length && /updated|saved/i.test(e.innerText))
}))()"""


async def _identity(page: Page, client: "GitHubClient") -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(str(state["url"])).path.rstrip("/") != SETTINGS:
        raise fail("UI_CHANGED", "GitHub did not open the personal profile settings.")


async def _open(page: Page, client: "GitHubClient") -> None:
    await page.navigate(SETTINGS)
    await protected(page, client)
    await _identity(page, client)


async def _controls(page: Page, fields: tuple[str, ...]) -> dict[str, Any]:
    data = await page.evaluate(CONTROLS)
    if not isinstance(data, dict) or any(not isinstance(data.get(k), dict) for k in fields):
        raise fail("UI_CHANGED", "GitHub's profile settings controls could not be identified.")
    return data


def _values(data: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    values = {key: data[key]["value"] for key in fields}
    custom = data.get("custom")
    if "pronouns" in fields and custom and custom["visible"]:
        values["pronouns"] = custom["value"]
    return values


def _pattern(role: str, row: dict[str, Any]) -> str:
    label = row["label"]
    if not isinstance(label, str) or not label:
        raise fail("UI_CHANGED", "The profile control has no accessible label.")
    return role + ' "' + re.escape(label) + '"'


def _editable(row: dict[str, Any]) -> None:
    if row["disabled"] or not row["visible"]:
        raise fail("INVALID_INPUT", "GitHub has disabled or hidden the requested profile control.")


async def _select(page: Page, row: dict[str, Any], value: str) -> None:
    available = [o["value"] for o in row["choices"]]
    if available.count(value) != 1:
        raise fail("INVALID_INPUT", "The requested choice is unavailable on GitHub.")
    if row["value"] == value:
        return
    _editable(row)
    await page.click(_pattern("combobox", row))
    # Use the closest known position in the select. The time-zone list can
    # contain hundreds of choices, while pronouns only has a handful.
    target = available.index(value)
    moves = [
        (target + 1, "Home", target),
        (len(available) - target, "End", target - len(available) + 1),
    ]
    if row["value"] in available:
        distance = target - available.index(row["value"])
        moves.append((abs(distance), "", distance))
    _, start, distance = min(moves)
    if start:
        await page.press(start)
    for _ in range(abs(distance)):
        await page.press("ArrowDown" if distance > 0 else "ArrowUp")
    await page.press("Enter")


def _choice(row: dict[str, Any], desired: str) -> str | None:
    choices = row["choices"]
    matches = [o for o in choices if o["value"] == desired]
    if not matches:
        matches = [o for o in choices if o["label"].casefold() == desired.casefold()]
    if len(matches) == 1:
        return str(matches[0]["value"])
    return None


def _boolean_inputs(**values: bool | None) -> None:
    for key, value in values.items():
        if value is not None and not isinstance(value, bool):
            raise fail("INVALID_INPUT", f"{key} must be true or false.")


async def _check(page: Page, row: dict[str, Any], value: bool) -> None:
    if row["value"] != value:
        _editable(row)
        await page.click(_pattern("checkbox", row))


async def _save(
    page: Page,
    client: "GitHubClient",
    fields: tuple[str, ...],
    expected: dict[str, Any],
    form_suffix: str,
    *,
    verify_fields: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    await _identity(page, client)
    data = await _controls(page, fields)
    row = data[fields[0]]
    path = ("/users/" + client.username + form_suffix).casefold()
    if any(data[key].get("form", "").casefold() != path for key in fields):
        raise fail("UI_CHANGED", "The profile form does not belong to the selected account.")
    if _values(data, fields) != expected:
        raise fail("UI_CHANGED", "The edited controls do not match the requested profile settings.")

    # Two distinct forms have a button named "Update preferences". Match the
    # button associated with these controls using the same DOM order as the AX tree.
    label = "Update preferences" if form_suffix else "Update profile"
    if row.get("submit") != label:
        raise fail("UI_CHANGED", "The profile form's submit button could not be identified.")
    snapshot = await page.snapshot()
    pattern = r'\bbutton "' + label + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]'
    matches = re.findall(pattern, snapshot.text)
    if len(matches) != row["count"] or not 0 <= row["index"] < len(matches):
        raise fail("UI_CHANGED", "The profile form's submit button is ambiguous.")
    reference = next((r for r in snapshot.references if r.ref == matches[row["index"]]), None)
    if reference is None:
        raise fail("UI_CHANGED", "GitHub's profile submit button is unavailable.")

    marker = await page.evaluate(SAVE_MARKER)
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        await page.browser.click(reference)
        # Give both conventional navigation and Turbo's in-place success flash
        # time to settle before the verifying navigation can interrupt the request.
        end = asyncio.get_running_loop().time() + page.timeout
        while (
            await page.evaluate(SAVE_MARKER) == marker and asyncio.get_running_loop().time() < end
        ):
            await asyncio.sleep(0.2)
    except Exception:
        # A navigation can destroy the evaluation context just after the click.
        # A fresh settings page independently resolves a lost reply.
        pass
    try:
        await page.navigate(SETTINGS)
        await _identity(page, client)
        saved = _values(await _controls(page, fields), fields)
        if all(saved[key] == expected[key] for key in (verify_fields or fields)):
            return saved
    except OperationError as error:
        if error.code in ("ACCOUNT_MISMATCH", "AUTH_REQUIRED"):
            raise
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "The saved profile settings could not be confirmed. Read them before retrying.",
        unknown=True,
    )


def _single_line(value: str | None, field: str) -> None:
    if value is not None and (
        not isinstance(value, str) or any(not c.isprintable() for c in value)
    ):
        raise fail("INVALID_INPUT", f"{field} must be a single line of text.")


@logged_step("profile_edit", section=True)
async def profile_edit(
    page: Page,
    client: "GitHubClient",
    *,
    pronouns: str | None = None,
    timezone: str | None = None,
    show_local_time: bool | None = None,
) -> ProfileResult:
    _single_line(pronouns, "Pronouns")
    _single_line(timezone, "Time zone")
    _boolean_inputs(show_local_time=show_local_time)
    if timezone is not None and show_local_time is False:
        raise fail("INVALID_INPUT", "GitHub clears the time zone when local time is hidden.")
    await _open(page, client)
    data = await _controls(page, EDIT)
    before = _values(data, EDIT)
    expected = dict(before)
    choice = None
    if timezone is not None:
        if show_local_time is None and not before["show_local_time"]:
            raise fail("INVALID_INPUT", "Enable --show-local-time to save a time zone.")
        choice = _choice(data["timezone"], timezone)
        if choice is None:
            raise fail("INVALID_INPUT", "Choose a time zone offered on GitHub's profile form.")
        expected["timezone"] = choice
    if show_local_time is not None:
        expected["show_local_time"] = show_local_time
    if pronouns is not None and pronouns != before["pronouns"]:
        preset = _choice(data["pronouns"], pronouns)
        if preset is not None and preset != "Custom":
            await _select(page, data["pronouns"], preset)
            expected["pronouns"] = preset
        else:
            await _select(page, data["pronouns"], "Custom")
            custom = (await _controls(page, ("custom",)))["custom"]
            _editable(custom)
            limit = custom["maxLength"]
            if limit >= 0 and len(pronouns.encode("utf-16-le")) // 2 > limit:
                raise fail("INVALID_INPUT", f"GitHub limits custom pronouns to {limit} characters.")
            await page.fill(_pattern("textbox", custom), pronouns)
            expected["pronouns"] = pronouns
    if before == expected:
        return ProfileResult("edit", False, before)

    if choice is not None and choice != before["timezone"]:
        if not data["timezone"]["visible"] or data["timezone"]["disabled"]:
            await _check(page, data["show_local_time"], True)
            data = await _controls(page, EDIT)
        await _select(page, data["timezone"], choice)
    await _check(page, data["show_local_time"], expected["show_local_time"])
    # GitHub clears the chosen zone on hide. A fresh settings page then shows
    # its first option (International Date Line West) in the hidden selector.
    verify_fields = EDIT if expected["show_local_time"] else ("pronouns", "show_local_time")
    saved = await _save(page, client, EDIT, expected, "", verify_fields=verify_fields)
    return ProfileResult("edit", True, saved)


@logged_step("profile_visibility", section=True)
async def profile_visibility(
    page: Page,
    client: "GitHubClient",
    *,
    private: bool | None = None,
    private_contributions: bool | None = None,
    achievements: bool | None = None,
) -> ProfileResult:
    requested = dict(
        private=private, private_contributions=private_contributions, achievements=achievements
    )
    _boolean_inputs(**requested)
    await _open(page, client)
    data = await _controls(page, VISIBILITY)
    before = _values(data, VISIBILITY)
    expected = {key: before[key] if value is None else value for key, value in requested.items()}
    if before == expected:
        return ProfileResult("visibility", False, before)

    # When privacy is switched on, GitHub can disable subordinate controls.
    # Change them while they are available on the public-profile form.
    activity = (
        ("private_contributions", "private")
        if expected["private"]
        else ("private", "private_contributions")
    )
    preference_forms = [
        (activity, "/set_private_contributions_preference"),
        (("achievements",), "/set_profile_badges_preference"),
    ]
    if expected["private"]:
        preference_forms.reverse()
    changed_form = False
    try:
        for fields, suffix in preference_forms:
            if all(requested[key] is None for key in fields):
                continue
            current = _values(await _controls(page, fields), fields)
            target = {
                key: current[key] if requested[key] is None else requested[key] for key in fields
            }
            if current == target:
                continue
            for key in fields:
                value = requested[key]
                if value is not None:
                    row = (await _controls(page, fields))[key]
                    await _check(page, row, value)
            await _save(page, client, fields, target, suffix)
            changed_form = True
        saved = _values(await _controls(page, VISIBILITY), VISIBILITY)
        if all(value is None or saved[key] == value for key, value in requested.items()):
            return ProfileResult("visibility", changed_form, saved)
    except OperationError as error:
        if not changed_form or error.code == "ACCOUNT_MISMATCH":
            raise
    raise fail(
        "OUTCOME_UNKNOWN",
        "A visibility preference was saved. Read the settings before retrying.",
        unknown=True,
    )
