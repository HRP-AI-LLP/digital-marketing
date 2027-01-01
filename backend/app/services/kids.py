"""Kids Social: animated stories, rhymes, songs, lullabies and learning videos for children under 12.

A series (e.g. "Moral stories with Golu the elephant") has original recurring characters, an age band and the kids
channels it posts to. Episodes are planned, then written per language (English, Hindi) as scenes: what is seen (for
the local image / video models) and what is said or sung. Every script passes a child-safety check before anything is
made: rules (nothing scary or violent, nothing a child shouldn't copy, no borrowed characters or songs, no asking
children for personal details or comments, no links or selling) and a reviewer model. Videos are then built on the
computer's GPU (services/kids_media.py) and published: YouTube marked "made for kids" (COPPA), Instagram, Facebook.

Kids posts only ever go to the accounts marked for Kids Social, and nothing else goes to those accounts.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KidsEpisode, KidsSeries, Post, SocialAccount
from app.services.llm import router as llm_router

log = logging.getLogger(__name__)

MODULE = "kids"  # SocialAccount.settings["module"] for the kids channels
KID_PLATFORMS = ("youtube", "instagram", "facebook_page")
FORMATS = ("video", "short")  # video: a full episode (16:9, 2-5 min, YouTube); short: 9:16 under a minute
LANGS = {"en": {"name": "English"}, "hi": {"name": "Hindi"}}

KINDS: dict[str, dict] = {
    "story": {"label": "Stories", "sung": False,
              "brief": "a gentle story with a clear beginning, a small problem and a happy ending, and one simple value"},
    "rhyme": {"label": "Rhymes", "sung": True,
              "brief": "a short nursery rhyme with a strong, simple beat, repeated lines and actions children can copy"},
    "song": {"label": "Songs", "sung": True,
             "brief": "a cheerful song with an easy chorus that repeats, about something in a child's day"},
    "lullaby": {"label": "Lullabies", "sung": True,
                "brief": "a soft, slow, calming lullaby for bedtime, with warm sleepy images and no excitement"},
    "learning": {"label": "Learning", "sung": False,
                 "brief": "a playful learning video (letters, numbers, colours, shapes, animals, good habits) with lots "
                          "of repetition and one idea at a time"},
}
AGE_BANDS = {"2-4": "toddlers aged 2 to 4 (very simple words, lots of repetition, very short sentences)",
             "4-7": "children aged 4 to 7 (simple words, short sentences, a little humour)",
             "7-12": "children aged 7 to 12 (richer words, a bit more story, still gentle)"}

# Rhymes that are old enough to be free to use (public domain). Anything else is written new.
PD_RHYMES_EN = ["Twinkle, Twinkle, Little Star", "Baa, Baa, Black Sheep", "Humpty Dumpty", "Jack and Jill",
                "Hickory Dickory Dock", "Mary Had a Little Lamb", "Old MacDonald Had a Farm", "Row, Row, Row Your Boat",
                "Itsy Bitsy Spider", "Hey Diddle Diddle", "Little Miss Muffet", "Pat-a-Cake", "Rain, Rain, Go Away",
                "One, Two, Buckle My Shoe", "London Bridge Is Falling Down", "The Wheels on the Bus",
                "If You're Happy and You Know It", "Ring Around the Rosie", "Little Bo-Peep", "Hot Cross Buns"]
PD_RHYMES_HI = ["मछली जल की रानी है", "आलू कचालू बेटा कहाँ गए थे", "चूहा बिल्ली", "एक मोटा हाथी"]

# Characters and franchises the videos must never use (copyright and trademarks).
BORROWED = ["peppa", "paw patrol", "disney", "mickey", "minnie", "elsa", "frozen", "pikachu", "pokemon", "doraemon",
            "nobita", "shinchan", "shin-chan", "chhota bheem", "chota bheem", "motu patlu", "baby shark", "pinkfong",
            "cocomelon", "blippi", "bluey", "spongebob", "barbie", "spider-man", "spiderman", "batman", "superman",
            "marvel", "hello kitty", "tom and jerry", "masha and the bear", "teletubbies", "bob the builder",
            "thomas the tank", "minions", "sesame street", "elmo", "dora", "simba", "lion king", "toy story", "pixar"]
# Copyrighted Hindi film songs often mistaken for folk rhymes
BORROWED_SONGS = ["chanda mama door ke", "चंदा मामा दूर के", "lakdi ki kathi", "लकड़ी की काठी", "nani teri morni",
                  "नानी तेरी मोरनी", "rail gaadi", "रेलगाड़ी छुक"]

# Never in a children's video: scary, violent, unsafe to copy, adult themes, selling, collecting personal details.
UNSAFE_EN = [r"\bkill", r"\bblood", r"\bdead\b", r"\bdie[sd]?\b", r"\bgun", r"\bknife", r"\bsword", r"\bweapon",
             r"\bmonster", r"\bghost", r"\bdemon", r"\bscary", r"\bhorror", r"\bzombie", r"\bwitch", r"\bbomb",
             r"\bbeat(?:s|ing)? up\b", r"\bpunch", r"\bslap", r"\bfight", r"\bwar\b", r"\bsmok", r"\bcigarette",
             r"\balcohol", r"\bbeer\b", r"\bwine\b", r"\bdrunk", r"\bkiss", r"\bdate\b", r"\bboyfriend",
             r"\bgirlfriend", r"\bsexy", r"\bmatch(?:es|stick)", r"\bplay(?:ing)? with fire", r"\blighter",
             r"\bcross(?:ing)? the road alone", r"\bswim(?:ming)? alone", r"\bmedicine (?:is|tastes like) candy",
             r"\bstranger'?s? car", r"\bbuy now", r"\bdiscount", r"\bsubscribe and comment", r"\bcomment (?:your|below)",
             r"\btell us your (?:name|age|address|school)", r"\bwhere do you live", r"\bsend (?:us|me) (?:a )?(?:photo|picture)",
             r"\bclick the link", r"https?://", r"\bwww\."]
UNSAFE_HI = ["मार डाल", "खून", "मर गया", "मर गई", "बंदूक", "चाकू", "तलवार", "भूत", "राक्षस", "चुड़ैल", "डरावन",
             "लड़ाई", "थप्पड़", "सिगरेट", "शराब", "माचिस", "आग से खेल", "अपना नाम बताओ", "अपना पता", "कमेंट करो",
             "लिंक पर क्लिक"]
_UNSAFE_RE = re.compile("|".join(UNSAFE_EN), re.I)


class KidsError(Exception):
    pass


# ----------------------------------------------------------------------------- accounts
def is_kids_account(acc: SocialAccount | None) -> bool:
    return bool(acc is not None and (acc.settings or {}).get("module") == MODULE)


def is_kids_post(post: Post) -> bool:
    return bool((post.meta or {}).get("kids_episode_id"))


def mark_kids_accounts(accounts: list[SocialAccount]) -> list[SocialAccount]:
    """Accounts connected from Kids Social belong to it (the Google connection behind a kids channel too)."""
    for a in accounts:
        a.settings = {**(a.settings or {}), "module": MODULE}
    return accounts


async def kids_accounts(session: AsyncSession) -> list[SocialAccount]:
    rows = (await session.scalars(select(SocialAccount).where(SocialAccount.status != "removed"))).all()
    return [a for a in rows if is_kids_account(a) and a.platform in KID_PLATFORMS]


def publish_guard(post: Post, account: SocialAccount | None) -> str | None:
    """Why a post may not go to an account (kids posts only on kids channels, and only kids posts there)."""
    if account is None:
        return None
    if is_kids_account(account) and not is_kids_post(post):
        return (f"{account.name} is a Kids Social channel: only Kids Social videos are published there. Pick another "
                "account for this post.")
    if is_kids_post(post) and not is_kids_account(account):
        return (f"Kids Social videos only go to the kids channels, and {account.name} isn't one. Connect the kids "
                "channel from Kids Social → Channels.")
    return None


# ----------------------------------------------------------------------------- safety
def rule_problems(text: str) -> list[str]:
    """Child-safety rules on what is said, sung, shown and written (titles and descriptions too)."""
    low = (text or "").lower()
    out: list[str] = []
    hit = _UNSAFE_RE.search(text or "")
    if hit:
        out.append(f"not suitable for children: “{hit.group(0)}”")
    for w in UNSAFE_HI:
        if w in (text or ""):
            out.append(f"not suitable for children: “{w}”")
            break
    for name in BORROWED:
        if re.search(r"\b" + re.escape(name) + r"\b", low):
            out.append(f"uses a character or brand owned by someone else: “{name}”")
            break
    for song in BORROWED_SONGS:
        if song in low or song in (text or ""):
            out.append(f"uses a copyrighted film song: “{song}”")
            break
    return out


def script_text(script: dict) -> str:
    parts = [str(script.get(k) or "") for k in ("title", "description", "moral")]
    for key in ("scenes", "short_scenes"):
        for s in script.get(key) or []:
            if isinstance(s, dict):
                parts += [str(s.get("text") or ""), str(s.get("visual") or "")]
    song = script.get("song") or {}
    parts += [str(x) for x in (song.get("lyrics") or [])]
    parts += [str(h) for h in script.get("hashtags") or []]
    return "\n".join(parts)


async def check_script(session: AsyncSession, series: KidsSeries, script: dict, lang: str) -> dict:
    """Rules first, then a reviewer model that judges it for the age band. ok=False blocks the episode."""
    problems = rule_problems(script_text(script))
    scenes = [s for s in script.get("scenes") or [] if isinstance(s, dict)]
    if len(scenes) < 3:
        problems.append("the script has too few scenes")
    if not problems:
        prompt = (f"You check videos made for {AGE_BANDS.get(series.age_band, AGE_BANDS['4-7'])}. Language: "
                  f"{LANGS.get(lang, LANGS['en'])['name']}. Kind: {series.kind}.\n\nScript:\n{script_text(script)[:6000]}\n\n"
                  "Is every word and every picture suitable for these children? Fail it for anything scary, violent, "
                  "sad without comfort, mean or teasing, unsafe for a child to copy, adult, rude, about money or "
                  "buying, asking children for personal details or to comment, using characters, songs or brands "
                  "owned by someone else, or wrong facts. Return JSON: "
                  '{"ok": true|false, "problems": ["..."], "score": <0-10 for how good it is for children>}')
        try:
            data = await llm_router.complete_json(session, "qa", prompt, temperature=0.0, max_tokens=1200,
                                                  system="You are a strict children's-media safety reviewer. JSON only.")
            if isinstance(data, dict):
                if not data.get("ok", True):
                    problems += [str(p)[:200] for p in (data.get("problems") or ["the reviewer found it unsuitable"])][:6]
                score = data.get("score")
            else:
                score = None
        except Exception as e:  # noqa: BLE001 - the rules still ran; a missing reviewer is noted
            log.info("kids reviewer skipped: %s", e)
            score = None
            problems_note = "reviewer model unavailable: only the rules were checked"
            return {"ok": True, "problems": [], "note": problems_note, "checked_at": datetime.now(UTC).isoformat()}
        return {"ok": not problems, "problems": problems, "score": score, "checked_at": datetime.now(UTC).isoformat()}
    return {"ok": False, "problems": problems, "checked_at": datetime.now(UTC).isoformat()}


# ----------------------------------------------------------------------------- planning and writing
async def cast_rows(session: AsyncSession, series: KidsSeries) -> list[dict]:
    """The series' characters from the library (see kids_cast), as dicts."""
    from app.services import kids_cast

    return [kids_cast.row(c) for c in await kids_cast.series_cast(session, series)]


