import re
from types import SimpleNamespace

import pytest
from website_cli.browser.models import BrowserSnapshot, SnapshotReference
from website_cli.errors import OperationError

from github_cli.workflows import profile_settings as profile


class SettingsPage:
    origin = "https://github.com"
    timeout = 0.001
    labels = {
        "pronouns": "Pronouns",
        "custom": "Pronouns",
        "timezone": "Time zone",
        "show_local_time": "Display current local time",
        "private": "Make profile private and hide activity",
        "private_contributions": "Include private contributions on my profile",
        "achievements": "Show Achievements on my profile",
    }
    pronouns = ["", "they/them", "she/her", "he/him", "Custom"]
    zones = ["International Date Line West", "Hawaii", "Sapporo", "Tokyo"]
    forms = (
        (profile.EDIT, ""),
        (("private", "private_contributions"), "/set_private_contributions_preference"),
        (("achievements",), "/set_profile_badges_preference"),
    )

    def __init__(self):
        self.saved = dict(
            pronouns="she/her",
            timezone="Sapporo",
            show_local_time=True,
            private=False,
            private_contributions=False,
            achievements=True,
        )
        self.login = "alice"
        self.browser = SimpleNamespace(click=self.submit)
        self.revision = 0
        self.reads = 0
        self.submissions = []
        self.lose_reply = self.drop_submit = self.change_actor = self.ambiguous = False

    async def navigate(self, path):
        assert path == profile.SETTINGS
        self.reads += 1
        self.edited = self.saved.copy()
        self.selected_pronoun = (
            self.edited["pronouns"] if self.edited["pronouns"] in self.pronouns else "Custom"
        )

    async def state(self):
        return {"url": self.origin + profile.SETTINGS, "login": self.login}

    async def evaluate(self, expression):
        if expression == profile.SAVE_MARKER:
            return {"document": self.revision, "notice": False}
        assert expression == profile.CONTROLS
        data = {}
        for form, (keys, suffix) in enumerate(self.forms):
            for key in keys:
                data[key] = dict(
                    label=self.labels[key],
                    value=self.edited[key],
                    disabled=False,
                    visible=True,
                    form="/users/alice" + suffix,
                    submit="Update preferences" if form else "Update profile",
                    index=max(0, form - 1),
                    count=2 if form else 1,
                )
        data["pronouns"]["choices"] = [
            {"label": value or "Don't specify", "value": value} for value in self.pronouns
        ]
        data["pronouns"]["value"] = self.selected_pronoun
        data["custom"] = {
            **data["pronouns"],
            "visible": self.selected_pronoun == "Custom",
            "value": self.edited["pronouns"],
            "maxLength": 32,
        }
        data["timezone"]["choices"] = [
            {"label": "(GMT+09:00) " + value, "value": value} for value in self.zones
        ]
        data["timezone"]["visible"] = self.edited["show_local_time"]
        data["private_contributions"]["disabled"] = self.edited["private"]
        data["achievements"]["disabled"] = self.edited["private"]
        return data

    async def click(self, pattern):
        data = await self.evaluate(profile.CONTROLS)
        for key, row in data.items():
            role = "combobox" if key in ("pronouns", "timezone") else "checkbox"
            if re.search(pattern, role + ' "' + self.labels[key] + '"'):
                assert row["visible"] and not row["disabled"]
                if role == "checkbox":
                    self.edited[key] = not self.edited[key]
                else:
                    self.focused = key
                    self.choices = [o["value"] for o in row["choices"]]
                    self.index = self.choices.index(row["value"])
                return
        pytest.fail("Unexpected action")

    async def press(self, key):
        if key == "Enter":
            value = self.choices[self.index]
            self.edited[self.focused] = value
            if self.focused == "pronouns":
                self.selected_pronoun = value
            return
        self.index = {
            "Home": 0,
            "End": len(self.choices) - 1,
            "ArrowDown": self.index + 1,
            "ArrowUp": self.index - 1,
        }[key]

    async def fill(self, pattern, value):
        assert re.search(pattern, 'textbox "Pronouns"') and self.selected_pronoun == "Custom"
        self.edited["pronouns"] = value

    async def snapshot(self):
        lines = [
            '- button "Update profile" [ref=e309]',
            '- button "Update preferences" [ref=e335]',
            '- button "Update preferences" [ref=e342]',
        ]
        if self.ambiguous:
            lines.append('- button "Update preferences" [ref=e348]')
        refs = tuple(
            SnapshotReference("browser", "id", "main", re.search(r"ref=(\w+)", line)[1])
            for line in lines
        )
        return BrowserSnapshot("\n".join(lines), "id", refs)

    async def submit(self, reference):
        index = ("e309", "e335", "e342").index(reference.ref)
        keys, suffix = self.forms[index]
        self.submissions.append(suffix)
        if not self.drop_submit:
            self.saved.update({key: self.edited[key] for key in keys})
            if keys == profile.EDIT and not self.saved["show_local_time"]:
                self.saved["timezone"] = self.zones[0]
        self.revision += 1
        if self.change_actor:
            self.login = "other-owner"
        if self.lose_reply:
            raise TimeoutError


