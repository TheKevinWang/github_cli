import re
from dataclasses import dataclass, field
from pathlib import Path

from website_cli import SecretValue, SuppliedAccount
from website_cli.errors import OperationError

from .auth.totp import validate_secret
from .errors import fail

USERNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")


@dataclass(frozen=True)
class GitHubAccountRecord:
    username: str
    email: str
    password: SecretValue = field(repr=False)
    totp_secret: SecretValue | None = field(default=None, repr=False)

    def to_supplied_account(self) -> SuppliedAccount:
        secrets = {"password": self.password, "email": SecretValue(self.email)}
        if self.totp_secret is not None:
            secrets["totp"] = self.totp_secret
        key = self.username.casefold()
        return SuppliedAccount("github", key, self.username, key, secrets)


def load_accounts(path: Path) -> list[GitHubAccountRecord]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise fail("INVALID_INPUT", "Cannot read the account file.") from None
    rows: list[GitHubAccountRecord] = []
    keys: set[str] = set()
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            username, email, rest = line.split(":", 2)
            password, seed = rest.rsplit(":", 1)
            username, email, seed = username.strip(), email.strip(), seed.strip()
            if not USERNAME.fullmatch(username) or not re.fullmatch(
                r"[^\s@]+@[^\s@]+\.[^\s@]+", email
            ):
                raise ValueError
            if not password or username.casefold() in keys:
                raise ValueError
            if seed:
                validate_secret(seed)
        except (ValueError, OperationError):
            # No parser exception or input values may escape this boundary.
            raise fail("INVALID_INPUT", f"Invalid account record on line {number}.") from None
        keys.add(username.casefold())
        rows.append(
            GitHubAccountRecord(
                username, email, SecretValue(password), SecretValue(seed.upper()) if seed else None
            )
        )
    if not rows:
        raise fail("INVALID_INPUT", "The account file contains no records.")
    return rows


def select_account(rows: list[GitHubAccountRecord], username: str | None) -> GitHubAccountRecord:
    if username is None and len(rows) == 1:
        return rows[0]
    matches = [
        r for r in rows if username is not None and r.username.casefold() == username.casefold()
    ]
    if len(matches) != 1:
        raise fail("INVALID_INPUT", "Select one account with --account USERNAME.")
    return matches[0]
