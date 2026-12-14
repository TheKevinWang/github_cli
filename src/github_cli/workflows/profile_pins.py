"""Manage the selected account's ordered repository and gist pins through its profile."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.run_logging import logged_step, steps

from ..errors import fail
from ..models import ProfileResult
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GIST = re.compile(r"gist:[1-9][0-9]*", re.I)


def validate_pins(items: list[str] | None) -> list[str] | None:
    if items is None:
        return None
    if not isinstance(items, list) or len(items) > 6:
        raise fail("INVALID_INPUT", "Provide an ordered list of up to six profile pins.")
    normalized = []
    for item in items:
        if not isinstance(item, str) or not (REPOSITORY.fullmatch(item) or GIST.fullmatch(item)):
            raise fail(
                "INVALID_INPUT", "A profile pin must be OWNER/REPO or gist:NUMERIC_PICKER_ID."
            )
        if any(part in (".", "..") for part in item.split("/")):
            raise fail("INVALID_INPUT", "A profile pin must identify a repository or gist.")
        normalized.append(item.casefold())
    if len(set(normalized)) != len(items):
        raise fail("INVALID_INPUT", "A profile pin can appear only once.")
    return normalized


# Only inspect the visible profile's pin section. Popular repositories can occupy
# this same container when the user has not pinned anything.
PIN_SECTION = r"""(root => {
  const heading = root.querySelector('h2');
  const title = [...(heading?.childNodes || [])].filter(n => n.nodeType === 3)
    .map(n => n.textContent.trim()).join(' ').trim();
  const list = root.querySelector('.js-pinned-items-reorder-list');
  const cards = [...(list?.children || [])].map(card => ({
    links: [...card.querySelectorAll('.pinned-item-list-item-content a[href]')]
      .map(a => a.href),
    identifiers: [...card.querySelectorAll('input[name="pinned_items_id_and_type[]"]')].map(input => input.value)
      .filter(value => /^\d+-(Gist|Repository)$/.test(value)),
    moves: [...card.querySelectorAll('button.js-sortable-button')].map(b => ({
      focused: b === document.activeElement, enabled: !b.disabled && !!b.getClientRects().length,
      beforeFocus: !!(document.activeElement?.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_PRECEDING),
      direction: b.getAttribute('data-direction') || '',
    })),
  }));
  const message = root.querySelector('.js-pinned-items-reorder-message');
  return {title, cards, saved: !!message && message.textContent.trim() === message.dataset.successText};
})"""
OVERVIEW = (
    """(() => {
  const root = document.querySelector('.js-pinned-items-reorder-container');
  if (!root || !root.querySelector('button.pinned-items-setting-link')) return null;
  return """
    + PIN_SECTION
    + """(root);
})()"""
)


PICKER = r"""(() => {
  const dialog = document.querySelector('dialog[open] #pinned-items-update-form')?.closest('dialog');
  if (!dialog) return null;
  const form = dialog.querySelector('#pinned-items-update-form');
  const trim = text => (text || '').trim().replace(/\s+/g, ' ');
  const rows = [...form.querySelectorAll('input[name="pinned_items_id_and_type[]"]')].map(input => {
    const label = input.labels?.[0];
    const row = input.closest('li') || label || input.parentElement;
    return {
      label: trim(label?.querySelector('[data-filter-item-text]')?.textContent),
      value: input.value, kind: row.dataset.pinnableType,
      checked: input.checked, visible: !!row.getClientRects().length, disabled: input.disabled,
    };
  });
  const button = dialog.querySelector('button.js-pinned-items-submit');
  const pagination = dialog.querySelector('remote-pagination');
  const loader = pagination?.querySelector('[data-target~="remote-pagination.submitButton"]');
  const nextForm = pagination?.querySelector('[data-target~="remote-pagination.form"]');
  const search = dialog.querySelector('input[data-action~="focus:profile-pins#loadMorePinnableItems"]');
  const remaining = dialog.innerText.match(/(?:^|\n)\s*([0-6]) remaining(?:\s|$)/i);
  return {path: new URL(form.action).pathname, rows,
    empty: /No repositories or gists found/i.test(dialog.innerText),
    remaining: remaining ? Number(remaining[1]) : null,
    more: nextForm ? !nextForm.hidden : !!form.querySelector('[data-pagination-src]:not([data-pagination-src=""])'),
    loadOnFocus: search?.getAttribute('aria-label') || '',
    loadButton: loader?.getClientRects().length && trim(loader.getAttribute('aria-label') || loader.innerText),
    loading: !!loader && (loader.disabled || loader.getAttribute('aria-disabled') === 'true'),
    canSave: button?.form === form && !button.disabled,
  };
})()"""


async def _account_page(page: Page, username: str) -> None:
    state = await page.state()
    check_identity(state, username, required=True)
    if urlsplit(str(state["url"])).path.rstrip("/").casefold() != "/" + username.casefold():
        raise fail("UI_CHANGED", "GitHub did not display the selected account's profile.")


def _link_id(href: str, origin: str) -> str | None:
    url = urlsplit(href)
    if url.query or url.fragment:
        return None
    path = url.path.strip("/")
    if not REPOSITORY.fullmatch(path):
        return None
    if (url.scheme, url.netloc) == (urlsplit(origin).scheme, urlsplit(origin).netloc):
        return path.casefold()
    if url.scheme == "https" and url.netloc == "gist.github.com":
        slug = path.split("/")[-1]
        if re.fullmatch(r"[a-fA-F0-9]+", slug):
            return "gist:" + slug.casefold()
    return None


def _card_items(overview: dict[str, Any], origin: str) -> list[str]:
    if overview["title"] != "Pinned":
        if overview["title"] == "Popular repositories":
            return []
        raise fail("UI_CHANGED", "GitHub's pin section has an unfamiliar heading.")
    items = []
    for card in overview["cards"]:
        ids = {item for href in card["links"] if (item := _link_id(href, origin))}
        if len(ids) != 1:
            raise fail("UI_CHANGED", "A pinned card has no unambiguous repository or gist link.")
        item = ids.pop()
        if item.startswith("gist:"):
            gist_ids = {v.split("-")[0] for v in card["identifiers"] if v.endswith("-Gist")}
            if len(gist_ids) != 1:
                raise fail("UI_CHANGED", "GitHub could not identify the pinned gist's numeric ID.")
            item = "gist:" + gist_ids.pop()
        items.append(item)
    if len(items) > 6 or len(set(items)) != len(items):
        raise fail("UI_CHANGED", "GitHub displayed an inconsistent list of profile pins.")
    return items


async def _observe(
    page: Page, expression: str, ready: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    async with asyncio.timeout(page.timeout):
        while True:
            value = await page.evaluate(expression)
            if isinstance(value, dict) and ready(value):
                return value
            await asyncio.sleep(0.15)


async def _overview(page: Page, username: str) -> tuple[dict[str, Any], list[str]]:
    await _account_page(page, username)
    try:
        data = await _observe(page, OVERVIEW, lambda state: True)
    except TimeoutError:
        raise fail("UI_CHANGED", "GitHub did not display the profile's pin controls.") from None
    return data, _card_items(data, page.origin)


async def _reorder(
    page: Page,
    username: str,
    desired: list[str],
    data: dict[str, Any],
    current: list[str],
    submitting: Callable[[], None],
    *,
    overview: str = OVERVIEW,
    guard: Callable[[], Awaitable[None]] | None = None,
) -> None:
    for position, item in enumerate(desired):
        while current[position] != item:
            source = current.index(item)
            # GitHub's Move up button is shown on keyboard focus. Check both the
            # focused control and its card before sending the activating key.
            async with asyncio.timeout(page.timeout):
                while True:
                    if _card_items(data, page.origin) != current:
                        raise fail(
                            "UI_CHANGED", "GitHub's pin order changed while choosing a card."
                        )
                    moves = [
                        move
                        for move in data["cards"][source]["moves"]
                        if move["direction"] == "up" and move["enabled"]
                    ]
                    if len(moves) != 1:
                        raise fail(
                            "UI_CHANGED", "The selected pin has no accessible Move up button."
                        )
                    if moves[0]["focused"]:
                        break
                    await page.press("Shift+Tab" if moves[0]["beforeFocus"] else "Tab")
                    data = await page.evaluate(overview)
            if guard is None:
                await _account_page(page, username)
            else:
                await guard()
            expected = current.copy()
            expected[source - 1], expected[source] = expected[source], expected[source - 1]
            submitting()
            await page.press("Enter")

            def saved_order(observed: dict[str, Any], expected: list[str] = expected) -> bool:
                return bool(observed["saved"]) and _card_items(observed, page.origin) == expected

            data = await _observe(page, overview, saved_order)
            current = expected


async def _picker(page: Page, username: str) -> dict[str, Any]:
    try:
        data = await _observe(
            page,
            PICKER,
            lambda state: state["remaining"] is not None and bool(state["rows"] or state["empty"]),
        )
    except TimeoutError:
        raise fail("UI_CHANGED", "GitHub's pin picker did not finish loading.") from None
    if data["path"].casefold() != f"/users/{username.casefold()}/set_pinned_items":
        raise fail("UI_CHANGED", "The pin form does not belong to the selected account.")
    return data


def _choice_id(row: dict[str, Any], username: str) -> str:
    if row["kind"] == "gist":
        match = re.fullmatch(r"([1-9][0-9]*)-Gist", row["value"])
        if match:
            return "gist:" + match[1]
    elif row["kind"] == "repository" and re.fullmatch(r"[1-9][0-9]*-Repository", row["value"]):
        name = re.sub(r"\s*/\s*", "/", row["label"])
        full_name = name if "/" in name else f"{username}/{name}"
        if REPOSITORY.fullmatch(full_name):
            return full_name.casefold()
    raise fail("UI_CHANGED", "GitHub did not identify an eligible repository or gist.")


def _choices(data: dict[str, Any], username: str) -> dict[str, dict[str, Any]]:
    result = {}
    for row in data["rows"]:
        item = _choice_id(row, username)
        if item in result or not row["label"]:
            raise fail("UI_CHANGED", "GitHub's pin choices are ambiguous.")
        result[item] = row
    return result


async def _load_choices(
    page: Page,
    username: str,
    needed: set[str] | None,
) -> dict[str, Any]:
    data = await _picker(page, username)
    if (
        data["more"]
        and data["loadOnFocus"]
        and (needed is None or not needed.issubset(_choices(data, username)))
    ):
        # Focusing the site's filter loads subsequent pages without narrowing
        # the list, keeping checked and unchecked items visible together.
        await page.click(r'(searchbox|textbox) "' + re.escape(data["loadOnFocus"]) + '"')
        data = await _picker(page, username)
    while data["more"] and (needed is None or not needed.issubset(_choices(data, username))):
        if not data["loading"]:
            if not data["loadButton"]:
                return data
            await page.click(r'button "' + re.escape(data["loadButton"]) + '"')
        count = len(data["rows"])

        def advanced(state: dict[str, Any], count: int = count) -> bool:
            return not state["more"] or len(state["rows"]) > count

        try:
            await _observe(page, PICKER, advanced)
        except TimeoutError:
            # A read can still return the available choices if the next page
            # could not load. A write must account for every current and desired pin.
            return await _picker(page, username)
        data = await _picker(page, username)
    return data


async def _click_choice(page: Page, item: str, rows: dict[str, dict[str, Any]]) -> None:
    row = rows[item]
    name = row["label"]
    prefix = "gist" if row["kind"] == "gist" else "(?:public |forked )?(?:repo|repository)"
    pattern = r'checkbox "' + prefix + " " + re.escape(name) + r'(?: [^"]*)?"'
    snapshot = await page.snapshot()
    lines = [line for line in snapshot.text.splitlines() if re.search(pattern, line, re.I)]
    peers = [
        key
        for key, other in rows.items()
        if other["visible"]
        and other["kind"] == row["kind"]
        and other["label"].casefold() == name.casefold()
    ]
    if len(lines) != len(peers):
        raise fail("UI_CHANGED", "The pin picker's accessible choices do not match its item rows.")
    target = page.reference(replace(snapshot, text=lines[peers.index(item)]), pattern)
    if not target:
        raise fail("UI_CHANGED", "The requested pin has no accessible checkbox.")
    await page.browser.click(target)


async def _open_picker(
    page: Page, username: str, current: list[str], desired: list[str] | None
) -> dict[str, Any]:
    await page.click(r'button "Customize your pins"')
    needed = None if desired is None or not current else set(current) | set(desired)
    picker = await _load_choices(page, username, needed)
    if desired is not None and not current and picker["more"]:
        raise fail(
            "UI_CHANGED",
            "GitHub has loaded only part of the picker. Empty pins cannot be confirmed.",
        )
    choices = _choices(picker, username)
    selected = {key for key, row in choices.items() if row["checked"]}
    if picker["remaining"] != 6 - len(current) or selected != set(current):
        raise fail("UI_CHANGED", "The pin picker and profile disagree about the current pins.")
    return picker


async def _select(
    page: Page, username: str, data: dict[str, Any], current: list[str], desired: list[str]
) -> None:
    rows = _choices(data, username)
    if set(desired) - set(rows):
        if data["more"]:
            raise fail(
                "UI_CHANGED",
                "GitHub has loaded only part of the pin picker. The requested selection cannot be verified.",
            )
        raise fail("INVALID_INPUT", "The pin picker does not offer every requested public item.")
    selected = set(current)
    changes = [item for item in current if item not in desired]
    changes.extend(item for item in desired if item not in current)
    for item in changes:
        rows = _choices(await _picker(page, username), username)
        row = rows.get(item)
        if not row or row["disabled"] or not row["visible"] or row["checked"] != (item in selected):
            raise fail("UI_CHANGED", "An expected pin choice changed while editing the selection.")
        await _click_choice(page, item, rows)
        selected.symmetric_difference_update([item])
    data = await _picker(page, username)
    rows = _choices(data, username)
    if (
        not data["canSave"]
        or data["remaining"] != 6 - len(desired)
        or {key for key, row in rows.items() if row["checked"]} != set(desired)
    ):
        raise fail("UI_CHANGED", "The pin form does not confirm the requested selection.")


@logged_step("pins", section=True)
async def profile_pins(
    page: Page, client: "GitHubClient", *, items: list[str] | None = None
) -> ProfileResult:
    desired = validate_pins(items)
    username = client.username
    path = "/" + username
    await page.navigate(path)
    await protected(page, client)
    data, current = await _overview(page, username)
    if desired == current and current:
        return ProfileResult("pins", False, {"items": current})
    change_membership = desired is not None and set(current) != set(desired)
    if desired is None or change_membership or not current:
        picker = await _open_picker(page, username, current, desired)
        if desired is None:
            choices = _choices(picker, username)
            await page.press("Escape")
            return ProfileResult(
                "pins",
                False,
                {
                    "items": current,
                    "choices": list(choices),
                    "choice_labels": {key: row["label"] for key, row in choices.items()},
                    "choices_complete": not picker["more"],
                },
            )
        if desired == current:
            await page.press("Escape")
            return ProfileResult("pins", False, {"items": current})
        await _select(page, username, picker, current, desired)
    assert desired is not None
    await _account_page(page, username)
    attempted = False

    def submitting() -> None:
        nonlocal attempted
        attempted = True
        steps.event("submission.attempted", replay="reconcile_first")

    try:
        if change_membership:
            submitting()
            await page.click(r'button "Save pins"')
            await _observe(
                page, OVERVIEW, lambda s: set(_card_items(s, page.origin)) == set(desired)
            )
            await page.navigate(path)
            data, current = await _overview(page, username)
            if set(current) != set(desired):
                raise ValueError("Membership changed after reload")
        if current != desired:
            await _reorder(page, username, desired, data, current, submitting)
            await page.navigate(path)
            _, current = await _overview(page, username)
        if current != desired:
            raise ValueError("Order changed after reload")
        if not desired:
            await _open_picker(page, username, current, desired)
            await page.press("Escape")
    except Exception:
        if not attempted:
            raise
        raise fail(
            "OUTCOME_UNKNOWN",
            "GitHub could not confirm the requested pins in order. Read the profile before retrying.",
            unknown=True,
        ) from None
    return ProfileResult("pins", True, {"items": current})
