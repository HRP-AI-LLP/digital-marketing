"""A kids character's ACTION PACK: the character alive, made once on the computer's GPU and reused.

What a pack holds (c.settings["pack"]["items"], made in this order, one GPU job at a time):
- two STAGE pictures drawn from the reference picture with Qwen-Image-Edit: the whole character in a sunny meadow
  (for the actions) and a close-up (for talking and feelings). Without Qwen-Image-Edit the reference picture is used.
- a TURNAROUND: the same character seen from the side, the back and three-quarters (Qwen-Image-Edit only).
- MOVING CLIPS (Wan 2.2 TI2V 5B from a stage picture, about 3.4 s each): idle, walk, run, happy, wave, eat, dance,
  the feelings (surprised, sad, laughing, sleepy), and 3 actions true to the animal written by the AI (an elephant
  spraying water, a parrot flying, a turtle hiding in its shell).
- TALKING CLIPS (Wan 2.2 S2V, lip-sync) in the character's own voice: hello in English and in Hindi, and a little
  rhyme line ("sing").

The clips are stored as media (source "kids:pack") and shown on Characters → the character's action pack. A clip can
be made again on its own. Nothing here is a paid service.
"""
from __future__ import annotations

import logging
import random
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

MOVE_SIZE = (544, 704)  # portrait, the whole character (TI2V: multiples of 32)
MOVE_FRAMES = 81  # about 3.4 s at 24 fps
TALK_SIZE = (480, 640)
STAGE_SIZE = (768, 1024)

WALK = ("walks to the right across the meadow with steady, clear steps, legs moving one after another the way its real "
        "animal walks, body bobbing gently, ears and tail swaying, the meadow passing by")
RUN = ("runs to the right across the meadow, fast and playful, legs pumping the way its real animal runs, bouncing, ears "
       "flapping, full of energy")
# key, label, group, kind (move | talk), which stage (body | face | side), what happens
BASE_ACTIONS: list[tuple[str, str, str, str, str, str]] = [
    ("idle", "Idle", "Basics", "move", "body", "stands in place, breathing gently, blinking, looking around curiously, small natural movements"),
    ("walk", "Walk", "Basics", "move", "side", WALK),
    ("run", "Run", "Basics", "move", "side", RUN),
    ("happy", "Happy", "Basics", "move", "body", "is delighted, jumps up and down with joy, a big happy smile"),
    ("wave", "Wave", "Basics", "move", "body", "waves hello to the viewer in a friendly way (with a trunk, wing, paw or flipper as its body allows), smiling"),
    ("eat", "Eating", "Daily life", "move", "body", "eats its favourite food the way its real animal eats, happily munching"),
    ("dance", "Dance", "Songs", "move", "body", "dances happily to music, swaying and bouncing to the beat, cheerful"),
    ("surprised", "Surprised", "Feelings", "move", "face", "is surprised: eyes open wide, mouth makes an O, it leans back a little, then smiles"),
    ("sad", "Sad", "Feelings", "move", "face", "is a little sad: looks down, ears or head droop softly, then looks up hopefully"),
    ("laugh", "Laughing", "Feelings", "move", "face", "laughs heartily, eyes squeezed shut with joy, body shaking with giggles"),
    ("sleepy", "Sleepy", "Feelings", "move", "face", "is sleepy: yawns big, eyelids slowly close, head nods gently"),
]
TALK_LINES = {
    "talk_en": ("Talking (English)", "en", "Hello friends! I'm {name}. Let's play and learn together today!"),
    "talk_hi": ("Talking (Hindi)", "hi", "नमस्ते दोस्तों! मैं {name} हूँ। चलो आज साथ में खेलें और सीखें!"),
    "sing": ("Singing", "en", "La la la, the sun is bright, la la la, everything is right!"),
}
VIEWS = [("view_side", "Side view", "the same character seen exactly from the side (profile view), full body"),
         ("view_back", "Back view", "the same character seen from behind (back view), full body"),
         ("view_34", "Three-quarter view", "the same character in a three-quarter view, turned slightly to the left, full body")]
ANIMAL_ACTIONS = 3
SIDE_STAGE = ("the same character seen from the side (profile view), full body, in mid-step as if walking, facing to the "
              "right, in the same bright sunny green meadow with a few flowers and soft blue sky, lots of space in front of "
              "it, the whole character visible")


