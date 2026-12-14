import asyncio
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from website_cli.errors import OperationError
from website_cli.run_logging import logged_step, steps

from ..confirmation import confirm_click
from ..errors import fail
from ..models import ProfileResult
from ..native_controls import unique_element
from ..site import Page
from .login import check_identity, protected

if TYPE_CHECKING:
    from ..api import GitHubClient


PROFILE_PATH = "/settings/profile"
REMOVE = r'(?:button|menuitem) "(?:Remove photo|Remove profile picture|Reset to identicon)"'
SAVE = r'button "(?:Set new profile picture|Save profile picture)"'
RESET_PROMPT = "Are you sure you want to reset your current avatar?"

# The edit menu and current image share the upload form's definition list item.
# Read the reset action in the menu. The file attachment's CSS classes describe
# upload progress, regardless of which picture the account has saved.
AVATAR = r"""(() => {
 const form = document.querySelector('form[aria-label="Profile picture"]');
 const attachment = form?.querySelector('file-attachment.js-upload-avatar-image');
 if (!attachment?.querySelector('input#avatar_upload[type=file]')) return null;
 const root = form.closest('dd') || form.parentElement;
 const login = document.querySelector('meta[name=user-login]')?.content;
 const images = [...root.querySelectorAll('img.avatar-user')].filter(e =>
    e.alt.toLowerCase() === ('@' + login).toLowerCase() && e.getClientRects().length);
 if (images.length !== 1 || !images[0].src) return null;
 const upload = root.querySelector('label[for=avatar_upload][role=menuitem]');
 if (!upload) return null;
 const items = [...root.querySelectorAll('[role=menuitem]')];
 const remove = items.find(e => /^(?:remove (?:photo|profile picture)|reset to identicon)$/i
    .test((e.getAttribute('aria-label') || e.textContent).trim()));
 const menuOpen = !!upload.getClientRects().length;
 if (menuOpen && remove && (!remove.form || new URL(remove.form.action).origin !== location.origin ||
     new URL(remove.form.action).pathname !== '/settings/primary_avatar')) return null;
 const addr = new URL(images[0].currentSrc || images[0].src);
 const publicUrl = new URL(addr.pathname, addr.origin);
 for (const [key, value] of addr.searchParams) {
   if ((['s','v'].includes(key) && /^\d+$/.test(value)) ||
       (key === 'u' && /^[\da-f]{32,64}$/i.test(value))) publicUrl.searchParams.set(key,value);
 }
 return {image: publicUrl.href, menuOpen, custom: menuOpen && !!remove &&
     !!remove.getClientRects().length && !remove.disabled && remove.getAttribute('aria-disabled') !== 'true'};
})()"""

AVATAR_FEEDBACK = r"""(() => {
 const visible = e => e.getClientRects().length > 0;
 const buttons = [...document.querySelectorAll('button')].filter(visible);
 const alerts = [...document.querySelectorAll('[role=alert],.flash,[aria-live=polite]')]
   .filter(visible).map(e => e.innerText.trim());
 const rejected = alerts.some(text => /(?:failed|could not|couldn.t|error|unable|not (?:updated|changed)|problem).{0,80}(?:picture|avatar|photo)|(?:picture|avatar|photo).{0,80}(?:failed|could not|couldn.t|error|unable|not (?:updated|changed))/i.test(text));
 return {
   crop: buttons.some(e => /^(set new profile picture|save profile picture|set new team avatar)$/i.test(e.innerText.trim()) && !e.disabled),
   rejected,
   saved: !rejected && alerts.some(text => /(?:profile picture|avatar|profile photo) (?:was |has been |successfully )*(?:updated|changed|removed|deleted|reset)\b|successfully (?:updated|changed|removed|deleted|reset) (?:your )?(?:profile picture|avatar|profile photo)\b/i.test(text)),
   error: ['file-empty', 'too-big', 'bad-dimensions', 'bad-file', 'failed-request', 'bad-format'].find(
     kind => [...document.querySelectorAll('.js-upload-avatar-image .upload-state.' + kind)].some(visible)) || null,
 };
})()"""

