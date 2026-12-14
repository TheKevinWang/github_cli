"""Exercise the released Chrome plugin against an inline, offline settings form."""

import os
from urllib.parse import quote

import pytest
from website_cli.browser.models import BrowserOptions
from website_cli.errors import OperationError

from github_cli.site import Page


@pytest.mark.skipif(
    os.environ.get("WEBSITE_CLI_TEST_BROWSERS") != "1", reason="opt in to installed browsers"
)
async def test_chrome_settings_snapshot_actions_and_stale_targets(tmp_path):
    plugin = pytest.importorskip("website_cli_zendriver")
    markup = """<main><button>Outside</button><dialog open aria-label="Edit profile">
    <h2>Profile</h2><label>Name<textarea>Previous</textarea></label>
    <label>Color<input id="color" value="abc"></label>
    <label>Upload<input type="file" id="file"></label>
    <label><input type="checkbox" checked>Visible</label><button disabled>Remove</button>
    <button id="save" onpointerdown="this.dataset.pointer=event.isTrusted"
    onclick="this.textContent='Saved'">Save</button></dialog></main>"""
    handle = await plugin.ZendriverBackend().open(
        BrowserOptions(
            headless=True,
            profile=str(tmp_path / "profile"),
            route_intent="direct",
            executable_path=os.environ.get("WEBSITE_CLI_TEST_CHROME_EXECUTABLE"),
            launch_arguments=("--disable-background-networking",),
        )
    )
    try:
        await handle.navigate("data:text/html," + quote(markup))
        page = Page(handle)
        page.enable_feature_actions()
        snap = await page.snapshot()
        assert 'dialog "Edit profile"' in snap.text and 'heading "Profile" [level=2]' in snap.text
        assert (
            'checkbox "Visible" [checked]' in snap.text
            and 'button "Remove" [disabled]' in snap.text
        )
        await page.fill(r'textbox "Name"', "Updated résumé")
        assert await page.evaluate("document.querySelector('textarea').value") == "Updated résumé"
        await page.click(r'textbox "Color"')
        await page.press("Control+a")
        await page.press("4")
        await page.press("Shift+Tab")
        assert await page.evaluate("document.querySelector('#color').value") == "4"
        assert await page.evaluate("document.activeElement.tagName") == "TEXTAREA"
        upload = page.reference(await page.snapshot(), r'button "Upload"')
        assert upload
        image = tmp_path / "image.png"
        image.write_bytes(b"fixture")
        await page.browser.upload(upload, [image])
        assert await page.evaluate("document.querySelector('#file').files[0].name") == "image.png"
        save = page.reference(await page.snapshot(), r'button "Save"')
        assert save
        await page.evaluate(
            "document.querySelector('#save').replaceWith(document.querySelector('#save').cloneNode(true));true"
        )
        with pytest.raises(OperationError) as error:
            await page.browser.click(save)
        assert error.value.code == "STALE_REFERENCE"
        await page.click(r'button "Save"')
        assert await page.evaluate("document.querySelector('#save').textContent") == "Saved"
        assert await page.evaluate("document.querySelector('#save').dataset.pointer") == "true"
    finally:
        assert await handle.stop_owned()
