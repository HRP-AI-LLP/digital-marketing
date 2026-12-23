"""`python -m app.cli reencrypt`: rewrite every encrypted value with the current key and format (AES-256-GCM), and
encrypt private personal data written before field encryption existed. Safe to run again: values already current are
left alone. Run it after a deploy that changes ENCRYPTION_KEY (with the old key in ENCRYPTION_KEYS_OLD)."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.core import crypto, field_crypto
from app.core.db import platform_session

log = logging.getLogger("rekey")
BATCH = 500

def _secret_columns():
    """(model, column) pairs holding encrypt_json tokens."""
    from app.models import ProviderConfig, SocialAccount, User
    from app.models.connections import Webhook
    from app.models.networks import DesignConnection

    return [(ProviderConfig, "secrets_enc"), (SocialAccount, "tokens_enc"), (DesignConnection, "tokens_enc"),
            (Webhook, "secret_enc"), (User, "totp_secret_enc")]


async def run() -> dict:
    field_crypto.setup()
    counts: dict[str, int] = {}
    for model, col in _secret_columns():
        n = offset = 0
        while True:
            async with platform_session() as s:
                rows = (await s.scalars(select(model).order_by(model.id).offset(offset).limit(BATCH))).all()
                if not rows:
                    break
                for r in rows:
                    v = getattr(r, col)
                    if v and not crypto.is_current(v):
                        new = crypto.reencrypt(v)
                        if new:
                            setattr(r, col, new)
                            n += 1
                await s.commit()
            offset += BATCH
        counts[f"{model.__tablename__}.{col}"] = n
    counts["brand_profiles.demo_secrets"] = await _brand_secrets()
    for model, (fields, json_fields, _when) in field_crypto.REGISTRY.items():
        n = offset = 0
        while True:
            async with platform_session() as s:
                rows = (await s.scalars(select(model).order_by(model.id).offset(offset).limit(BATCH))).all()
                if not rows:
                    break
                for r in rows:
                    if not field_crypto.encrypted_row(model, r):
                        continue
                    for f in (*fields, *json_fields):
                        if getattr(r, f, None) not in (None, "", [], {}):
                            flag_modified(r, f)  # written again: encrypted with the current key on flush
                            n += 1
                await s.commit()
            offset += BATCH
        counts[f"{model.__tablename__} (personal data)"] = n
    return counts


async def _brand_secrets() -> int:
    """My Products sign-in details: encrypted values inside brand settings (media → demos → secret)."""
    from app.models import BrandProfile

    n = 0
    async with platform_session() as s:
        for b in (await s.scalars(select(BrandProfile))).all():
            st = dict(b.settings or {})
            media = dict(st.get("media") or {})
            demos = [dict(d) for d in media.get("demos") or [] if isinstance(d, dict)]
            changed = False
            for d in demos:
                v = d.get("secret")
                if v and not crypto.is_current(v):
                    new = crypto.reencrypt(v)
                    if new:
                        d["secret"], changed = new, True
                        n += 1
            if changed:
                b.settings = {**st, "media": {**media, "demos": demos}}
        await s.commit()
    return n