RESET_CONTROL = r"""(() => {
 const buttons = [...document.querySelectorAll('button[role=menuitem][name=op][value=reset]')]
    .filter(e => e.getClientRects().length && !e.disabled && e.form &&
       new URL(e.form.action).origin === location.origin && new URL(e.form.action).pathname === '/settings/primary_avatar');
 return buttons.length === 1 ? buttons[0].getAttribute('data-confirm') : null;
})()"""


@dataclass(frozen=True)
class AvatarState:
    custom: bool
    image_url: str


def validate_avatar_image(image: Path) -> Path:
    try:
        path = image.resolve(strict=True)
        if path.is_file():
            with path.open("rb") as stream:
                header = stream.read(8)
            if header.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")):
                return path
    except (OSError, RuntimeError):
        pass
    raise fail("INVALID_INPUT", "Choose a readable PNG, GIF, or JPEG avatar image.")


def _avatar(data: dict[str, Any], page: Page) -> AvatarState:
    return AvatarState(custom=data["custom"], image_url=avatar_image_url(data.get("image"), page))


def avatar_image_url(value: object, page: Page) -> str:
    """Return the public GitHub image URL without signed request parameters."""
    url = urlsplit(str(value or ""))
    if not (
        (url.scheme, url.netloc) == (urlsplit(page.origin).scheme, urlsplit(page.origin).netloc)
        or (
            url.scheme == "https"
            and re.fullmatch(r"avatars\d*\.githubusercontent\.com", url.netloc)
        )
    ):
        raise fail("UI_CHANGED", "Cannot identify the GitHub profile image.")
    public = [
        (key, value)
        for key, value in parse_qsl(url.query)
        if (key in ("s", "v") and value.isdigit())
        or (key == "u" and re.fullmatch(r"[a-fA-F0-9]{32,64}", value))
    ]
    return urlunsplit((url.scheme, url.netloc, url.path, urlencode(public), ""))


async def _identity(page: Page, client: "GitHubClient") -> None:
    state = await page.state()
    check_identity(state, client.username, required=True)
    if urlsplit(state["url"]).path.rstrip("/") != PROFILE_PATH:
        raise fail("UI_CHANGED", "GitHub did not display personal profile settings.")


async def inspect_avatar(page: Page, client: "GitHubClient") -> AvatarState:
    await page.navigate(PROFILE_PATH)
    await protected(page, client)
    await _identity(page, client)
    info = await page.evaluate(AVATAR)
    if isinstance(info, dict) and not info["menuOpen"]:
        await _open_menu(page, client)
        info = await page.evaluate(AVATAR)
    if not isinstance(info, dict) or not info["menuOpen"]:
        raise fail(
            "UI_CHANGED", "Cannot identify the profile picture editor and its current image."
        )
    return _avatar(info, page)


@logged_step("attach_avatar", timeout=lambda page, image: page.timeout)
async def _upload(page: Page, image: Path) -> None:
    # GitHub hides the input behind its upload label. Hidden inputs have no
    # accessibility reference. Use the selected Zendriver handle's native file action.
    file_input = await unique_element(
        page,
        'form[aria-label="Profile picture"] file-attachment.js-upload-avatar-image '
        "input#avatar_upload[type=file]:enabled",
        "profile picture file input",
    )
    await file_input.send_file(image)


async def _open_menu(page: Page, client: "GitHubClient") -> None:
    snapshot = await page.snapshot()
    # The Edit button has an image and generic text children but no accessible name.
    # Match their relationship in the fresh snapshot to distinguish it from header avatars.
    lines = snapshot.text.splitlines()
    for index, line in enumerate(lines[:-2]):
        if (
            re.search(r"\bbutton (?:\[active\] )?\[ref=\w+\]", line)
            and f'img "@{client.username}"'.casefold() in lines[index + 1].casefold()
            and re.search(r"\bgeneric .*:\s*Edit\s*$", lines[index + 2])
        ):
            ref = page.reference(snapshot, re.escape(line.strip()))
            if ref:
                await page.browser.click(ref)
                return
    raise fail("UI_CHANGED", "Cannot identify the avatar Edit menu.")