class PackError(Exception):
    pass


def _item(key: str, label: str, group: str, kind: str, **kw) -> dict:
    return {"key": key, "label": label, "group": group, "kind": kind, "status": "todo", "asset_id": None,
            "error": None, "seconds": None, **kw}


def base_items() -> list[dict]:
    items = [_item("stage_body", "Stage: whole body", "Stages", "stage", prompt=(
        "the same character, full body, standing in a bright sunny green meadow with a few flowers, soft blue sky, "
        "lots of space around it, centred, the whole character visible, facing the viewer")),
        _item("stage_side", "Stage: side-on", "Stages", "stage", prompt=SIDE_STAGE),
        _item("stage_face", "Stage: close-up", "Stages", "stage", prompt=(
            "the same character, close-up of the head and shoulders, facing the viewer, friendly expression, soft "
            "simple pastel background"))]
    items += [_item(k, label, "Turnaround", "view", prompt=p + ", plain soft pastel background, centred") for k, label, p in VIEWS]
    items += [_item(k, label, group, kind, stage=stage, prompt=p) for k, label, group, kind, stage, p in BASE_ACTIONS]
    items += [_item(k, label, "Talking" if k != "sing" else "Songs", "talk", stage="face", lang=lang, line=line)
              for k, (label, lang, line) in TALK_LINES.items()]
    return items


async def animal_actions(session, c) -> list[dict]:
    """3 actions only this kind of animal (or toy, creature) does, written by the AI; safe for small children."""
    from app.services import kids
    from app.services.llm import router as llm_router

    prompt = (
        f"A cheerful 3D cartoon character for small children: {c.name}, a {c.kind}. Looks: {c.look}. Personality: "
        f"{c.personality or 'friendly'}.\nList {ANIMAL_ACTIONS} short actions that its REAL animal (or thing) typically "
        "does and that make it recognisable and fun to watch, e.g. an elephant sprays water from its trunk and flaps "
        "its ears, a parrot flies and flaps its wings, a turtle hides in its shell and peeks out. Not the basics "
        "(walk, run, eat, dance, wave, feelings). Nothing scary, dangerous or unsafe for children to copy.\n"
        'Answer JSON: {"actions": [{"label": "2-3 words", "prompt": "one sentence: what the character does, how its '
        'body moves, in present tense, starting with a verb"}]}')
    out: list[dict] = []
    try:
        data = await llm_router.complete_json(session, "plan", prompt, temperature=0.7, max_tokens=600)
        for i, a in enumerate((data or {}).get("actions") or []):
            label, p = str(a.get("label") or "").strip()[:40], str(a.get("prompt") or "").strip()[:300]
            if label and p and not kids.rule_problems(f"{label} {p}"):
                out.append(_item(f"animal_{i + 1}", label, "True to the animal", "move", stage="body", prompt=p))
    except Exception as e:  # noqa: BLE001 - the pack is still made without them
        log.info("animal actions not written for %s: %s", c.name, e)
    return out[:ANIMAL_ACTIONS]


def pack_of(c) -> dict:
    import copy

    return copy.deepcopy((c.settings or {}).get("pack") or {})


