import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.site import Page
from github_cli.workflows import profile_avatar as avatar


class AvatarBrowser:
    url = "https://github.com/settings/profile"

    def __init__(self, *, custom=False):
        self.login = "alice"
        self.custom = custom
        self.revision = 1
        self.screen = "settings"
        self.visits = 0
        self.writes = 0
        self.files = []
        self.dropped = self.bad_file = self.unconfirmed = self.constant_url = False
        self.rejected = False
        self.tab = self
        self.dialog_handler = None
        self.prompt = avatar.RESET_PROMPT
        self.dialog_url = self.url
        self.dialog_type = "confirm"
        self.accepted = asyncio.Event()

    async def navigate(self, url):
        assert url == self.url
        self.visits += 1
        self.screen = "settings"

    async def evaluate_json(self, expression):
        if expression == avatar.RESET_CONTROL:
            return avatar.RESET_PROMPT
        if expression == avatar.AVATAR:
            return {
                "custom": self.custom,
                "menuOpen": self.screen == "menu",
                "image": f"https://avatars.githubusercontent.com/u/1?s=400&v={self.revision}&token=secret#private",
            }
        if expression == avatar.AVATAR_FEEDBACK:
            return {
                "crop": self.screen == "crop",
                "error": "bad-file" if self.bad_file else None,
                "saved": self.screen == "saved",
                "rejected": self.rejected and self.writes > 0,
            }
        return {"login": self.login, "url": self.url}

    async def query_selector_all(self, selector):
        assert selector == (
            'form[aria-label="Profile picture"] file-attachment.js-upload-avatar-image '
            "input#avatar_upload[type=file]:enabled"
        )
        return [self]

    async def send_file(self, path):
        self.files.append(path)
        self.screen = "crop"

    async def snapshot(self):
        text = {
            "settings": '  - button [ref=e1] [cursor=pointer]:\n    - img "@alice" [ref=e2]\n    - generic [ref=e3]: Edit',
            "menu": '  - menuitem "Remove photo" [ref=e4]',
            "crop": '  - button "Set new profile picture" [ref=e5]',
        }[self.screen]
        refs = tuple(
            SnapshotReference("test", "test", "main", f"e{n}")
            for n in range(1, 6)
            if f"ref=e{n}]" in text
        )
        return BrowserSnapshot(text, "test", refs)

    async def click(self, reference):
        if reference.ref == "e1":
            self.screen = "menu"
            return
        assert reference.ref in ("e4", "e5")
        if reference.ref == "e4":
            assert self.dialog_handler is not None
            await self.dialog_handler(
                SimpleNamespace(type_=self.dialog_type, message=self.prompt, url=self.dialog_url)
            )
            await self.accepted.wait()
        self.writes += 1
        if not self.unconfirmed:
            self.custom = reference.ref == "e5"
            self.revision += int(not self.constant_url)
            self.screen = "saved"
        if self.dropped:
            raise TimeoutError

    def add_handler(self, event_type, handler):
        assert self.dialog_handler is None
        self.dialog_handler = handler

    def remove_handlers(self, event_type, handler):
        assert self.dialog_handler is handler
        self.dialog_handler = None

    async def send(self, action):
        assert action == "accept-confirm"
        self.accepted.set()


@pytest.fixture
def client(monkeypatch):
    native = SimpleNamespace(
        JavascriptDialogOpening=object,
        DialogType=SimpleNamespace(CONFIRM="confirm"),
        handle_java_script_dialog=lambda *, accept: "accept-confirm" if accept else "dismiss",
    )
    monkeypatch.setitem(sys.modules, "zendriver", SimpleNamespace(cdp=SimpleNamespace(page=native)))
    return SimpleNamespace(username="alice", account=None)


@pytest.fixture
def image_file(tmp_path: Path):
    filename = tmp_path / "earth.jpg"
    filename.write_bytes(b"\xff\xd8\xff\xe0test photo")
    return filename