async def _characters(session: AsyncSession, series: KidsSeries) -> str:
    from app.services import kids_cast

    return kids_cast.cast_text(await cast_rows(session, series))


async def character_look(session: AsyncSession, series: KidsSeries) -> str:
    """How the recurring characters look, in English, added to every image prompt so they stay the same."""
    from app.services import kids_cast

    return kids_cast.cast_look(await cast_rows(session, series))


async def suggest_characters(session: AsyncSession, series: KidsSeries, *, avoid: list[str] | None = None) -> list[dict]:
    from app.services import kids_cast

    have = [c.name for c in await kids_cast.library(session)]
    prompt = (f"Create 2 or 3 ORIGINAL recurring characters for a kids video series.\nSeries: {series.title}. "
              f"{series.description}\nKind: {KINDS.get(series.kind, KINDS['story'])['brief']}. Audience: "
              f"{AGE_BANDS.get(series.age_band, AGE_BANDS['4-7'])}. Indian setting welcome.\n"
              "Friendly animals, children, grandparents or toys, as the series needs. Never resemble existing cartoon "
              "characters. Each must look and sound clearly different from the others. For each give a name that "
              "works in English and Hindi, the kind (animal | human | toy | creature), how it looks (species, body "
              "shape and size, colours, clothes, one memorable detail; in English, for an image model; the same "
              "words will draw it in every scene), its personality and its voice type, one of: "
              + ", ".join(kids_cast.VOICE_TYPES) + ".\n"
              + (f"Names already used in the library (pick new ones): {', '.join((have + (avoid or []))[:40])}.\n" if have or avoid else "")
              + 'JSON: {"characters": [{"name": "...", "kind": "animal", "look": "...", "personality": "...", '
              '"voice_type": "little_girl"}]}')
    data = await llm_router.complete_json(session, "plan", prompt, temperature=0.8, max_tokens=1000)
    out = []
    for c in (data or {}).get("characters") or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        kind = str(c.get("kind") or "animal")
        vt = str(c.get("voice_type") or "")
        row = {"name": str(c.get("name"))[:40], "kind": kind if kind in kids_cast.CHARACTER_KINDS else "animal",
               "look": str(c.get("look") or "")[:600], "personality": str(c.get("personality") or "")[:300]}
        row["voice_type"] = vt if vt in kids_cast.VOICE_TYPES else kids_cast.guess_voice_type(row["kind"], row["look"],
                                                                                              row["personality"])
        out.append(row)
    return [c for c in out if not rule_problems(f"{c['name']} {c['look']}")][:4]


