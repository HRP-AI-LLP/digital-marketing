"""Encryption at rest for secrets and personal data (API keys, OAuth tokens, private messages, IP addresses…).

New values are sealed with AES-256-GCM (authenticated encryption): ``v2.<key id>.<base64url(nonce | ciphertext | tag)>``.
Values written before (Fernet: AES-128-CBC + HMAC) are still read, and ``python -m app.cli reencrypt`` rewrites them.

Keys:
- ENCRYPTION_KEY is the current key (a Fernet key: 32 random bytes, base64url). When empty, one is derived from
  SECRET_KEY. The AES-256 key is derived from it with HKDF-SHA256, so the same setting serves both formats.
- ENCRYPTION_KEYS_OLD (comma separated) holds earlier keys during a rotation: they are only used to read. Rotate by
  moving the current key into ENCRYPTION_KEYS_OLD, setting a new ENCRYPTION_KEY, then running ``reencrypt``.

The keys live outside the database (Secret Manager in the cloud), so a copy of the database alone discloses nothing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

PREFIX = "v2."
_INFO = b"hrp-dm:aes-256-gcm:v2"


class _Key:
    def __init__(self, material: bytes):
        self.fernet = Fernet(base64.urlsafe_b64encode(material))
        self.aes = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(material)
        self.kid = hashlib.sha256(self.aes).hexdigest()[:8]
        self.gcm = AESGCM(self.aes)


def _material(fernet_key: str) -> bytes:
    raw = base64.urlsafe_b64decode(fernet_key.strip().encode() + b"=" * (-len(fernet_key.strip()) % 4))
    if len(raw) != 32:
        raise ValueError("ENCRYPTION_KEY must be a Fernet key (32 bytes, base64url)")
    return raw


@lru_cache
def _keys() -> tuple[_Key, ...]:
    """The current key first, then the old ones (read only)."""
    return keys_for(get_settings())


def keys_for(s) -> tuple[_Key, ...]:
    """The keys of one Settings object (config.py opens storage/_cloud/shared.sealed with these while it builds
    the settings, before get_settings() exists)."""
    if s.encryption_key:
        current = _material(s.encryption_key)
    else:
        current = hashlib.sha256(("dm-secrets:" + s.secret_key).encode()).digest()
    keys = [_Key(current)]
    for old in (getattr(s, "encryption_keys_old", "") or "").split(","):
        if old.strip():
            try:
                k = _Key(_material(old))
            except ValueError:
                continue
            if all(k.kid != x.kid for x in keys):
                keys.append(k)
    return tuple(keys)


def reset_keys() -> None:
    """After changing the key settings (tests, rotation)."""
    _keys.cache_clear()


def current_kid() -> str:
    return _keys()[0].kid


# ----------------------------------------------------------------------------- bytes / text
def seal(data: bytes, context: str = "") -> str:
    k = _keys()[0]
    nonce = os.urandom(12)
    ct = k.gcm.encrypt(nonce, data, context.encode() or None)
    return f"{PREFIX}{k.kid}.{base64.urlsafe_b64encode(nonce + ct).decode().rstrip('=')}"


def current_key_text(s) -> str:
    """The current key of a Settings object as a Fernet key string (derived from SECRET_KEY when not set)."""
    if s.encryption_key:
        return s.encryption_key.strip()
    return base64.urlsafe_b64encode(hashlib.sha256(("dm-secrets:" + s.secret_key).encode()).digest()).decode()


def seal_with(s, data: bytes, context: str = "") -> str:
    """seal() with the current key of the given Settings object."""
    k = keys_for(s)[0]
    nonce = os.urandom(12)
    ct = k.gcm.encrypt(nonce, data, context.encode() or None)
    return f"{PREFIX}{k.kid}.{base64.urlsafe_b64encode(nonce + ct).decode().rstrip('=')}"


def open_sealed_with(s, token: str, context: str = "") -> bytes:
    """open_sealed() with the keys of the given Settings object."""
    _, kid, body = token.split(".", 2)
    blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    for k in sorted(keys_for(s), key=lambda k: k.kid != kid):
        try:
            return k.gcm.decrypt(blob[:12], blob[12:], context.encode() or None)
        except InvalidTag:
            continue
    raise ValueError("can't be decrypted with these keys")


def open_sealed(token: str, context: str = "") -> bytes:
    """Raises ValueError when the value can't be decrypted with any known key."""
    if token.startswith(PREFIX):
        try:
            _, kid, body = token.split(".", 2)
            blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        except ValueError as e:
            raise ValueError("not an encrypted value") from e
        keys = sorted(_keys(), key=lambda k: k.kid != kid)  # the named key first, then the rest
        for k in keys:
            try:
                return k.gcm.decrypt(blob[:12], blob[12:], context.encode() or None)
            except InvalidTag:
                continue
        raise ValueError("encrypted with an unknown key")
    for k in _keys():  # written before v2 (Fernet)
        try:
            return k.fernet.decrypt(token.encode())
        except InvalidToken:
            continue
    raise ValueError("encrypted with an unknown key")


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and (value.startswith(PREFIX) or value.startswith("gAAAAA"))


def is_current(token: str | None) -> bool:
    """Written with the current key and format (nothing for reencrypt to do)."""
    return bool(token) and token.startswith(f"{PREFIX}{current_kid()}.")


def encrypt_text(value: str | None, context: str = "") -> str | None:
    if value is None or value == "":
        return value
    return seal(value.encode("utf-8"), context)


def decrypt_text(token: str | None, context: str = "", default: str | None = None) -> str | None:
    """Plain text back; a value that isn't encrypted is returned as is (rows written before encryption)."""
    if not token or not is_encrypted(token):
        return token
    try:
        return open_sealed(token, context).decode("utf-8")
    except ValueError:
        return default


# ----------------------------------------------------------------------------- JSON secrets
def encrypt_json(data: dict | None) -> str | None:
    if not data:
        return None
    return seal(json.dumps(data).encode())


def decrypt_json(token: str | None) -> dict:
    if not token:
        return {}
    try:
        return json.loads(open_sealed(token))
    except ValueError:
        return {}


def reencrypt(token: str | None, context: str = "") -> str | None:
    """The same value sealed with the current key and format (None when it can't be read)."""
    if not token or is_current(token):
        return token
    try:
        return seal(open_sealed(token, context), context)
    except ValueError:
        return None


# ----------------------------------------------------------------------------- masking
def mask(value: str | None) -> str | None:
    """Show only the last 4 characters of a secret."""
    if not value:
        return None
    return "•" * 6 + value[-4:] if len(value) > 6 else "•" * len(value)