@pytest.mark.parametrize("custom,reset", [(True, False), (False, False), (False, True)])
async def test_avatar_read_and_already_default(client, custom, reset):
    browser = AvatarBrowser(custom=custom)
    result = await avatar.profile_avatar(Page(browser), client, image=None, reset=reset)
    assert not result.changed
    assert result.operation == "avatar"
    assert result.values == {
        "custom": custom,
        "image_url": "https://avatars.githubusercontent.com/u/1?s=400&v=1",
    }
    assert browser.visits == 1 and not browser.writes and not browser.files


@pytest.mark.parametrize("custom,reset", [(False, False), (True, False), (True, True)])
async def test_avatar_persists_and_reloads(client, image_file, custom, reset):
    browser = AvatarBrowser(custom=custom)
    browser.constant_url = True
    result = await avatar.profile_avatar(
        Page(browser), client, image=None if reset else image_file, reset=reset
    )
    assert result.changed and result.values["custom"] == (not reset)
    assert browser.visits == 2 and browser.writes == 1
    assert browser.files == ([] if reset else [image_file])
    assert browser.dialog_handler is None


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("prompt", "Confirm a different action?"),
        ("dialog_type", "alert"),
        ("dialog_url", "https://github.com/other/repo/settings"),
        ("dialog_url", "https://example.test/settings/profile"),
    ],
)
async def test_avatar_reset_leaves_unrelated_browser_prompt_for_account_owner(
    client, attribute, value
):
    browser = AvatarBrowser(custom=True)
    setattr(browser, attribute, value)
    with pytest.raises(OperationError) as error:
        await avatar.profile_avatar(Page(browser), client, image=None, reset=True)
    assert error.value.code == "INTERACTION_REQUIRED"
    assert browser.dialog_handler is None and not browser.accepted.is_set() and not browser.writes


@pytest.mark.parametrize("verified", [False, True])
async def test_lost_avatar_submit_reconciles_once(client, image_file, verified):
    browser = AvatarBrowser()
    browser.dropped, browser.unconfirmed = True, not verified
    run = avatar.profile_avatar(Page(browser), client, image=image_file, reset=False)
    if verified:
        result = await run
        assert result.changed and result.values["custom"]
    else:
        with pytest.raises(OperationError) as error:
            await run
        assert error.value.code == "OUTCOME_UNKNOWN" and error.value.outcome == "unknown"
    assert browser.visits == 2 and browser.writes == 1


async def test_stale_avatar_receipt_does_not_confirm_replacement(client, image_file):
    browser = AvatarBrowser(custom=True)
    browser.dropped, browser.constant_url = True, True
    with pytest.raises(OperationError, match="did not confirm") as error:
        await avatar.profile_avatar(Page(browser), client, image=image_file, reset=False)
    assert error.value.code == "OUTCOME_UNKNOWN" and browser.writes == 1


async def test_explicit_avatar_rejection_is_verified_with_a_fresh_read(client, image_file):
    browser = AvatarBrowser()
    browser.rejected = browser.unconfirmed = True
    with pytest.raises(OperationError) as error:
        await avatar.profile_avatar(Page(browser), client, image=image_file, reset=False)
    assert error.value.code == "AVATAR_REJECTED"
    assert browser.writes == 1 and browser.visits == 2


async def test_avatar_actor_mismatch_prevents_file_selection(client, image_file):
    browser = AvatarBrowser()
    browser.login = "other"
    with pytest.raises(OperationError) as error:
        await avatar.profile_avatar(Page(browser), client, image=image_file, reset=False)
    assert error.value.code == "ACCOUNT_MISMATCH" and not browser.files


async def test_avatar_rejected_upload_stops_before_crop_submit(client, image_file):
    browser = AvatarBrowser()
    browser.bad_file = True
    with pytest.raises(OperationError) as error:
        await avatar.profile_avatar(Page(browser), client, image=image_file, reset=False)
    assert error.value.code == "INVALID_INPUT" and browser.writes == 0


async def test_avatar_invalid_inputs_before_browser(client, tmp_path, image_file):
    browser = AvatarBrowser()
    for image, reset in [(image_file, True), (tmp_path / "missing.png", False), (tmp_path, False)]:
        with pytest.raises(OperationError) as error:
            await avatar.profile_avatar(Page(browser), client, image=image, reset=reset)
        assert error.value.code == "INVALID_INPUT"
    assert browser.visits == 0