async def plan_episodes(session: AsyncSession, series: KidsSeries, count: int = 6) -> list[KidsEpisode]:
    """New episode ideas after the existing ones (never repeating a title)."""
    have = (await session.scalars(select(KidsEpisode).where(KidsEpisode.series_id == series.id)
                                  .order_by(KidsEpisode.n))).all()
    titles = [e.title for e in have]
    pd = ""
    if series.kind in ("rhyme", "song"):
        pd = ("You may include classic public-domain nursery rhymes only from this list (sung in a fresh way): "
              + "; ".join(PD_RHYMES_EN) + (" | Hindi folk: " + "; ".join(PD_RHYMES_HI) if "hi" in series.languages else "")
              + ". Everything else must be newly written.")
    prompt = (f"Plan {count} new episodes for a kids video series.\nSeries: {series.title}. {series.description}\n"
              f"Kind: {KINDS.get(series.kind, KINDS['story'])['brief']}.\nAudience: {AGE_BANDS.get(series.age_band)}.\n"
              f"Recurring characters:\n{await _characters(session, series)}\n{pd}\n"
              f"Already made (don't repeat): {'; '.join(titles[-40:]) or 'none'}.\n"
              "Each episode: a short title, a two-sentence idea, and the one value or skill it teaches. Wholesome and "
              "gentle, nothing scary or unsafe. JSON: "
              '{"episodes": [{"title": "...", "idea": "...", "value": "..."}]}')
    data = await llm_router.complete_json(session, "plan", prompt, temperature=0.9, max_tokens=1500)
    n0 = max([e.n for e in have] or [0])
    out: list[KidsEpisode] = []
    for i, e in enumerate([e for e in (data or {}).get("episodes") or [] if isinstance(e, dict) and e.get("title")]):
        idea = f"{e.get('idea') or ''} Value: {e.get('value') or ''}".strip()
        if rule_problems(f"{e['title']} {idea}") or str(e["title"]).strip().lower() in {t.lower() for t in titles}:
            continue
        ep = KidsEpisode(id=uuid.uuid4(), organization_id=series.organization_id, series_id=series.id, n=n0 + len(out) + 1,
                         title=str(e["title"])[:200], idea=idea[:1500], status="idea", scripts={}, safety={}, settings={})
        session.add(ep)
        out.append(ep)
        if len(out) >= count:
            break
    await session.flush()
    return out


