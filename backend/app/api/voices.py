"""Custom voices (Settings → Voice): a real person's voice, cloned with their consent, for every voice-over."""
from __future__ import annotations

import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.core.deps import Context, require
from app.models import Organization, SocialAccount, VoiceProfile
from app.services import audit, voice_clone

router = APIRouter(prefix="/voices", tags=["voices"])


async def _get(ctx: Context, vid: uuid.UUID) -> VoiceProfile:
    prof = await ctx.session.get(VoiceProfile, vid)
    if prof is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Voice not found.")
    return prof


async def _company(ctx: Context) -> str:
    org = await ctx.session.get(Organization, ctx.org_id) if ctx.org_id else None
    return org.name if org else "our company"


@router.get("")
async def overview(speaker: str | None = None, ctx: Context = Depends(require("integration.view"))):
    profs = (await ctx.session.scalars(select(VoiceProfile).order_by(VoiceProfile.created_at))).all()
    srv = await voice_clone.server(ctx.session)
    # the script carries {speaker} where the name goes: the page fills it in as you type (no reload per keystroke)
    name = speaker or "{speaker}"
    org = await ctx.session.get(Organization, ctx.org_id) if ctx.org_id else None
    accounts = (await ctx.session.scalars(select(SocialAccount).order_by(SocialAccount.platform))).all()
    by_account = ((org.publishing or {}).get("voices") or {}) if org is not None else {}
    return {"voices": [voice_clone.public(p) for p in profs], "script": voice_clone.script(name, await _company(ctx)),
            "accounts": [{"id": str(a.id), "platform": a.platform, "name": a.name,
                          "voice": by_account.get(str(a.id)) or "default"}
                         for a in accounts if a.platform not in ("google", "meta", "linkedin")],
            "tips": voice_clone.TIPS, "server": {"connected": srv is not None, "name": srv.name if srv else None},
            "min_seconds": voice_clone.MIN_SPEECH_S, "good_seconds": voice_clone.GOOD_SPEECH_S}


class VoiceIn(BaseModel):
    speaker_name: str = Field(min_length=1, max_length=120)
    name: str | None = Field(None, max_length=120)
    consent: bool = False  # the speaker agreed and will read the consent statement on the recording


@router.post("", status_code=201)
async def create(body: VoiceIn, ctx: Context = Depends(require("integration.manage"))):
    if not body.consent:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Confirm that the speaker has agreed to have her voice copied. She also reads the consent "
                            "statement at the start of the recording.")
    speaker = body.speaker_name.strip()
    prof = VoiceProfile(organization_id=ctx.org_id, speaker_name=speaker, name=(body.name or f"{speaker}'s voice").strip(),
                        consent_by=ctx.user.id, consent_at=datetime.now(UTC),
                        consent_text=voice_clone.consent_statement(speaker, await _company(ctx)),
                        created_by=ctx.user.id, samples=[], analysis={})
    ctx.session.add(prof)
    await ctx.session.flush()
    audit.record(ctx.session, action="voice.created", organization_id=ctx.org_id, actor=ctx.user, entity_type="voice",
                 entity_id=prof.id, summary=f"Started a custom voice for {speaker} (consent confirmed)", ip=ctx.ip)
    await ctx.session.commit()
    return voice_clone.public(prof)


@router.post("/{vid}/recordings")
async def add_recording(vid: uuid.UUID, file: UploadFile = File(...), ctx: Context = Depends(require("integration.manage"))):
    prof = await _get(ctx, vid)
    data = await file.read()
    try:
        sample = await voice_clone.add_recording(ctx.session, prof, data, file.filename or "recording.webm")
    except voice_clone.VoiceError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    audit.record(ctx.session, action="voice.recording_added", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="voice", entity_id=prof.id,
                 summary=f"Added a {sample['speech_seconds']:.0f}s recording to {prof.name}", ip=ctx.ip)
    await ctx.session.commit()
    return {"recording": {k: sample[k] for k in ("id", "name", "seconds", "speech_seconds", "analysis")},
            "voice": voice_clone.public(prof)}


@router.get("/{vid}/recordings/{sid}/audio")
async def recording_audio(vid: uuid.UUID, sid: str, version: Literal["after", "before"] = "after",
                          ctx: Context = Depends(require("integration.manage"))):
    """A recording after noise cancellation (what the voice is made from), or before it (as recorded)."""
    prof = await _get(ctx, vid)
    s = next((x for x in prof.samples or [] if x.get("id") == sid), None)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Recording not found.")
    path = s.get("raw_path") if version == "before" else s["path"]
    if not path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This recording was saved before the original was kept.")
    return Response(voice_clone.load(path, "sample"), media_type="audio/wav",
                    headers={"Cache-Control": "no-store"})


