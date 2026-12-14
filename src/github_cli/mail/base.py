import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parseaddr, parsedate_to_datetime
from typing import Literal, Protocol
from urllib.parse import unquote, urlsplit

from website_cli import SecretValue

from ..errors import fail


@dataclass(frozen=True)
class EmailChallenge:
    kind: Literal["device", "address"]
    recipient: str
    username: str
    requested_at: datetime
    baseline: frozenset[str] = frozenset()


@dataclass(frozen=True)
class PrivateMessage:
    sender: str
    recipients: tuple[str, ...]
    date: str
    body: str = field(repr=False)
    identity: str = ""
    complete: bool = True


class EmailVerifier(Protocol):
    async def verify(
        self, challenge: EmailChallenge, *, deadline: float, poll_interval: float
    ) -> SecretValue: ...


def absolute_date(value: str) -> datetime | None:
    try:
        result = parsedate_to_datetime(value)
    except (ValueError, TypeError, IndexError):
        try:
            result = datetime.fromisoformat(value)
        except ValueError:
            return None
    if result.tzinfo is None:
        return None
    return result.astimezone(UTC)


def validate_link(link: str, challenge: EmailChallenge) -> str:
    parts = urlsplit(link)
    if (
        parts.scheme != "https"
        or parts.netloc != "github.com"
        or parts.username
        or parts.fragment
        or parts.query
        or not re.fullmatch(
            r"/users/" + re.escape(challenge.username) + r"/emails/[^/]+/confirm_verification",
            unquote(parts.path),
            re.I,
        )
    ):
        raise fail(
            "INTERACTION_REQUIRED", "Email verification link association could not be established."
        )
    return parts.path


def match_message(message: PrivateMessage, challenge: EmailChallenge) -> SecretValue | None:
    sender = parseaddr(message.sender)[1].casefold()
    recipients = {parseaddr(value)[1].casefold() for value in message.recipients}
    stamp = absolute_date(message.date)
    if (
        not message.complete
        or sender not in {"noreply@github.com", "support@github.com"}
        or challenge.recipient.casefold() not in recipients
        or message.identity in challenge.baseline
        or stamp is None
        or stamp < challenge.requested_at
        or stamp > datetime.now(UTC)
    ):
        return None
    body = message.body
    if challenge.kind == "device":
        if not re.search(
            r"(device|sign.in|login).{0,100}(verification|code)|verification.{0,60}code",
            body,
            re.I | re.S,
        ):
            return None
        codes = set(re.findall(r"(?<![\d])\d{6}(?![\d])", body))
        return SecretValue(codes.pop()) if len(codes) == 1 else None
    if not re.search(r"verif.{0,40}email|email.{0,40}verif", body, re.I | re.S):
        return None
    links = set(re.findall(r"https://github\.com/[^\s<>\"']+", body))
    validated = []
    for link in links:
        try:
            validate_link(link, challenge)
            validated.append(link)
        except Exception:
            pass
    return SecretValue(validated[0]) if len(validated) == 1 else None