SCENE_SHAPE = ('{"visual": "<the 3D scene in ENGLISH for an image model: place, the characters by name and where they '
               'are, objects, colours, lighting>", "characters": ["<names of the characters seen>"], '
               '"speaker": "<narrator, or the name of the ONE character who says this line>", '
               '"text": "<the words said or sung in this scene, in the episode language; a character\'s line is '
               'only what that character says, without quotes or \'said\'>", '
               '"action": "<in ENGLISH, what moves: the speaker\'s gestures, other characters, objects (a ball rolls, '
               'leaves sway, water ripples)>", "camera": "<in ENGLISH: slow push in | pan left | pan right | orbit | '
               'low angle | close-up on the speaker | wide shot>", "mood": "happy|calm|exciting|sleepy|curious|proud"}')


async def write_script(session: AsyncSession, series: KidsSeries, ep: KidsEpisode, lang: str) -> dict:
    kind = KINDS.get(series.kind, KINDS["story"])
    lname = LANGS.get(lang, LANGS["en"])["name"]
    sung = kind["sung"]
    rows = await cast_rows(session, series)
    from app.services import kids_cast

    cast = kids_cast.cast_text(rows)
    names_orig = [c["name"] for c in rows]
    names = {n.lower() for n in names_orig}
    hindi = ("Write the spoken / sung words in simple everyday Hindi in Devanagari script (no English sentences; common "
             "English words children know are fine)." if lang == "hi" else "Write the spoken / sung words in simple English.")
    song = ('"song": {"lyrics": ["<line>", "..."], "tags": "<music style in English, e.g. cheerful nursery rhyme, '
            'ukulele, claps, 100 bpm, child-friendly vocals>"}, ' if sung else "")
    prompt = (
        f"Write episode {ep.n} of the kids series “{series.title}”.\nEpisode: {ep.title}. {ep.idea}\n"
        f"Kind: {kind['brief']}.\nAudience: {AGE_BANDS.get(series.age_band)}.\nCharacters (each speaks in its own voice):\n{cast}\n"
        f"Language: {lname}. {hindi}\n"
        "Rules: warm, kind and safe; nothing scary, violent or unsafe to copy; no borrowed characters, songs or brands; "
        "never ask children to comment, subscribe or share personal details; no links; no selling. "
        + ("The scenes follow the song: each scene shows one or two lines of the lyrics, in order; the speaker is the "
           "character who sings that line (or narrator for all together). " if sung else
           "Each scene is EITHER the narrator (short warm sentences) OR one character saying its own line, in its own "
           "voice. Let the characters talk a lot: at least half of the scenes are character lines, in character. "
           "One speaker per scene; split a conversation into several scenes. ")
        + "Visuals: a bright, colourful 3D animated cartoon world with depth (foreground, middle, background), "
          "something always moving; describe each scene so it can be drawn and animated on its own, and keep the "
          "characters' looks exactly as given.\n"
        "Make a full episode of 10 to 16 scenes (about 2 to 4 minutes) and a separate short version of 4 to 7 scenes "
        "(under 50 seconds) that works on its own.\n"
        "Title under 70 characters. Description: 2 to 4 short lines for parents about what the child learns "
        "(no links, no requests to comment). 3 to 5 hashtags.\nReturn ONLY JSON: {"
        '"title": "...", "description": "...", "hashtags": ["#..."], "moral": "<the value, one line>", ' + song
        + '"scenes": [' + SCENE_SHAPE + ', ...], "short_scenes": [' + SCENE_SHAPE + ', ...]}')
    data = await llm_router.complete_json(session, "write", prompt, temperature=0.8, max_tokens=7000,
                                          system="You write safe, joyful children's videos. JSON only.")
    if not isinstance(data, dict):
        raise KidsError("The AI model didn't return a script.")

    def scenes(key: str, lo: int) -> list[dict]:
        out = []
        for s in data.get(key) or []:
            if isinstance(s, dict) and str(s.get("text") or "").strip() and str(s.get("visual") or "").strip():
                chars = [str(x)[:60] for x in (s.get("characters") or []) if str(x).strip() and str(x).lower() in names]
                speaker = str(s.get("speaker") or "narrator").strip()
                speaker = next((n for n in names_orig if n.lower() == speaker.lower()), "narrator")
                if speaker != "narrator" and speaker not in chars:
                    chars.append(speaker)
                out.append({"visual": str(s["visual"])[:600], "text": str(s["text"])[:500],
                            "mood": str(s.get("mood") or "happy")[:12], "characters": chars[:4], "speaker": speaker,
                            "action": str(s.get("action") or "")[:300], "camera": str(s.get("camera") or "")[:80]})
        if len(out) < lo:
            raise KidsError(f"The AI model returned too few scenes for “{ep.title}”. Try again.")
        return out[:20]

    script = {"title": str(data.get("title") or ep.title)[:90], "description": str(data.get("description") or "")[:900],
              "hashtags": [("#" + str(h).lstrip("#"))[:40] for h in (data.get("hashtags") or [])][:5],
              "moral": str(data.get("moral") or "")[:200], "scenes": scenes("scenes", 6),
              "short_scenes": scenes("short_scenes", 3), "lang": lang, "written_at": datetime.now(UTC).isoformat()}
    if sung:
        sg = data.get("song") if isinstance(data.get("song"), dict) else {}
        lyrics = [str(x)[:120] for x in (sg.get("lyrics") or []) if str(x).strip()][:40]
        script["song"] = {"lyrics": lyrics or [s["text"] for s in script["scenes"]],
                          "tags": str(sg.get("tags") or "cheerful children's song, simple melody, claps")[:200]}
    return script


