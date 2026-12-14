from pathlib import Path

import pytest
from website_cli import SecretValue
from website_cli.errors import OperationError

from github_cli.delivery import deliver_token, validate_destination


def test_atomic_no_overwrite_even_after_validation(tmp_path: Path) -> None:
    path = validate_destination(tmp_path / "token")
    path.write_text("unrelated", encoding="utf-8")
    with pytest.raises(OperationError) as caught:
        deliver_token(path, SecretValue("synthetic-token-sentinel"))
    assert caught.value.code == "TOKEN_DELIVERY_FAILED"
    assert path.read_text() == "unrelated"
    assert list(tmp_path.iterdir()) == [path]


def test_explicit_delivery(tmp_path: Path) -> None:
    path = validate_destination(tmp_path / "token")
    deliver_token(path, SecretValue("synthetic-token-sentinel"))
    assert path.read_text() == "synthetic-token-sentinel\n"
    with pytest.raises(OperationError):
        validate_destination(path)