@router.delete("/{vid}/recordings/{sid}")
async def delete_recording(vid: uuid.UUID, sid: str, ctx: Context = Depends(require("integration.manage"))):
    prof = await _get(ctx, vid)
    try:
        voice_clone.remove_recording(prof, sid)
        await voice_clone.rebuild(prof)
    except voice_clone.VoiceError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
    if prof.status != "ready":
        prof.is_default = False
    await ctx.session.commit()
    return voice_clone.public(prof)


class VoiceUpdate(BaseModel):
    name: str | None = Field(None, max_length=120)
    is_default: bool | None = None
    when_offline: Literal["wait", "standard"] | None = None
    enabled: bool | None = None


@router.put("/{vid}")
async def update_voice(vid: uuid.UUID, body: VoiceUpdate, ctx: Context = Depends(require("integration.manage"))):
    prof = await _get(ctx, vid)
    if body.name:
        prof.name = body.name.strip()
    if body.when_offline:
        prof.when_offline = body.when_offline
    if body.enabled is not None:
        if body.enabled:
            prof.status = "ready" if prof.reference_path else "recording"
        else:
            prof.status, prof.is_default = "disabled", False
    if body.is_default is not None:
        if body.is_default:
            if prof.status != "ready":
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "This voice needs more recordings before it can be used.")
            await ctx.session.execute(update(VoiceProfile).where(VoiceProfile.id != prof.id).values(is_default=False))
        prof.is_default = body.is_default
        audit.record(ctx.session, action="voice.default", organization_id=ctx.org_id, actor=ctx.user, entity_type="voice",
                     entity_id=prof.id, ip=ctx.ip,
                     summary=(f"{prof.name} now speaks every voice-over" if body.is_default
                              else f"{prof.name} no longer speaks the voice-overs"))
    await ctx.session.commit()
    return voice_clone.public(prof)


class PreviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    as_video: bool = False  # mixed and encoded the way a video plays it (soft music under the voice)


@router.post("/{vid}/preview")
async def preview(vid: uuid.UUID, body: PreviewIn, ctx: Context = Depends(require("integration.manage"))):
    """Hear the voice say a line (straight from the voice server)."""
    prof = await _get(ctx, vid)
    cfg = await voice_clone.server(ctx.session)
    if cfg is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Connect the voice server first (Settings → Integrations → "
                                                         "Your computer's helper).")
    from app.services.tts import speakable

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "preview.wav"
        try:
            await voice_clone.speak(cfg, prof, speakable(body.text) if body.as_video else body.text, out)
        except voice_clone.VoiceError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e
        if body.as_video:
            from app.services.media import music_files

            files = music_files()
            m4a = Path(tmp) / "in-video.m4a"
            await voice_clone.as_in_video(out, m4a, files[0] if files else None)
            return Response(m4a.read_bytes(), media_type="audio/mp4", headers={"Cache-Control": "no-store"})
        return Response(out.read_bytes(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.delete("/{vid}")
async def delete_voice(vid: uuid.UUID, ctx: Context = Depends(require("integration.manage"))):
    """Deletes the voice and every recording of it (also what to do when the speaker withdraws consent)."""
    prof = await _get(ctx, vid)
    voice_clone.delete_files(prof)
    audit.record(ctx.session, action="voice.deleted", organization_id=ctx.org_id, actor=ctx.user, entity_type="voice",
                 entity_id=prof.id, summary=f"Deleted {prof.name} and its recordings", ip=ctx.ip)
    await ctx.session.delete(prof)
    await ctx.session.commit()
    return {"deleted": True}


class AssignIn(BaseModel):
    accounts: dict[str, str]  # account id -> voice id | "standard" | "default"


@router.post("/assignments")
async def assign(body: AssignIn, ctx: Context = Depends(require("integration.manage"))):
    """Which voice speaks each social account's posts (a course's own choice comes first)."""
    org = await ctx.session.get(Organization, ctx.org_id)
    ids = {str(p.id) for p in (await ctx.session.scalars(select(VoiceProfile))).all()}
    accs = {str(a.id) for a in (await ctx.session.scalars(select(SocialAccount))).all()}
    clean = {}
    for acc, v in body.accounts.items():
        if acc not in accs:
            continue
        if v not in ("standard", "default") and v not in ids:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "That voice doesn't exist.")
        if v != "default":
            clean[acc] = v
    org.publishing = {**(org.publishing or {}), "voices": clean}
    audit.record(ctx.session, action="voice.assigned", organization_id=ctx.org_id, actor=ctx.user, entity_type="voice",
                 summary="Changed which voice speaks each account's posts", ip=ctx.ip)
    await ctx.session.commit()
    return {"accounts": clean}