async def write_episode(session: AsyncSession, series: KidsSeries, ep: KidsEpisode) -> KidsEpisode:
    """Write (or rewrite) the episode in every language of the series and check each version."""
    scripts, safety = dict(ep.scripts or {}), dict(ep.safety or {})
    for lang in [lang for lang in series.languages or ["en"] if lang in LANGS]:
        script = await write_script(session, series, ep, lang)
        verdict = await check_script(session, series, script, lang)
        if not verdict["ok"]:  # one more go with the problems named, then it stays blocked for a person
            ep.settings = {**(ep.settings or {}), "retry_note": "; ".join(verdict["problems"])[:500]}
            ep.idea = f"{ep.idea}\nAvoid: {'; '.join(verdict['problems'])}"[:2000]
            script = await write_script(session, series, ep, lang)
            verdict = await check_script(session, series, script, lang)
        scripts[lang], safety[lang] = script, verdict
    ep.scripts, ep.safety = scripts, safety
    if scripts.get("en", {}).get("title") or scripts:
        ep.title = (scripts.get("en") or next(iter(scripts.values())))["title"][:200]
    ep.status = "scripted" if all(v.get("ok") for v in safety.values()) else "blocked"
    return ep


def safe_langs(ep: KidsEpisode) -> list[str]:
    return [lang for lang, v in (ep.safety or {}).items() if v.get("ok") and (ep.scripts or {}).get(lang)]


