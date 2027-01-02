"""Kids Social characters: the organisation's library of recurring characters, reusable in any series or episode.

Every character keeps three things the same wherever it appears:
- its look: a fixed English description, plus a reference picture made once on the computer's GPU (ComfyUI) and used
  to draw it in every scene (see kids_anim: with a reference-aware picture model the scene is composed from it);
- its voice: a voice type (little girl, little boy, grandpa, tiny creature, ...) spoken by the free standard voices
  with the character's own pitch, or a custom voice (cloned with consent) chosen for it. Two characters in one video
  never share the same voice: a clash is shifted in pitch;
- its personality, given to the script writer so it speaks and behaves the same.

A series lists its cast as [{"id": "<character id>", "name": "..."}] (the name is only a label). Older series kept
their characters inline ({"name", "look", "personality"}): they're moved into the library the first time they're read.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KidsCharacter, KidsSeries

log = logging.getLogger(__name__)

CHARACTER_KINDS = ("animal", "human", "toy", "creature")

# voice type → label and, per language, (standard voice, pitch Hz, rate %). Free Edge voices; the pitch makes a child,
# a tiny creature or a big gentle animal out of the same few voices.
VOICE_TYPES: dict[str, dict] = {
    "little_girl": {"label": "Little girl", "en": ("en-US-AnaNeural", 0, 0), "hi": ("hi-IN-SwaraNeural", 40, 5)},
    "little_boy": {"label": "Little boy", "en": ("en-US-AnaNeural", -22, 0), "hi": ("hi-IN-MadhurNeural", 55, 5)},
    "girl": {"label": "Older girl", "en": ("en-GB-MaisieNeural", 0, 0), "hi": ("hi-IN-SwaraNeural", 18, 3)},
    "boy": {"label": "Older boy", "en": ("en-IN-PrabhatNeural", 35, 4), "hi": ("hi-IN-MadhurNeural", 30, 4)},
    "mother": {"label": "Mother / woman", "en": ("en-IN-NeerjaNeural", 0, 0), "hi": ("hi-IN-SwaraNeural", 0, 0)},
    "father": {"label": "Father / man", "en": ("en-IN-PrabhatNeural", 0, 0), "hi": ("hi-IN-MadhurNeural", 0, 0)},
    "grandma": {"label": "Grandma", "en": ("en-GB-SoniaNeural", -18, -8), "hi": ("hi-IN-SwaraNeural", -22, -10)},
    "grandpa": {"label": "Grandpa", "en": ("en-GB-RyanNeural", -22, -10), "hi": ("hi-IN-MadhurNeural", -20, -10)},
    "tiny_creature": {"label": "Tiny creature (squeaky)", "en": ("en-US-AnaNeural", 45, 8),
                      "hi": ("hi-IN-SwaraNeural", 60, 8)},
    "big_gentle": {"label": "Big gentle animal (deep)", "en": ("en-US-GuyNeural", -35, -8),
                   "hi": ("hi-IN-MadhurNeural", -35, -8)},
    # soft, slow child voices (Edge's child voices, a little slower and gentler): for baby animals and little ones
    "soft_kid_boy": {"label": "Soft little boy (kid)", "en": ("en-US-AnaNeural", -12, -10),
                     "hi": ("hi-IN-SwaraNeural", 22, -8)},
    "soft_kid_girl": {"label": "Soft little girl (kid)", "en": ("en-US-AnaNeural", 4, -10),
                      "hi": ("hi-IN-SwaraNeural", 38, -8)},
    "baby_animal": {"label": "Baby animal (soft, cute)", "en": ("en-GB-MaisieNeural", 18, -12),
                    "hi": ("hi-IN-SwaraNeural", 48, -10)},
    "funny": {"label": "Funny / bouncy", "en": ("en-US-AnaNeural", 25, 12), "hi": ("hi-IN-MadhurNeural", 45, 12)},
    "wise": {"label": "Wise and calm", "en": ("en-US-GuyNeural", -10, -12), "hi": ("hi-IN-MadhurNeural", -8, -12)},
}
NARRATOR_VOICES = {"en": "en-US-AnaNeural", "hi": "hi-IN-SwaraNeural"}  # when the series has no custom voice
PITCH_STEP = 12  # Hz between two characters that would otherwise sound the same


def guess_voice_type(kind: str, look: str, personality: str) -> str:
    """A sensible voice for a new character when none was chosen."""
    t = f"{look} {personality}".lower()
    if any(w in t for w in ("grandma", "grandmother", "dadi", "nani", "old woman")):
        return "grandma"
    if any(w in t for w in ("grandpa", "grandfather", "dada", "nana", "old man", "wise old")):
        return "grandpa"
    if any(w in t for w in ("mother", "mummy", "mama", "teacher")):
        return "mother"
    if any(w in t for w in ("father", "papa", "uncle")):
        return "father"
    import re

    def has(*words: str) -> bool:
        return any(re.search(rf"\b{w}\b", t) for w in words)

    if has("baby", "little", "small", "young", "cub", "calf", "kid", "child") and \
            not has("mouse", "bee", "ant", "chick", "sparrow", "ladybug", "firefly"):
        return "soft_kid_boy"  # a baby elephant is a child, not a deep-voiced giant
    if any(w in t for w in ("elephant", "bear", "whale", "hippo", "lion", "rhino", "gentle giant")):
        return "big_gentle"
    if any(w in t for w in ("mouse", "bee", "ant", "chick", "bird", "sparrow", "squirrel", "ladybug", "firefly", "tiny")):
        return "tiny_creature"
    if any(w in t for w in ("owl", "tortoise", "turtle", "wise")):
        return "wise"
    if any(w in t for w in ("monkey", "frog", "silly", "funny", "naughty", "joker")):
        return "funny"
    if any(w in t for w in (" boy", "brother", "prince")) or t.startswith("boy"):
        return "little_boy"
    return "little_girl"


def row(c: KidsCharacter) -> dict:
    """The character as the API, the script writer and the video builder see it."""
    return {"id": str(c.id), "name": c.name, "kind": c.kind, "look": c.look, "personality": c.personality,
            "voice_type": c.voice_type or guess_voice_type(c.kind, c.look, c.personality), "pitch": int(c.pitch or 0),
            "voice_profile": c.voice_profile, "ref_asset_id": str(c.ref_asset_id) if c.ref_asset_id else None,
            "status": c.status}


def _clean(d: dict) -> dict:
    vt = str(d.get("voice_type") or "")
    kind = str(d.get("kind") or "animal")
    try:
        pitch = max(-40, min(40, int(d.get("pitch") or 0)))
    except (TypeError, ValueError):
        pitch = 0
    return {"name": str(d.get("name") or "").strip()[:60], "kind": kind if kind in CHARACTER_KINDS else "animal",
            "look": str(d.get("look") or "").strip()[:600], "personality": str(d.get("personality") or "").strip()[:300],
            "voice_type": vt if vt in VOICE_TYPES else "", "pitch": pitch,
            "voice_profile": (str(d.get("voice_profile") or "").strip()[:60] or None)}


def new_character(org_id, d: dict) -> KidsCharacter:
    c = _clean(d)
    if not c["voice_type"]:
        c["voice_type"] = guess_voice_type(c["kind"], c["look"], c["personality"])
    return KidsCharacter(id=uuid.uuid4(), organization_id=org_id, status="active", settings={}, ref_asset_id=None, **c)


def apply(c: KidsCharacter, d: dict) -> bool:
    """Update a character; True when its look changed (its reference picture must be made again)."""
    new = _clean({**row(c), **{k: v for k, v in d.items() if v is not None}})
    looked = new["look"] != c.look or new["kind"] != c.kind
    for k, v in new.items():
        if k == "name" and not v:
            continue
        setattr(c, k, v)
    if looked:
        c.ref_asset_id = None
    return looked


async def library(session: AsyncSession, *, include_retired: bool = False) -> list[KidsCharacter]:
    q = select(KidsCharacter).order_by(KidsCharacter.name)
    if not include_retired:
        q = q.where(KidsCharacter.status == "active")
    return list((await session.scalars(q)).all())


async def series_cast(session: AsyncSession, series: KidsSeries) -> list[KidsCharacter]:
    """The series' characters from the library, in order. Inline characters of older series move into the library."""
    out: list[KidsCharacter] = []
    changed = False
    refs: list[dict] = []
    for r in series.characters or []:
        if not isinstance(r, dict):
            continue
        c = None
        if r.get("id"):
            try:
                c = await session.get(KidsCharacter, uuid.UUID(str(r["id"])))
            except (ValueError, TypeError):
                c = None
        elif str(r.get("name") or "").strip():
            c = (await session.scalars(select(KidsCharacter).where(KidsCharacter.name == str(r["name"]).strip()[:60])
                                       .limit(1))).first()
            if c is None:
                c = new_character(series.organization_id, r)
                session.add(c)
            changed = True
        if c is None or c.organization_id != series.organization_id:
            changed = changed or bool(r.get("id"))
            continue
        if c not in out:
            out.append(c)
            refs.append({"id": str(c.id), "name": c.name})
    if changed or [x.get("name") for x in refs] != [r.get("name") for r in series.characters or [] if isinstance(r, dict)]:
        series.characters = refs
        await session.flush()
    return out