def _save(c, pack: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    pack["updated_at"] = datetime.now(UTC).isoformat()
    c.settings = {**(c.settings or {}), "pack": pack}
    flag_modified(c, "settings")


async def plan(session, c, *, keys: list[str] | None = None, replan: bool = False) -> dict:
    """Start (or redo parts of) a character's pack: marks the items to make. keys: only these (made again)."""
    pack = pack_of(c)
    upgrade(pack)
    if replan or not pack.get("items"):
        items = base_items()
        extra = await animal_actions(session, c)
        at = next(i for i, it in enumerate(items) if it["group"] == "Feelings")
        items[at:at] = extra
        for it in items:
            if it.get("line"):
                it["line"] = it["line"].replace("{name}", c.name)
        old = {it["key"]: it for it in pack.get("items") or []}
        for it in items:  # a redo keeps what was made until its new version is ready
            if it["key"] in old and old[it["key"]].get("asset_id") and not replan:
                it.update(status="done", asset_id=old[it["key"]]["asset_id"])
        pack = {"items": items, "look": c.look, "ref_asset_id": str(c.ref_asset_id) if c.ref_asset_id else None}
    else:
        for it in pack["items"]:
            if keys is None and it["status"] in ("failed",) or keys is not None and it["key"] in keys:
                if it["status"] == "making":
                    it["requested_again"] = True  # being made right now: made once more after it
                it.update(status="todo", error=None)
            if keys is not None and it["kind"] == "stage" and it["key"] in keys:
                # a new stage picture: the clips made from it are made again too
                stage = it["key"].split("_", 1)[1]
                for other in pack["items"]:
                    if other.get("stage") == stage:
                        other.update(status="todo", error=None)
    pack["state"] = "making" if any(it["status"] == "todo" for it in pack["items"]) else "done"
    pack["requested_at"] = datetime.now(UTC).isoformat()
    _save(c, pack)
    return pack


def upgrade(pack: dict) -> bool:
    """Packs planned with the first close-up wording (it made the model drop an elephant's trunk): that close-up and
    the clips made from it are made again. True when something changed."""
    changed = False
    for it in pack.get("items") or []:
        if it["key"] == "stage_face" and "mouth clearly visible" in (it.get("prompt") or ""):
            it["prompt"] = it["prompt"].replace(" mouth clearly visible,", "")
            it.update(status="todo", error=None)
            for other in pack["items"]:
                if other.get("stage") == "face" and other["status"] != "todo":
                    other.update(status="todo", error=None)
            changed = True
    items = pack.get("items") or []
    for it in items:  # failed only because ComfyUI wasn't ready (no models listed): made again
        if it["status"] == "failed" and str(it.get("error") or "").startswith("needs "):
            it.update(status="todo", error=None)
            changed = True
    have = {it["key"] for it in items}
    if items:  # an item lost (two saves crossing): it comes back, to be made
        for i, base in enumerate(base_items()):
            if base["key"] not in have and base["key"] != "stage_side":
                items.insert(min(i, len(items)), base)
                changed = True
    if items and not any(it["key"] == "stage_side" for it in items):
        # walking and running facing the camera hardly looked like walking: they start side-on now
        at = next((i for i, it in enumerate(items) if it["key"] == "stage_face"), 1)
        items.insert(at, _item("stage_side", "Stage: side-on", "Stages", "stage", prompt=SIDE_STAGE))
        for it in items:
            if it["key"] in ("walk", "run"):
                it.update(stage="side", prompt=WALK if it["key"] == "walk" else RUN, status="todo", error=None)
        changed = True
    if changed:
        pack["state"] = "making"
    return changed


def next_item(pack: dict) -> dict | None:
    """Stages first (the clips start from them), then the rest in order."""
    items = pack.get("items") or []
    for it in items:
        if it["status"] in ("todo", "making") and it["kind"] == "stage":
            return it
    for it in items:
        if it["status"] in ("todo", "making"):
            return it
    return None


def summary(pack: dict) -> dict:
    items = pack.get("items") or []
    done = sum(1 for it in items if it["status"] == "done")
    return {"state": pack.get("state") or ("none" if not items else "done"), "done": done, "total": len(items),
            "failed": sum(1 for it in items if it["status"] == "failed")}


def compose_prompt(c, what: str) -> str:
    """A new picture of the character from its reference picture. Every body part is named as staying: asked for a
    close-up "with the mouth visible", the model once drew an elephant without its trunk."""
    what = what.replace(", mouth clearly visible", "")
    return (f"{what}. This is {c.name}: {c.look}. Keep the character exactly as in the picture: every part of its body "
            f"stays as it is (its trunk, beak, snout, ears, tail, shell, horns or wings, whatever it has, the same shape "
            f"and size), the same face, colours, clothes and proportions. Nothing is added or taken away. 3D animated "
            f"cartoon style.")


def _clip_prompt(c, action: str) -> str:
    from app.services.kids_media import STYLE

    what = {"animal": f"a real {c.kind}", "toy": "a toy come to life", "creature": "a friendly creature",
            "human": "a child"}.get(c.kind, "its real animal")
    return (f"{c.name}, {c.look}. {c.name} {action}. It moves naturally and expressively like {what}, in a lively "
            f"cartoon way, smooth motion, the same character throughout, the camera stays still. {STYLE}")


async def _asset_path(session, asset_id, tmp: Path, name: str) -> Path:
    import asyncio
    import shutil

    from app.services.kids_media import _asset_path as kids_asset

    src = await kids_asset(session, asset_id)
    if src is None or not Path(src).exists():
        raise PackError("a picture it needs is missing")
    out = tmp / name
    await asyncio.to_thread(shutil.copyfile, src, out)
    return out


async def make_item(session, an, c, pack: dict, it: dict, tmp: Path) -> str:
    """Make one item; returns the new asset id."""
    from app.services import kids_anim, kids_cast, media
    from app.services.media_render import probe, run_ffmpeg

    if not c.ref_asset_id:
        await kids_cast.make_picture(session, c)
        await session.commit()
    ref = await _asset_path(session, c.ref_asset_id, tmp, "ref.png")
    from app.services.media import release_db

    await release_db(session)  # the GPU work takes minutes: don't hold a database connection open meanwhile
    meta = {"kids_character_id": str(c.id), "pack_item": it["key"]}

    if it["kind"] in ("stage", "view"):
        w, h = STAGE_SIZE
        if not an.kit.get("can_compose"):
            if it["kind"] == "view":
                raise PackError("needs Qwen-Image-Edit in ComfyUI (the turnaround is drawn from the character's picture)")
            return str(c.ref_asset_id)  # the reference picture is the stage
        out = tmp / f"{it['key']}.png"
        got = await an._compose([ref], compose_prompt(c, it["prompt"]), w, h, out)
        if got is None:
            raise PackError("the picture couldn't be drawn")
        a = await media.store_file(session, c.organization_id, got, "png", source="kids:pack", kind="image",
                                   alt_text=f"{c.name}: {it['label']}", meta=meta)
        return str(a.id)

    stage = next((x for x in pack["items"] if x["key"] == f"stage_{it.get('stage') or 'body'}"), None)
    if not stage or not stage.get("asset_id"):
        raise PackError("its stage picture isn't made yet")
    pic = await _asset_path(session, stage["asset_id"], tmp, f"stage_{it.get('stage')}.png")
    await release_db(session)

    if it["kind"] == "move":
        if not an.kit.get("can_move"):
            raise PackError("needs Wan 2.2 TI2V 5B in ComfyUI (see Kids Social → series settings → animation)")
        w, h = MOVE_SIZE
        name = await an.upload(pic)
        clip = await an.run(kids_anim.ti2v_workflow(an.kit, name, _clip_prompt(c, it["prompt"]), w, h, MOVE_FRAMES,
                                                    random.randint(1, 2**31 - 1)), tmp / f"{it['key']}.mp4")
        dur = float((await probe(clip)).get("duration") or 0) or MOVE_FRAMES / kids_anim.TI2V_FPS
        a = await media.store_file(session, c.organization_id, clip, "mp4", source="kids:pack", kind="video",
                                   alt_text=f"{c.name}: {it['label']}", meta=meta, width=w, height=h, duration=dur)
        return str(a.id)

    # talk: the character's own voice, lip-synced
    if not an.kit.get("can_talk"):
        raise PackError("needs Wan 2.2 S2V in ComfyUI (lip-sync)")
    line = str(it.get("line") or "").replace("{name}", c.name)
    voice = await kids_cast.speak_as(session, kids_cast.row(c), line, it.get("lang") or "en", tmp / f"{it['key']}.mp3")
    wav = tmp / f"{it['key']}.wav"
    await run_ffmpeg(["-y", "-i", str(voice.path), "-ac", "1", "-ar", "16000", str(wav)])
    await release_db(session)
    prompt = _clip_prompt(c, "talks cheerfully to the viewer, mouth moving clearly with the words, friendly gestures")
    silent = await an._talk(pic, wav, prompt, True, tmp / f"{it['key']}_v.mp4", TALK_SIZE)
    out = tmp / f"{it['key']}.mp4"
    await run_ffmpeg(["-y", "-i", str(silent), "-i", str(voice.path), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                      "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)])
    dur = float((await probe(out)).get("duration") or 0) or None
    a = await media.store_file(session, c.organization_id, out, "mp4", source="kids:pack", kind="video",
                               alt_text=f"{c.name} says: {line}", meta={**meta, "line": line}, width=TALK_SIZE[0],
                               height=TALK_SIZE[1], duration=dur)
    return str(a.id)


async def _set_item(session, cid, key: str, **fields) -> None:
    """Change one item on a fresh copy of the pack and save it at once, so a change made meanwhile from the page (a
    clip asked for again, a new pack) isn't overwritten by the copy this task read minutes ago."""
    from app.models import KidsCharacter

    c = await session.get(KidsCharacter, cid, populate_existing=True)
    if c is None:
        return
    pack = pack_of(c)
    for it in pack.get("items") or []:
        if it["key"] == key:
            if fields.get("status") == "done" and it["status"] == "todo" and it.get("requested_again"):
                it.pop("requested_again", None)  # asked for again while it was being made: make it once more
                fields = {**fields, "status": "todo"}
            it.update(fields)
    pack["state"] = "making" if next_item(pack) else "done"
    _save(c, pack)
    await session.commit()


async def _ready(an) -> None:
    """ComfyUI answering without its models (just restarted, the computer waking up, or gone) looks like "no video
    model": every item would fail in seconds. Ask it again; still nothing, wait for it instead of failing the pack."""
    from app.services import kids_anim
    from app.services.jobs import WaitForNetwork

    if any(an.kit.get(k) for k in ("can_move", "can_talk", "can_compose")):
        return
    try:
        an.kit = await kids_anim.fetch_kit(an.http, an.base)
    except Exception as e:  # noqa: BLE001
        log.info("ComfyUI didn't answer: %s", e)
    if not any(an.kit.get(k) for k in ("can_move", "can_talk", "can_compose")):
        raise WaitForNetwork(300, "Waiting for ComfyUI on the computer to load its models")


async def work(session, org_id, progress) -> dict:
    """Make every waiting pack item of the organisation, oldest request first, one at a time (the GPU does one
    thing at a time). Picks up items asked for while it runs. Returns counts."""
    import tempfile

    from sqlalchemy import select

    from app.models import KidsCharacter
    from app.services import kids_anim

    from app.core.config import get_settings

    if get_settings().cloud:
        # The pack is made on the studio's laptop (its GPU, next to ComfyUI). The cloud copy only answers while the
        # laptop is off; if it made packs too, the two would work on the same pack at once.
        from app.services.jobs import WaitForNetwork

        raise WaitForNetwork(900, "Waiting for the studio's laptop: character packs are made there")
    made = failed = 0
    async with kids_anim.Animator.open(session) as an:
        if an is None:
            from app.services.jobs import WaitForNetwork

            raise WaitForNetwork(900, "Waiting for ComfyUI on the computer: character packs are made there")
        while True:
            everyone = (await session.scalars(select(KidsCharacter))).all()
            for c in everyone:
                p = pack_of(c)
                if upgrade(p):
                    _save(c, p)
                    log.info("pack of %s brought up to date: %d items", c.name, len(p.get("items") or []))
            await session.commit()
            chars = [c for c in everyone if next_item(pack_of(c)) is not None and c.status != "retired"]
            if not chars:
                break
            await _ready(an)
            c = min(chars, key=lambda x: pack_of(x).get("requested_at") or "")
            pack = pack_of(c)
            it = next_item(pack)
            n_done = summary(pack)["done"]
            await progress(f"{c.name}: {it['label']} ({n_done + 1} of {len(pack['items'])})…")
            cid, key, t0 = c.id, it["key"], time.monotonic()
            await _set_item(session, cid, key, status="making")
            try:
                with tempfile.TemporaryDirectory(prefix="kids-pack-") as d:
                    asset_id = await make_item(session, an, c, pack, it, Path(d))
                    # saved inside the try: a dropped database connection counts as this item failing (tried again)
                    await _set_item(session, cid, key, status="done", asset_id=asset_id, error=None,
                                    seconds=round(time.monotonic() - t0))
                made += 1
                continue
            except Exception as e:  # noqa: BLE001 - one item failing doesn't stop the pack
                from app.services.jobs import WaitForNetwork

                if isinstance(e, WaitForNetwork):
                    await session.rollback()
                    await _set_item(session, cid, key, status="todo")
                    raise
                log.warning("pack item %s failed: %s", key, e)
                await session.rollback()
                tries = int(it.get("tries") or 0) + 1
                dropped = "connection" in str(e).lower() and tries < 3  # the database dropped it: just try again
                await _set_item(session, cid, key, status="todo" if dropped else "failed",
                                error=None if dropped else str(e)[:300], seconds=round(time.monotonic() - t0), tries=tries)
                failed += 0 if dropped else 1
    return {"made": made, "failed": failed}
