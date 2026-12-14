"""Operate the repository's own settings controls, then read back persisted state."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..confirmation import confirm_click
from ..errors import fail
from ..native_controls import unique_element
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient
    from ..repo_settings import RepositorySettingsResult

GENERAL = r"""(() => {
 const formInfo = element => element?.form && new URL(element.form.action).origin === location.origin
    ? new URL(element.form.action).pathname : null;
 const control = input => {
   if (!input) return null;
   return {checked: input.checked, disabled: input.disabled, form: formInfo(input),
      visible: !!input.getClientRects().length, label: input.labels?.[0]?.innerText.trim()};
 };
 const checkbox = label => {
   const matches = [...document.querySelectorAll('input[type=checkbox]')].filter(input =>
     [...(input.labels || [])].some(e => e.textContent.trim() === label));
   return matches.length === 1 ? control(matches[0]) : null;
 };
 const upload = document.querySelector('file-attachment.js-upload-repository-image');
 const file = upload?.querySelector('input#repo-image-file-input[type=file]');
 const remove = document.querySelector('button.js-remove-repository-image-button');
 const id = remove?.form?.querySelector('input.js-repository-image-id[name=id]')?.value || '';
 const image = upload?.querySelector('img[src]')?.src;
 const preview = upload && file && remove ? {
   form: formInfo(file), removeForm: formInfo(remove),
   id,
   url: image ? new URL(image).origin + new URL(image).pathname : null,
   confirm: remove.getAttribute('data-confirm'),
   error: [...upload.querySelectorAll('.upload-state')].filter(e => e.getClientRects().length)
     .map(e => ['too-big','bad-dimensions','bad-file','bad-format','file-empty','failed-request']
       .find(kind => e.classList.contains(kind))).find(Boolean) || null,
 } : null;
 return {
   nwo: document.querySelector('meta[name="octolytics-dimension-repository_nwo"]')?.content,
   settings: [...document.querySelectorAll('form')].some(f =>
      new URL(f.action).pathname.toLowerCase() === location.pathname.toLowerCase() + '/rename'),
   private: /This repository is currently private\./i.test(document.body.innerText),
   preview,
   wiki: checkbox('Wikis'),
   wiki_restriction: checkbox('Restrict editing to collaborators only'),
   auto_close: control(document.getElementById('issues_auto_close')),
   archive_lfs: control(document.getElementById('archive_include_lfs_objects')),
   review: control(document.querySelector('form[action$="/settings/code_review_limits"] input[type=checkbox][name=restrict]')),
   push: control(document.getElementById('enable_max_pushes_checkbox')),
   count: document.getElementById('max_pushes_count_text_field')?.value,
   countMax: document.getElementById('max_pushes_count_text_field')?.max,
   countForm: formInfo(document.getElementById('max_pushes_count_text_field')),
 }; })()"""


def validate_preview(image: Path) -> Path:
    try:
        path = image.resolve(strict=True)
        if path.is_file() and 0 < path.stat().st_size < 1024 * 1024:
            with path.open("rb") as source:
                head = source.read(8)
            if head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
                return path
    except (OSError, RuntimeError):
        pass
    raise fail("INVALID_INPUT", "Choose a readable PNG, JPEG or GIF under 1 MB.")


async def _read(page: Page, username: str, repository: str, section: str = "") -> dict[str, Any]:
    state = await page.state()
    check_identity(state, username, required=True)
    path = f"/{repository}/settings{section}"
    if urlsplit(state["url"]).path.rstrip("/").casefold() != path.casefold():
        raise fail("ACCESS_DENIED", "GitHub did not open the requested repository settings.")
    data = await page.evaluate(GENERAL)
    if isinstance(data, dict) and section == "/code_review_limits":
        review = data.get("review")
        if not isinstance(review, dict) or str(review.get("form")).casefold() != path.casefold():
            raise fail(
                "SETTING_UNAVAILABLE",
                "GitHub does not offer code review limits for this repository.",
            )
        data["nwo"] = "/".join(urlsplit(state["url"]).path.split("/")[1:3])
    elif (
        not isinstance(data, dict)
        or str(data.get("nwo")).casefold() != repository.casefold()
        or not data.get("settings")
    ):
        raise fail(
            "ACCESS_DENIED", "Cannot confirm administrative settings for the selected repository."
        )
    return data


async def _open(
    page: Page, client: "GitHubClient", repository: str, section: str = ""
) -> dict[str, Any]:
    from ..repo_settings import repository_name

    await page.navigate("/" + repository_name(repository) + "/settings" + section)
    await protected(page, client)
    return await _read(page, client.username, repository, section)


async def _persisted(
    page: Page,
    username: str,
    repository: str,
    matches: Callable[[dict[str, Any]], bool],
    section: str,
) -> dict[str, Any]:
    # A second tab can read the saved settings while the original tab finishes
    # its asynchronous submit. Reloading the submitting tab could cancel it.
    async with asyncio.timeout(page.timeout):
        async with page.browser.work_tab() as handle:
            verify = Page(handle, page.timeout, origin=page.origin)
            while True:
                await verify.navigate(f"/{repository}/settings{section}")
                data = await _read(verify, username, repository, section)
                if matches(data):
                    return data
                await asyncio.sleep(0.4)


async def _change(
    page: Page,
    username: str,
    repository: str,
    act: Callable[[], Awaitable[Any]],
    matches: Callable[[dict[str, Any]], bool],
    section: str = "",
) -> dict[str, Any]:
    await _read(page, username, repository, section)
    steps.event("submission.attempted", replay="reconcile_first")
    try:
        async with asyncio.timeout(page.timeout):
            await act()
    except OperationError as error:
        if error.code in ("INTERACTION_REQUIRED", "CAPABILITY_UNSUPPORTED", "INVALID_INPUT"):
            raise
    except Exception:
        pass
    try:
        return await _persisted(page, username, repository, matches, section)
    except OperationError as error:
        if error.code in ("ACCOUNT_MISMATCH", "AUTH_REQUIRED"):
            raise
    except Exception:
        pass
    raise fail(
        "OUTCOME_UNKNOWN",
        "GitHub could not confirm the saved repository setting. Read its current value before retrying.",
        unknown=True,
    )


def _target(data: dict[str, Any], key: str, repository: str, suffix: str) -> dict[str, Any]:
    field = data.get(key)
    if not isinstance(field, dict) or not field["visible"]:
        raise fail(
            "SETTING_UNAVAILABLE", "GitHub does not offer this setting for the selected repository."
        )
    if str(field["form"]).casefold() != f"/{repository}/settings/{suffix}".casefold():
        raise fail("UI_CHANGED", "The repository control points to an unexpected settings form.")
    return field


async def _toggle(
    page: Page,
    client: "GitHubClient",
    repository: str,
    enabled: bool | None,
    key: str,
    operation: str,
    suffix: str,
    label: str,
    section: str = "",
) -> "RepositorySettingsResult":
    from ..repo_settings import RepositorySettingsResult

    before = await _open(page, client, repository, section)
    field = _target(before, key, repository, suffix)
    repository = before["nwo"]
    changed = enabled is not None and enabled != field["checked"]
    if changed:
        if field["disabled"]:
            raise fail("POLICY_BLOCKED", "GitHub has disabled this repository control.")
        await _change(
            page,
            client.username,
            repository,
            lambda: page.click(r'checkbox "' + re.escape(label) + '"'),
            lambda data: _target(data, key, repository, suffix)["checked"] is enabled,
            section,
        )
    return RepositorySettingsResult(
        repository, operation, changed, {"enabled": enabled if changed else field["checked"]}
    )


@logged_step("auto_close_issues", section=True)
async def auto_close_issues(
    page: Page, client: "GitHubClient", *, repository: str, enabled: bool | None = None
) -> "RepositorySettingsResult":
    return await _toggle(
        page,
        client,
        repository,
        enabled,
        "auto_close",
        "auto-close-issues",
        "update_issue_settings",
        "Auto-close issues with merged linked pull requests",
    )


@logged_step("archive_lfs", section=True)
async def archive_lfs(
    page: Page, client: "GitHubClient", *, repository: str, enabled: bool | None = None
) -> "RepositorySettingsResult":
    return await _toggle(
        page,
        client,
        repository,
        enabled,
        "archive_lfs",
        "archive-lfs",
        "update_archive_settings",
        "Include Git LFS objects in archives",
    )


@logged_step("review_limits", section=True)
async def review_limits(
    page: Page, client: "GitHubClient", *, repository: str, enabled: bool | None = None
) -> "RepositorySettingsResult":
    return await _toggle(
        page,
        client,
        repository,
        enabled,
        "review",
        "review-limits",
        "code_review_limits",
        "Limit to users explicitly granted read or higher access",
        "/code_review_limits",
    )


@logged_step("push_limit", section=True)
async def push_limit(
    page: Page,
    client: "GitHubClient",
    *,
    repository: str,
    maximum: int | None = None,
    disable: bool = False,
) -> "RepositorySettingsResult":
    from ..repo_settings import RepositorySettingsResult

    if maximum is not None and (type(maximum) is not int or maximum < 2 or disable):
        raise fail("INVALID_INPUT", "Choose a maximum of at least two, or disable the push limit.")
    data = await _open(page, client, repository)
    repository = data["nwo"]
    suffix = "update_push_settings"
    toggle = _target(data, "push", repository, suffix)
    if data.get("countForm") != toggle["form"] or not str(data["count"]).isdigit():
        raise fail("UI_CHANGED", "The push limit input is unavailable.")
    current = int(data["count"]) if toggle["checked"] else None
    if maximum is None and not disable or maximum == current:
        return RepositorySettingsResult(repository, "push-limit", False, {"maximum": current})
    if toggle["disabled"]:
        raise fail("POLICY_BLOCKED", "GitHub has disabled the repository's push limit control.")
    if maximum is not None and data["countMax"] and maximum > int(data["countMax"]):
        raise fail("INVALID_INPUT", "The requested limit exceeds the maximum supported by GitHub.")
    wanted = maximum is not None
    if toggle["checked"] != wanted:
        data = await _change(
            page,
            client.username,
            repository,
            lambda: page.click(
                r'checkbox "Limit how many branches and tags can be updated in a single push"'
            ),
            lambda state: _target(state, "push", repository, suffix)["checked"] is wanted,
        )
    if maximum is not None and int(data["count"]) != maximum:

        async def edit_count() -> None:
            # Number inputs do not support the text-selection API used by fill.
            await page.click(r'spinbutton "Up to branches and tags can be updated in a push"')
            await page.press("Control+a")
            for digit in str(maximum):
                await page.press(digit)
            await page.press("Tab")

        await _change(
            page,
            client.username,
            repository,
            edit_count,
            lambda state: (
                _target(state, "push", repository, suffix)["checked"]
                and state["count"] == str(maximum)
            ),
        )
    return RepositorySettingsResult(repository, "push-limit", True, {"maximum": maximum})


def _preview(data: dict[str, Any], repository: str) -> dict[str, Any]:
    value = data.get("preview")
    if not isinstance(value, dict):
        if data["private"]:
            return {"available": False, "custom": None, "image_id": None, "image_url": None}
        raise fail("UI_CHANGED", "The repository social preview editor could not be identified.")
    expected = f"/{repository}/settings/open-graph-image".casefold()
    if str(value["form"]).casefold() != expected or str(value["removeForm"]).casefold() != expected:
        raise fail("UI_CHANGED", "The social preview control points to an unexpected form.")
    # GitHub keeps is-default on the upload widget even with a saved image.
    # The separate removal form identifies the image currently attached to this repository.
    image_id = value["id"]
    if image_id and not re.fullmatch(r"[1-9][0-9]*", image_id):
        raise fail("UI_CHANGED", "GitHub did not identify the saved repository preview.")
    return {
        "available": True,
        "custom": bool(image_id),
        "image_id": image_id or None,
        "image_url": value["url"],
    }


@logged_step("social_preview", section=True)
async def social_preview(
    page: Page,
    client: "GitHubClient",
    *,
    repository: str,
    image: Path | None = None,
    clear: bool = False,
) -> "RepositorySettingsResult":
    from ..repo_settings import RepositorySettingsResult

    if image is not None:
        if clear:
            raise fail("INVALID_INPUT", "Choose upload or removal for the social preview.")
        image = validate_preview(image)
    data = await _open(page, client, repository)
    repository = data["nwo"]
    before = _preview(data, repository)
    if image is None and (not clear or before["custom"] is False):
        return RepositorySettingsResult(repository, "social-preview", False, before)
    if not before["available"]:
        raise fail(
            "SETTING_UNAVAILABLE",
            "GitHub does not offer a social preview editor on this private repository.",
        )
    if image is not None:
        file_input = await unique_element(
            page,
            "file-attachment.js-upload-repository-image input#repo-image-file-input[type=file]:enabled",
            "social preview file input",
        )

        async def upload() -> None:
            await file_input.send_file(image)

        act: Callable[[], Awaitable[Any]] = upload
    else:
        prompt = f"Are you sure you want to remove {repository}'s promotional image?"
        if data["preview"]["confirm"] != prompt:
            raise fail(
                "UI_CHANGED", "GitHub's removal prompt does not identify the requested repository."
            )
        await page.click(r'button "Edit"')
        action = page.reference(await page.snapshot(), r'(menuitem|button) "Remove image"')
        if action is None:
            raise fail("UI_CHANGED", "The social preview removal control was not found.")

        async def remove() -> None:
            await confirm_click(page, action, path=f"/{repository}/settings", prompt=prompt)

        act = remove

    def matches(state: dict[str, Any]) -> bool:
        observed = _preview(state, repository)
        return observed["custom"] is (not clear) and observed != before

    after = await _change(page, client.username, repository, act, matches)
    return RepositorySettingsResult(repository, "social-preview", True, _preview(after, repository))
