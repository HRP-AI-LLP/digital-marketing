"""Voice jobs: a preview line in a custom voice, made in the background (the first one after a change can take
minutes on the computer, longer than the web's proxy lets a request run)."""

from __future__ import annotations

import uuid

from app.models import VoiceProfile
from app.services import voice_clone
from app.services.jobs import JobContext, PermanentError, handler


@handler("voice.preview")
async def make_preview(ctx: JobContext) -> dict:
    p = ctx.payload or {}
    prof = await ctx.session.get(VoiceProfile, uuid.UUID(str(p.get("voice_id"))))
    if prof is None:
        raise PermanentError("The voice no longer exists.")
    await ctx.progress("Speaking… (the first line after a change can take a few minutes: the computer picks her clips "
                       "and loads the model)")
    try:
        data, media_type = await voice_clone.make_preview(ctx.session, prof, str(p.get("text") or ""),
                                                         bool(p.get("as_video")), p.get("engine"))
    except voice_clone.VoiceError as e:
        raise PermanentError(str(e)) from None
    rel = voice_clone._store(prof.organization_id, data, "preview")
    return {"path": rel, "media_type": media_type}