async def set_cast(session: AsyncSession, series: KidsSeries, rows: list[dict]) -> list[KidsCharacter]:
    """Set the series' cast: rows are library characters ({"id"}) or new ones ({"name", "look", ...}, added to the
    library). Rows with an id and other fields also update that character."""
    cast: list[KidsCharacter] = []
    for r in rows[:8]:
        if not isinstance(r, dict):
            continue
        c = None
        if r.get("id"):
            try:
                c = await session.get(KidsCharacter, uuid.UUID(str(r["id"])))
            except (ValueError, TypeError):
                c = None
            if c is not None and c.organization_id == series.organization_id and len(r) > 2:
                apply(c, {k: v for k, v in r.items() if k != "id"})
        elif str(r.get("name") or "").strip():
            c = new_character(series.organization_id, r)
            session.add(c)
        if c is not None and c.organization_id == series.organization_id and c not in cast:
            cast.append(c)
    series.characters = [{"id": str(c.id), "name": c.name} for c in cast]
    await session.flush()
    return cast


async def series_using(session: AsyncSession, char_id) -> list[KidsSeries]:
    out = []
    for s in (await session.scalars(select(KidsSeries))).all():
        if any(isinstance(r, dict) and str(r.get("id")) == str(char_id) for r in s.characters or []):
            out.append(s)
    return out


