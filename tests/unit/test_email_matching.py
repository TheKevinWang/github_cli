from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from website_cli.errors import OperationError

from github_cli.mail.base import EmailChallenge, PrivateMessage, match_message, validate_link

NOW = datetime.now(UTC) - timedelta(seconds=30)
CHALLENGE = EmailChallenge("device", "alice@example.test", "alice", NOW)
MESSAGE = PrivateMessage(
    "GitHub <noreply@github.com>",
    ("alice@example.test",),
    (NOW + timedelta(seconds=1)).isoformat(),
    "Device verification code: 012345",
    "new-individual-message",
)


def test_individual_message_and_exact_newness() -> None:
    result = match_message(MESSAGE, CHALLENGE)
    assert result is not None and result.value == "012345"
    assert "012345" not in repr(result)


@pytest.mark.parametrize(
    "changes",
    [
        {"sender": "attacker@example.test"},
        {"recipients": ("someone@example.test",)},
        {"date": "Today 9:00 AM"},
        {"date": NOW.isoformat().split("+")[0]},
        {"date": (NOW - timedelta(seconds=1)).isoformat()},
        {"complete": False},
        {"body": "Device verification code: 012345 or 123456"},
        {"body": "Unrelated numeric reference 012345"},
    ],
)
def test_unsafe_evidence_not_selected(changes: dict) -> None:
    assert match_message(replace(MESSAGE, **changes), CHALLENGE) is None


def test_known_baseline_excluded() -> None:
    assert (
        match_message(MESSAGE, replace(CHALLENGE, baseline=frozenset({MESSAGE.identity}))) is None
    )


def test_address_link_association() -> None:
    challenge = replace(CHALLENGE, kind="address")
    link = "https://github.com/users/alice/emails/synthetic-confirmation/confirm_verification"
    result = match_message(replace(MESSAGE, body="Verify your email: " + link), challenge)
    assert result is not None and result.value == link
    for bad in (
        link.replace("https:", "http:"),
        link.replace("github.com", "github.com.evil.test"),
        link.replace("alice", "bob"),
        link + "?token=synthetic",
    ):
        with pytest.raises(OperationError):
            validate_link(bad, challenge)
