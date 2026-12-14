"""Explicit one-time token persistence; never replaces an existing destination."""

import os
import tempfile
from pathlib import Path

from website_cli import SecretValue

from .errors import fail


def validate_destination(path: Path) -> Path:
    path = path.absolute()
    if path.exists() or path.is_symlink() or not path.parent.is_dir():
        raise fail("INVALID_INPUT", "Token output requires a new file in an existing directory.")
    try:
        fd, name = tempfile.mkstemp(prefix=".github-probe-", dir=path.parent)
        os.close(fd)
        Path(name).unlink()
    except OSError:
        raise fail("INVALID_INPUT", "Token output directory is not writable.") from None
    return path


def deliver_token(path: Path, token: SecretValue) -> None:
    temporary: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=".github-token-", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(token.value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Hard-link publication is atomic and fails if a concurrent writer won.
        os.link(temporary, path)
    except OSError:
        raise fail(
            "TOKEN_DELIVERY_FAILED",
            "Token created but file delivery failed; recover it from the retained page.",
            unknown=True,
        ) from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
