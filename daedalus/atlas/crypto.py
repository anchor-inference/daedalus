"""Fernet encryption helpers for Atlas Telegram sessions and Google browser-session state.

Keys live in ``secrets_dir / "atlas-fernet.key"`` with mode ``0o600`` created exclusively via
``os.open(..., O_EXCL)``. Existing unreadable or corrupt key files raise ``AtlasCryptoError``
and are never overwritten automatically, because replacing a key would silently orphan stored
credentials.

A key file that is missing is not corrupt: a new key is made, and everything sealed with the old one
then fails to open with ``AtlasCryptoError``. The callers treat that as a session to sign in again;
nothing here can tell a first start from a lost key.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

KEY_FILE = "atlas-fernet.key"

_KEY_LOCK = threading.Lock()

logger = logging.getLogger(__name__)


class AtlasCryptoError(ValueError):
    """Raised when the Atlas encryption key is corrupt or a sealed payload fails verification."""


def key_path_for(secrets_dir: Path) -> Path:
    """Return the canonical Atlas Fernet key path inside ``secrets_dir``."""
    return secrets_dir / KEY_FILE


def _validate_fernet_key(raw: bytes, path: Path) -> Fernet:
    key = raw.strip()
    if not key:
        raise AtlasCryptoError(f"Atlas key file at {path} is empty")
    try:
        return Fernet(key)
    except (ValueError, TypeError) as exc:
        raise AtlasCryptoError(f"Atlas key file at {path} is not a valid Fernet key") from exc


def _tighten(path: Path) -> None:
    """Take group and other access off a key file that has it.

    The key was created ``0o600`` but never checked again: a copy restored from a backup, or a secrets
    folder synced through a tool that resets modes, left it readable by every account on the machine,
    and the key opens every stored Telegram session.
    """
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            path.chmod(mode & 0o700)
            logger.warning("Atlas key file %s was readable by others (mode %o); restricted it to its owner", path, mode)
    except OSError:
        logger.warning("Could not check the mode of the Atlas key file %s", path, exc_info=True)


def load_fernet_key(path: Path) -> bytes:
    """Read or exclusively create a ``0o600`` Fernet key at ``path`` without overwriting invalid data."""
    with _KEY_LOCK:
        try:
            existing = path.read_bytes()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            _validate_fernet_key(existing, path)
            _tighten(path)
            return existing.strip()

        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            path.parent.chmod(0o700)

        key = Fernet.generate_key()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileExistsError:
            reread = path.read_bytes()
            _validate_fernet_key(reread, path)
            _tighten(path)
            return reread.strip()

        try:
            with os.fdopen(descriptor, "wb") as handle:
                with contextlib.suppress(OSError):
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(key)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return key


class AtlasCipher:
    """Lazy-initialized Fernet cipher bound to a specific key file path."""

    def __init__(self, key_path: Path) -> None:
        self.key_path = key_path
        self._fernet: Fernet | None = None

    def _cipher(self) -> Fernet:
        if self._fernet is None:
            self._fernet = Fernet(load_fernet_key(self.key_path))
        return self._fernet

    def seal_bytes(self, data: bytes) -> bytes:
        return self._cipher().encrypt(data)

    def unseal_bytes(self, token: bytes) -> bytes:
        try:
            return self._cipher().decrypt(token)
        except (InvalidToken, TypeError, ValueError) as exc:
            raise AtlasCryptoError("Failed to decrypt Atlas payload") from exc

    def seal_text(self, text: str) -> str:
        return self.seal_bytes(text.encode("utf-8")).decode("ascii")

    def unseal_text(self, token: str | bytes) -> str:
        raw_token = token.encode("ascii") if isinstance(token, str) else token
        try:
            return self.unseal_bytes(raw_token).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AtlasCryptoError("Decrypted Atlas payload is not valid UTF-8") from exc


def seal_bytes(data: bytes, key_path: Path) -> bytes:
    return AtlasCipher(key_path).seal_bytes(data)


def unseal_bytes(token: bytes, key_path: Path) -> bytes:
    return AtlasCipher(key_path).unseal_bytes(token)


def seal_text(text: str, key_path: Path) -> str:
    return AtlasCipher(key_path).seal_text(text)


def unseal_text(token: str | bytes, key_path: Path) -> str:
    return AtlasCipher(key_path).unseal_text(token)