def cast_text(rows: list[dict]) -> str:
    """For the script writer: who they are and how they speak."""
    return "\n".join(f"- {c['name']} ({c.get('kind') or 'character'}): {c.get('look') or ''}. Personality: "
                     f"{c.get('personality') or ''}. Voice: {VOICE_TYPES.get(c.get('voice_type') or '', {}).get('label', 'own voice')}"
                     for c in rows) or "(none yet)"


def cast_look(rows: list[dict], names: list[str] | None = None) -> str:
    """For the picture model: how the characters in this scene look (all of them when names is None)."""
    pick = [c for c in rows if c.get("look") and (names is None or c["name"].lower() in {n.lower() for n in names})]
    return "; ".join(f"{c['name']} is {c['look']}" for c in pick)


def distinct_voices(rows: list[dict]) -> list[dict]:
    """Every character of one video gets its own voice: characters sharing a voice type (and no custom voice) are
    shifted in pitch, alternately up and down."""
    out, seen = [], {}
    for c in rows:
        c = dict(c)
        if not c.get("voice_profile"):
            key = (c.get("voice_type"), int(c.get("pitch") or 0))
            k = 0
            while key in seen:
                k += 1
                shift = PITCH_STEP * ((k + 1) // 2) * (1 if k % 2 else -1)
                key = (c.get("voice_type"), int(c.get("pitch") or 0) + shift)
            seen[key] = c["name"]
            c["pitch"] = key[1]
        out.append(c)
    return out


def edge_voice(c: dict | None, lang: str) -> tuple[str, str, str]:
    """(standard voice, pitch, rate) for a character in a language."""
    vt = VOICE_TYPES.get((c or {}).get("voice_type") or "") or VOICE_TYPES["little_girl"]
    voice, pitch, rate = vt.get(lang) or vt["en"]
    pitch += int((c or {}).get("pitch") or 0)
    return voice, f"{pitch:+d}Hz", f"{rate:+d}%"


async def speak_as(session: AsyncSession, c: dict | None, text: str, lang: str, out: Path, *, narrator=None,
                   narrator_voice: str | None = None):
    """A line in the character's own voice (c None = the narrator: the series' custom voice, else the standard one)."""
    from app.services import tts
    from app.services.media_render import probe

    if c is None:
        return await tts.synthesize(session, text, out, voice=narrator_voice or NARRATOR_VOICES.get(lang), custom=narrator)
    if c.get("voice_profile"):
        from app.models import VoiceProfile

        try:
            prof = await session.get(VoiceProfile, uuid.UUID(str(c["voice_profile"])))
        except (ValueError, TypeError):
            prof = None
        if prof is not None and prof.status == "ready":
            return await tts.synthesize(session, text, out, custom=prof)
    spoken = tts.speakable(text)
    if not spoken:
        raise tts.TtsError("There's nothing to say in this line.")
    voice, pitch, rate = edge_voice(c, lang)
    from app.services import step_cache

    ck = step_cache.key("line", spoken, voice, pitch, rate)
    kept = await step_cache.get(session, ck, "mp3", out)  # the same audio again, so its lip-synced clip is reused too
    if kept:
        return tts.TtsResult(path=out, duration=float(kept[1].get("duration") or 1.0), provider="edge_tts",
                             voice=f"{voice} {pitch}", words=[])
    words = await tts._edge(spoken, voice, out, rate=rate, pitch=pitch)
    dur = float((await probe(out)).get("duration") or 0) or (words[-1].end if words else 1.0)
    await step_cache.put(session, ck, "mp3", out, {"duration": dur})
    return tts.TtsResult(path=out, duration=dur, provider="edge_tts", voice=f"{voice} {pitch}", words=words)


SAMPLE_LINES = {"en": "Hello friends! I'm {name}. Shall we play together today?",
                "hi": "नमस्ते दोस्तों! मैं {name} हूँ। आज हम साथ में खेलें?"}


# ----------------------------------------------------------------------------- the reference picture
def picture_prompt(c: KidsCharacter) -> str:
    from app.services.kids_media import STYLE

    return (f"character design reference of ONE original character, {c.name}: {c.look}. Full body, standing, facing "
            f"the viewer, friendly expression, centred, the whole character visible, plain soft pastel background, "
            f"no other characters, {STYLE}")


def picture_seed(c: KidsCharacter) -> int:
    return int(hashlib.sha1(f"{c.id}:{c.look}".encode()).hexdigest()[:8], 16)


async def make_picture(session: AsyncSession, c: KidsCharacter, *, again: bool = False):
    """The character's reference picture (made once; `again` makes a new one with another seed)."""
    from app.services import image_gen, media
    from app.services.kids_media import NEGATIVE

    seed = picture_seed(c) + (int(uuid.uuid4().int % 100000) if again else 0)
    img = await image_gen.generate(session, picture_prompt(c), 1024, 1024, negative=NEGATIVE, task="image",
                                   check_people=False, seed=seed)
    asset = await media.store_bytes(session, c.organization_id, img.data, "png", source="kids:character", kind="image",
                                    prompt=picture_prompt(c)[:2000], alt_text=f"{c.name}, a kids series character",
                                    meta={"kids_character_id": str(c.id), "seed": seed})
    c.ref_asset_id = asset.id
    await session.flush()
    return asset


async def ensure_pictures(session: AsyncSession, rows: list[dict], notes: list[str]) -> list[dict]:
    """Make the missing reference pictures of a video's cast (before its scenes are drawn)."""
    out = []
    for r in rows:
        if not r.get("ref_asset_id") and r.get("id"):
            try:
                c = await session.get(KidsCharacter, uuid.UUID(str(r["id"])))
                if c is not None:
                    a = await make_picture(session, c)
                    r = {**r, "ref_asset_id": str(a.id)}
                    await session.commit()
            except Exception as e:  # noqa: BLE001 - the scene is still drawn from the description
                notes.append(f"{r.get('name')}: the reference picture couldn't be made ({str(e)[:120]})")
        out.append(r)
    return out
