"""Encrypted storage for synced texts, contacts and calls.

Files are encrypted with a random key that lives in the login keyring, which the
login password unlocks. Without the keyring nothing is written: never plain text.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

RUNTIME = Path(f"/run/user/{os.getuid()}")  # in memory, only readable by this user
_ATTRS = {"application": "phone-dock", "purpose": "cache-key"}
_lock = threading.Lock()
_key: bytes | None = None


def _keyring_key() -> bytes | None:
    import secretstorage

    conn = secretstorage.dbus_init()
    try:
        col = secretstorage.get_default_collection(conn)
        if col.is_locked():
            return None  # never make a second key just because the keyring is locked
        for item in col.search_items(_ATTRS):
            return item.get_secret()
        key = Fernet.generate_key()
        col.create_item("Phone Dock saved messages", _ATTRS, key, replace=False)
        return key
    finally:
        conn.close()


def _cipher() -> Fernet | None:
    global _key
    with _lock:
        if _key is None:
            try:
                _key = _keyring_key()
            except Exception:
                _key = None
        return Fernet(_key) if _key else None


def save(path: Path, data: bytes) -> bool:
    box = _cipher()
    if not box:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(box.encrypt(data))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    return True


def load(path: Path) -> bytes | None:
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    box = _cipher()
    if not box:
        return None
    try:
        return box.decrypt(blob)
    except InvalidToken:
        return None


def absorb(plain: Path, target: Path) -> bool:
    """Encrypt a readable file into target; remove the original only once the copy opens correctly."""
    try:
        data = plain.read_bytes()
        newer = not target.exists() or plain.stat().st_mtime >= target.stat().st_mtime
    except OSError:
        return False
    if newer and not (save(target, data) and load(target) == data):
        return False
    if not newer and load(target) is None:
        return False
    with open(plain, "r+b") as f:
        f.write(bytes(len(data)))
        f.flush()
        os.fsync(f.fileno())
    plain.unlink()
    return True
