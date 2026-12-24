"""Transparent field-level encryption of personal data (DPDP Rules 2025, rule 6(1)(a)).

Registered columns are written encrypted (AES-256-GCM, see crypto.py) and read back as plain text, so the rest of the
code never sees ciphertext: the ORM decrypts on load and encrypts on insert and update, then puts the plain value
back on the object. A copy of the database (or a backup) alone shows none of it.

Trade-off: an encrypted column can't be searched or sorted in SQL. That's why only data that is private and isn't
searched is encrypted (private messages and their replies, IP addresses, notification addresses, privacy requests).
Comments people posted publicly stay searchable: data a person made public themselves is outside the DPDP Act
(section 3(c)(ii)).

A JSON column is stored as {"_enc": "<token>"}.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from sqlalchemy import event
from sqlalchemy.orm.attributes import set_committed_value

from app.core import crypto

REGISTRY: dict[type, tuple[tuple[str, ...], tuple[str, ...], Callable | None]] = {}


def _enc_value(value, is_json: bool):
    if value is None:
        return None
    if is_json:
        if isinstance(value, dict) and "_enc" in value:
            return value
        if value in ([], {}):
            return value
        return {"_enc": crypto.seal(json.dumps(value).encode())}
    if crypto.is_encrypted(value) or value == "":
        return value
    return crypto.encrypt_text(str(value))


def _dec_value(value, is_json: bool):
    if value is None:
        return None
    if is_json:
        if isinstance(value, dict) and set(value) == {"_enc"}:
            try:
                return json.loads(crypto.open_sealed(value["_enc"]))
            except ValueError:
                return []
        return value
    return crypto.decrypt_text(value, default="[could not be decrypted]")


def register(model: type, fields: tuple[str, ...] = (), json_fields: tuple[str, ...] = (),
             when: Callable[[object], bool] | None = None) -> None:
    """Encrypt `fields` (text) and `json_fields` of `model`; with `when`, only on rows it accepts."""
    REGISTRY[model] = (fields, json_fields, when)

    def _decrypt(target, *_a, **_k):
        for f in fields:
            if f in target.__dict__:
                set_committed_value(target, f, _dec_value(target.__dict__[f], False))
        for f in json_fields:
            if f in target.__dict__:
                set_committed_value(target, f, _dec_value(target.__dict__[f], True))

    def _encrypt(_mapper, _conn, target):
        if when is not None and not when(target):
            return
        for f in fields:
            v = getattr(target, f, None)
            if v is not None and not crypto.is_encrypted(v):
                setattr(target, f, _enc_value(v, False))
        for f in json_fields:
            v = getattr(target, f, None)
            if v not in (None, [], {}) and not (isinstance(v, dict) and "_enc" in v):
                setattr(target, f, _enc_value(v, True))

    def _restore(_mapper, _conn, target):
        _decrypt(target)

    event.listen(model, "load", _decrypt)
    event.listen(model, "refresh", _decrypt)
    event.listen(model, "before_insert", _encrypt)
    event.listen(model, "before_update", _encrypt)
    event.listen(model, "after_insert", _restore)
    event.listen(model, "after_update", _restore)


def encrypted_row(model: type, obj) -> bool:
    spec = REGISTRY.get(model)
    return bool(spec) and (spec[2] is None or spec[2](obj))


def setup() -> None:
    """Which columns hold private personal data. Called once when the models are imported."""
    if REGISTRY:
        return
    from app.models import AuditLog, NotificationPref, RefreshToken
    from app.models.inbox import InboxItem
    from app.models.launches import ReviewInvite
    from app.models.privacy import BreachIncident, PrivacyRequest

    def private_message(i) -> bool:  # direct messages (and LinkedIn messages added by hand): not public
        return i.kind == "message" or bool((i.raw or {}).get("by_hand"))

    register(InboxItem, ("text", "reply_text", "title"), ("ai_suggestions",), when=private_message)
    register(AuditLog, ("ip_address",))
    register(RefreshToken, ("ip_address",))
    register(NotificationPref, ("target",))
    register(PrivacyRequest, ("subject", "contact", "details", "outcome"))
    register(BreachIncident, ("description", "actions"))
    register(ReviewInvite, ("name", "email"))