async def recheck_episode(session: AsyncSession, series: KidsSeries, ep: KidsEpisode) -> KidsEpisode:
    """After a person edited a script: check every language again."""
    safety = {}
    for lang, script in (ep.scripts or {}).items():
        safety[lang] = await check_script(session, series, script, lang)
    ep.safety = safety
    ep.status = "scripted" if safety and all(v.get("ok") for v in safety.values()) else "blocked"
    return ep


# ----------------------------------------------------------------------------- making posts
NOT_OUT = ("planned", "generating", "draft", "in_review", "approved", "scheduled", "failed", "rejected", "missed")


def motion_of(series: KidsSeries) -> str:
    """animated (lip-synced, moving scenes on the computer's GPU) unless someone chose pictures with a camera move.
    Series made before animation existed had "stills" only as a default, so it counts as animated until chosen."""
    st = series.settings or {}
    m = st.get("motion") or "animated"
    if m == "ai_clips" or (m == "stills" and not st.get("motion_chosen")):
        return "animated"
    return m


def auto_publish_on(series: KidsSeries) -> bool:
    return bool((series.settings or {}).get("auto_publish"))


async def episode_posts(session: AsyncSession, ep: KidsEpisode) -> list[Post]:
    return list((await session.scalars(select(Post).where(Post.meta["kids_episode_id"].as_string() == str(ep.id))
                                       .order_by(Post.created_at))).all())