@pytest.fixture
def client(monkeypatch):
    async def protected(*args):
        pass

    monkeypatch.setattr(profile, "protected", protected)
    return SimpleNamespace(username="alice")


async def test_custom_pronouns_native_timezone_and_hidden_time(client):
    page = SettingsPage()
    page.saved["show_local_time"] = False
    result = await profile.profile_edit(
        page, client, pronouns="xe/xem", timezone="(GMT+09:00) Tokyo", show_local_time=True
    )
    assert result.changed and result.values == dict(
        pronouns="xe/xem", timezone="Tokyo", show_local_time=True
    )
    assert page.submissions == [""] and page.reads == 2
    noop = await profile.profile_edit(page, client, pronouns="xe/xem")
    assert not noop.changed and noop.values == result.values and page.submissions == [""]
    cleared = await profile.profile_edit(page, client, pronouns="")
    assert cleared.values["pronouns"] == "" and page.reads == 5


async def test_hide_local_time_reads_github_default_and_requires_show_to_set_zone(client):
    page = SettingsPage()
    hidden = await profile.profile_edit(page, client, show_local_time=False)
    assert hidden.changed and hidden.values == dict(
        pronouns="she/her", timezone="International Date Line West", show_local_time=False
    )
    read = await profile.profile_edit(page, client)
    assert not read.changed and read.values == hidden.values
    for flags in ({"timezone": "Sapporo"}, {"timezone": "Sapporo", "show_local_time": False}):
        with pytest.raises(OperationError) as caught:
            await profile.profile_edit(page, client, **flags)
        assert caught.value.code == "INVALID_INPUT"
    assert page.submissions == [""]
    restored = await profile.profile_edit(page, client, timezone="Sapporo", show_local_time=True)
    assert restored.changed and restored.values == dict(
        pronouns="she/her", timezone="Sapporo", show_local_time=True
    )


async def test_read_only_and_mutations_across_visibility_forms(client):
    page = SettingsPage()
    read = await profile.profile_visibility(page, client)
    assert not read.changed and read.values == dict(
        private=False, private_contributions=False, achievements=True
    )
    result = await profile.profile_visibility(
        page, client, private=True, private_contributions=True, achievements=False
    )
    assert result.changed and result.values == dict(
        private=True, private_contributions=True, achievements=False
    )
    assert page.submissions == [
        "/set_profile_badges_preference",
        "/set_private_contributions_preference",
    ]
    assert page.reads == 4
    restored = await profile.profile_visibility(
        page, client, private=False, private_contributions=False, achievements=True
    )
    assert restored.values == read.values
    assert page.submissions[-2:] == [
        "/set_private_contributions_preference",
        "/set_profile_badges_preference",
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timezone": "unlisted"},
        {"pronouns": "p" * 33},
        {"pronouns": "p\nq"},
        {"show_local_time": 1},
    ],
)
async def test_invalid_request_never_submits(client, kwargs):
    page = SettingsPage()
    with pytest.raises(OperationError) as caught:
        await profile.profile_edit(page, client, **kwargs)
    assert caught.value.code == "INVALID_INPUT" and not page.submissions


async def test_lost_reply_reconciled_once_and_mismatch_does_not_replay(client):
    page = SettingsPage()
    page.lose_reply = True
    changed = await profile.profile_edit(page, client, show_local_time=False)
    assert changed.values["show_local_time"] is False and page.submissions == [""]
    page.drop_submit = True
    with pytest.raises(OperationError) as caught:
        await profile.profile_edit(page, client, show_local_time=True)
    assert caught.value.code == "OUTCOME_UNKNOWN" and page.submissions == ["", ""]


async def test_ambiguous_buttons_and_actor_checks(client):
    page = SettingsPage()
    page.ambiguous = True
    with pytest.raises(OperationError) as caught:
        await profile.profile_visibility(page, client, achievements=False)
    assert caught.value.code == "UI_CHANGED" and not page.submissions
    page.ambiguous = False
    page.change_actor = True
    with pytest.raises(OperationError) as caught:
        await profile.profile_visibility(page, client, achievements=False, private=True)
    assert caught.value.code == "ACCOUNT_MISMATCH" and len(page.submissions) == 1
    with pytest.raises(OperationError) as caught:
        await profile.profile_edit(page, client, pronouns="")
    assert caught.value.code == "ACCOUNT_MISMATCH" and len(page.submissions) == 1
