import base64

import pytest

from github_cli.auth.totp import fresh_code, totp

SEED = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    "timestamp,expected",
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc6238_vectors(timestamp: int, expected: str) -> None:
    assert totp(SEED, timestamp, digits=8) == expected
    assert totp(SEED, timestamp) == expected[-6:]


async def test_fresh_window_waits() -> None:
    now = [58.0]
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    code = await fresh_code(SEED, clock=lambda: now[0], sleep=sleep)
    assert waits == [2.05]
    assert code == totp(SEED, 60)