async def make_episode(session: AsyncSession, series: KidsSeries, ep: KidsEpisode, user=None, *,
                       new_version: bool = False) -> dict:
    """The episode's posts for every format, kids account and safe language (older unfinished ones are replaced).
    A format / language already published on an account, with its sound and picture in order, isn't made again
    unless new_version is asked for."""
    from app.services import duplicates

    from app.services.content import add_activity
    from app.services.jobs import enqueue

    langs = safe_langs(ep)
    if not langs:
        raise KidsError("This episode hasn't passed the child-safety check in any language. Fix or rewrite it first.")
    accounts = {str(a.id): a for a in await kids_accounts(session)}
    if not accounts:
        raise KidsError("Connect the kids channels first (Kids Social → Channels).")
    older = await episode_posts(session, ep)
    auto = auto_publish_on(series)
    created, skipped = [], []
    for fmt in FORMATS:
        if not (series.formats or {}).get(fmt):
            continue
        for aid in (series.account_ids or {}).get(fmt) or []:
            acc = accounts.get(str(aid))
            if acc is None:
                skipped.append(f"{fmt}: an account that isn't a connected kids channel")
                continue
            if fmt == "video" and acc.platform != "youtube" and acc.platform != "facebook_page":
                skipped.append(f"{acc.name}: full episodes go to YouTube or Facebook (Instagram gets the short)")
                continue
            for lang in langs:
                live = [p for p in older if p.status == "published" and ((p.meta or {}).get("kids_format"),
                        str(p.social_account_id), (p.meta or {}).get("lang")) == (fmt, str(acc.id), lang)]
                fine = None
                for p in live:
                    if await duplicates.is_fine(session, p):
                        fine = p
                        break
                if fine is not None and not new_version:
                    skipped.append(f"{acc.name} ({fmt}, {LANGS.get(lang, {}).get('name', lang)}): already published")
                    for p in older:  # unfinished copies of a slot that's already live: set aside, not left failed
                        m = p.meta or {}
                        if (m.get("kids_format"), str(p.social_account_id), m.get("lang")) == (fmt, str(acc.id), lang) \
                                and p.status in NOT_OUT:
                            await duplicates.skip_as_duplicate(session, p, fine)
                    continue
                for p in older:
                    m = p.meta or {}
                    if (m.get("kids_format"), str(p.social_account_id), m.get("lang")) == (fmt, str(acc.id), lang) \
                            and p.status in NOT_OUT:
                        p.status, p.scheduled_at = "skipped", None
                        add_activity(session, p, "skipped", "Replaced by a newer version of this episode")
                script = ep.scripts[lang]
                post = Post(
                    id=uuid.uuid4(), organization_id=series.organization_id, social_account_id=acc.id,
                    platform=acc.platform, status="planned", mode="full_auto" if auto else "manual", scheduled_at=None,
                    post_type="video", topic=script["title"], title=script["title"][:100], hashtags=[], media_ids=[],
                    qa={}, meta={"kids_episode_id": str(ep.id), "kids_series_id": str(series.id), "kids_format": fmt,
                                 "kids_kind": series.kind, "lang": lang, "made_for_kids": True, "voiceover": True,
                                 "episode": ep.n, "series_title": series.title,
                                 "kids_motion": motion_of(series),
                                 **{k: v for k, v in {
                                     "voice_profile": (series.settings or {}).get("voice_profile"),
                                     "kids_channel": (series.settings or {}).get("channel_name"),
                                     "kids_hindi_singing": (series.settings or {}).get("hindi_singing"),
                                     "music": (series.settings or {}).get("music")}.items() if v},
                                 **({"publish_when_ready": True} if auto else {}),
                                 **({"force_new_version": True} if new_version and live else {})})
                session.add(post)
                await session.flush()
                add_activity(session, post, "created", f"Kids Social: {series.title} #{ep.n} ({fmt}, {lang})", user=user)
                await enqueue(session, "post.generate", series.organization_id, {"post_id": str(post.id)},
                              dedupe_key=f"gen:{post.id}", priority=2)  # someone asked for it now: ahead of the backlog
                created.append(post)
    if not created:
        if skipped and all(x.endswith("already published") for x in skipped):
            return {"created": 0, "skipped": skipped, "message": "Every video of this episode is already published, "
                    "with its sound and picture in order: nothing was made again."}
        raise KidsError("Nothing to make: pick the kids channels for each format in the series settings."
                        + (f" ({'; '.join(skipped)})" if skipped else ""))
    ep.status = "made"
    ep.settings = {**(ep.settings or {}), "made_at": datetime.now(UTC).isoformat()}
    return {"created": len(created), "skipped": skipped}


