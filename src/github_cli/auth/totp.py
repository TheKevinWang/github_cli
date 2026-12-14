import asyncio
import base64
import binascii
import hashlib
import hmac
import struct
import time
from collections.abc import Awaitable, Callable

from ..errors import fail


def validate_secret(secret: str) -> bytes:
    try:
        if not secret or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567=" for c in secret.upper()):
            raise ValueError
        raw = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
        if len(raw) < 10:
            raise ValueError
        return raw
    except (ValueError, binascii.Error):
        raise fail("INVALID_INPUT", "Invalid authenticator data.") from None


def totp(secret: str, timestamp: float, *, digits: int = 6) -> str:
    key = validate_secret(secret)
    digest = hmac.new(key, struct.pack(">Q", int(timestamp // 30)), hashlib.sha1).digest()
    offset = digest[-1] & 15
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


async def fresh_code(
    secret: str,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    remaining = 30 - clock() % 30
    if remaining < 5:
        await sleep(remaining + 0.05)
    return totp(secret, clock())
