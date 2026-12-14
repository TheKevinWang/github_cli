from pathlib import Path

import pytest
from website_cli.errors import OperationError

from github_cli.accounts import load_accounts, select_account


def test_password_colons_whitespace_bom_and_empty_seed(tmp_path: Path) -> None:
    path = tmp_path / "accounts.txt"
    path.write_text("\ufeff\n Alice : alice@example.test : p:a:ss :\n", encoding="utf-8")
    row = select_account(load_accounts(path), None)
    assert row.password.value == " p:a:ss "
    assert row.totp_secret is None
    assert row.to_supplied_account().session == "alice"


@pytest.mark.parametrize(
    "text",
    [
        "alice:a@example.test:password",
        "alice:a@example.test:p:bad!",
        "alice:a@example.test:p:\nALICE:b@example.test:q:",
        "bad:name:a@example.test:password:",
        "",
    ],
)
def test_inventory_rejected_without_source_values(tmp_path: Path, text: str) -> None:
    path = tmp_path / "accounts.txt"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(OperationError) as caught:
        load_accounts(path)
    assert caught.value.code == "INVALID_INPUT"
    assert "password" not in str(caught.value)
    assert "example.test" not in str(caught.value)


def test_multiple_requires_selection(tmp_path: Path) -> None:
    path = tmp_path / "accounts.txt"
    path.write_text("alice:a@example.test:p:\nbob:b@example.test:q:", encoding="utf-8")
    rows = load_accounts(path)
    with pytest.raises(OperationError):
        select_account(rows, None)
    assert select_account(rows, "BOB").username == "bob"