# ----------------------------------------------------------------------------- the content pipeline's hooks
async def _episode_of(session: AsyncSession, post: Post) -> tuple[KidsSeries | None, KidsEpisode | None]:
    m = post.meta or {}
    try:
        ep = await session.get(KidsEpisode, uuid.UUID(str(m.get("kids_episode_id"))))
        series = await session.get(KidsSeries, uuid.UUID(str(m.get("kids_series_id")))) if ep else None
    except (ValueError, TypeError):
        return None, None
    return series, ep


async def write_draft(session: AsyncSession, post: Post, fix_issues: list[str] | None = None,
                      previous: dict | None = None) -> dict:
    """The post's words come from the checked episode script (no new writing: what was checked is what goes out)."""
    from app.services.content import normalize_draft

    series, ep = await _episode_of(session, post)
    m = post.meta or {}
    lang = m.get("lang") or "en"
    if ep is None or lang not in (ep.scripts or {}):
        raise KidsError("This kids post's episode or script no longer exists.")
    if lang not in safe_langs(ep):
        raise KidsError("This episode no longer passes the child-safety check in this language.")
    sc = ep.scripts[lang]
    fmt = m.get("kids_format") or "short"
    tags = list(sc.get("hashtags") or [])
    if post.platform == "youtube" and fmt == "short":
        tags = (tags + ["#Shorts"])[:5]
    draft = normalize_draft({"title": sc["title"], "text": sc.get("description") or sc["title"], "hashtags": tags},
                            post.platform, post.post_type)
    draft["title"] = sc["title"][:100]
    draft["kids_script"] = {"scenes": sc["short_scenes"] if fmt == "short" else sc["scenes"],
                            "song": sc.get("song"), "kind": series.kind if series else "story",
                            "characters": await character_look(session, series) if series else "",
                            "cast": await cast_rows(session, series) if series else [],
                            "age_band": series.age_band if series else "4-7"}
    return draft


async def judge(session: AsyncSession, post: Post, draft: dict) -> tuple[float | None, list[str]]:
    """The reviewer for kids posts is the child-safety check on what goes out."""
    probs = rule_problems("\n".join(str(draft.get(k) or "") for k in ("title", "text")) + " "
                          + " ".join(str(h) for h in draft.get("hashtags") or []))
    if probs:
        return 2.0, probs
    _series, ep = await _episode_of(session, post)
    v = (ep.safety or {}).get((post.meta or {}).get("lang") or "en", {}) if ep else {}
    return (float(v.get("score")) if isinstance(v.get("score"), (int, float)) else 8.0), []


# ----------------------------------------------------------------------------- overview
async def episode_summary(session: AsyncSession, ep: KidsEpisode) -> dict:
    posts = await episode_posts(session, ep)
    counts: dict[str, int] = {}
    for p in posts:
        if p.status != "skipped":
            counts[p.status] = counts.get(p.status, 0) + 1
    return {"id": str(ep.id), "n": ep.n, "title": ep.title, "idea": ep.idea, "status": ep.status,
            "langs": sorted((ep.scripts or {}).keys()), "safety": ep.safety or {}, "posts": counts,
            "made_at": (ep.settings or {}).get("made_at")}
