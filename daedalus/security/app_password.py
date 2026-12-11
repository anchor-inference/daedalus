"""The app password: the first factor of a sign-in that arrives from outside this computer.

Kept as scrypt (RFC 7914) at a cost that takes a modern machine around a tenth of a second and 32 MiB,
so a copy of the database leaves a guesser at a few guesses a second per core. The digest is sealed under
the operator secrets' key as well (:mod:`daedalus.stores.remote_access`), so the database alone does not
even give the guesser the digest to work on. A password is never the whole way in: the TOTP code is asked
for with it, every time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

MIN_LENGTH = 10
MAX_LENGTH = 256
"""A bound on what scrypt is handed, so a megabyte of password costs nothing to refuse."""
N, R, P = 2**15, 8, 1
SALT_BYTES = 16
KEY_BYTES = 32
MAX_MEMORY = 64 * 1024 * 1024
"""OpenSSL refuses scrypt above 32 MiB by default, which is exactly what N=2**15, r=8 needs; the bound is raised to say so."""


class PasswordError(ValueError):
    """A password refused in words the operator can act on."""


def check_shape(password: str) -> None:
    if len(password) < MIN_LENGTH:
        raise PasswordError(f"the password needs at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        raise PasswordError(f"the password may have at most {MAX_LENGTH} characters")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=MAX_MEMORY, dklen=KEY_BYTES)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def digest(password: str) -> str:
    """``scrypt$n$r$p$salt$key``: the parameters travel with the digest, so raising the cost later does
    not strand a password set under the old one."""
    check_shape(password)
    salt = secrets.token_bytes(SALT_BYTES)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(_derive(password, salt, N, R, P))}"


def matches(password: str, stored: str) -> bool:
    """Whether ``password`` is the one ``stored`` was made from. A malformed digest matches nothing."""
    if not password or len(password) > MAX_LENGTH:
        return False
    try:
        kind, n, r, p, salt, key = stored.split("$")
        if kind != "scrypt":
            return False
        return hmac.compare_digest(_derive(password, _unb64(salt), int(n), int(r), int(p)), _unb64(key))
    except (ValueError, TypeError):
        return False


__all__ = ["MAX_LENGTH", "MIN_LENGTH", "PasswordError", "check_shape", "digest", "matches"]