async def _wait_crop(page: Page) -> None:
    try:
        async with asyncio.timeout(page.timeout):
            while True:
                feedback = await page.evaluate(AVATAR_FEEDBACK)
                error = feedback["error"]
                if error == "failed-request":
                    raise fail("UI_CHANGED", "GitHub could not process the uploaded picture.")
                if error:
                    message = {
                        "file-empty": "GitHub received an empty picture.",
                        "too-big": "GitHub requires a picture smaller than 1 MB.",
                        "bad-dimensions": "GitHub rejected the picture dimensions.",
                        "bad-file": "GitHub accepts PNG, GIF and JPEG profile pictures.",
                        "bad-format": "The picture contents must match the file extension.",
                    }
                    raise fail("INVALID_INPUT", message[error])
                if feedback["crop"]:
                    return
                await asyncio.sleep(0.2)
    except TimeoutError:
        raise fail(
            "UI_CHANGED", "GitHub did not open the profile picture crop confirmation."
        ) from None


def _changed(before: AvatarState, after: AvatarState, reset: bool) -> bool:
    return after.custom == (not reset) and before != after


async def _wait_save(
    page: Page, before: AvatarState, reset: bool
) -> Literal["saved", "rejected"] | None:
    async with asyncio.timeout(page.timeout):
        while True:
            try:
                feedback = await page.evaluate(AVATAR_FEEDBACK)
                if isinstance(feedback, dict):
                    if feedback["rejected"]:
                        return "rejected"
                    if feedback["saved"]:
                        return "saved"
                info = await page.evaluate(AVATAR)
                if isinstance(info, dict) and (
                    info["image"] != before.image_url
                    or (info["menuOpen"] and _changed(before, _avatar(info, page), reset))
                ):
                    return None
            except Exception:
                # Navigation can replace the document in the middle of an inspection.
                pass
            await asyncio.sleep(0.2)


@logged_step("avatar", section=True)
async def profile_avatar(
    page: Page, client: "GitHubClient", *, image: Path | None, reset: bool
) -> ProfileResult:
    if image is not None and reset:
        raise fail("INVALID_INPUT", "Choose one avatar action.")
    if image is not None:
        image = validate_avatar_image(image)
    before = await inspect_avatar(page, client)
    if image is None and (not reset or not before.custom):
        return ProfileResult("avatar", False, asdict(before))
    if image is not None:
        await _identity(page, client)
        await _upload(page, image)
        await _wait_crop(page)
    await _identity(page, client)
    snapshot = await page.snapshot()
    action = page.reference(snapshot, REMOVE if reset else SAVE)
    if action is None:
        raise fail("UI_CHANGED", "Cannot identify the profile picture confirmation.")
    if reset and await page.evaluate(RESET_CONTROL) != RESET_PROMPT:
        raise fail("UI_CHANGED", "Cannot verify the profile picture reset confirmation.")
    receipt = None
    try:
        steps.event("submission.attempted", replay="reconcile_first")
        async with asyncio.timeout(page.timeout):
            if reset:
                await confirm_click(page, action, path=PROFILE_PATH, prompt=RESET_PROMPT)
            else:
                await page.browser.click(action)
        receipt = await _wait_save(page, before, reset)
    except Exception as exc:
        if isinstance(exc, OperationError) and exc.code in (
            "INTERACTION_REQUIRED",
            "CAPABILITY_UNSUPPORTED",
        ):
            raise
        # The click may have reached GitHub. Re-read settings once without replaying it.
        pass
    try:
        after = await inspect_avatar(page, client)
    except Exception as exc:
        if isinstance(exc, OperationError) and exc.code in ("ACCOUNT_MISMATCH", "AUTH_REQUIRED"):
            raise
    else:
        if receipt == "rejected" and before == after:
            raise fail("AVATAR_REJECTED", "GitHub rejected the profile picture change.")
        if _changed(before, after, reset) or (receipt == "saved" and after.custom == (not reset)):
            return ProfileResult("avatar", True, asdict(after))
    raise fail("OUTCOME_UNKNOWN", "GitHub did not confirm the saved profile picture.", unknown=True)
