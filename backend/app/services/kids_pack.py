"""A kids character's ACTION PACK (version 2): the character alive, made once on the computer's GPU and reused.

What a pack holds (c.settings["pack"]["items"], kids_pack_catalog.py, made one GPU job at a time):
- STAGES: 10 still pictures drawn from the reference picture with Qwen-Image-Edit, one per camera angle (front,
  close-ups, three-quarters, sides, back, from above, from below), all on a plain white background.
- a 3D MODEL (Stable Fast 3D / TripoSR / Hunyuan3D on the computer's helper) from the reference picture: turned with
  the mouse on the character's page (360°).
- 15 CATEGORIES of 15 clips each (Basics, Feelings, True to the animal, Daily life, Play, Learning, Greetings,
  Reactions, Dance & songs, Exercise & sports, Weather & seasons, Festivals, Good habits, 360° & camera, and Talking):
  moving clips made with Wan 2.2 TI2V 5B from the stage of their angle; talking clips lip-synced with Wan 2.2 S2V in
  the character's own voice (short lines, one clip each, so no joins), from the close-ups.
- every picture and clip is CUT OUT of its plain background afterwards (services/cutout.py, a separate task on the
  processor while the GPU goes on): transparent PNG and WebM, to lay over any scene. The plain version is kept too.

A clip can be made again on its own; a new stage makes the clips from it again. Nothing here is a paid service.
"""
from __future__ import annotations

import logging
import random
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.services import kids_pack_catalog as cat

log = logging.getLogger(__name__)

MOVE_SIZE = (544, 704)  # portrait, the whole character (TI2V: multiples of 32)
MOVE_FRAMES = 81  # about 3.4 s at 24 fps
TALK_SIZE = (480, 640)
STAGE_SIZE = (768, 1024)
ANIMAL_ACTIONS = 15
SIDE_STAGES = {"walk": "side_right", "run": "side_left", "hop": "side_right", "march": "side_right",
               "skip": "side_left", "tiptoe": "side_right"}  # moving across: filmed from the side


class PackError(Exception):
    pass


def _item(key: str, label: str, group: str, kind: str, **kw) -> dict:
    return {"key": key, "label": label, "group": group, "kind": kind, "status": "todo", "asset_id": None,
            "error": None, "seconds": None, **kw}


def _move_items(cat_key: str, group: str, face: bool, actions: list[tuple[str, str, str]]) -> list[dict]:
    angles = cat.FACE_ANGLES if face else cat.ANGLES
    out = []
    for i, (key, label, action) in enumerate(actions):
        stage = SIDE_STAGES.get(key) if cat_key == "basics" else None
        out.append(_item(f"{cat_key}.{key}", label, group, "move", stage=stage or angles[i % len(angles)],
                         camera=cat.CAMERAS[i % len(cat.CAMERAS)], prompt=action, category=cat_key))
    return out


def base_items(animal: list[tuple[str, str, str]] | None = None) -> list[dict]:
    items = [_item(f"stage_{k}", label, "Angles", "stage", prompt=p) for k, label, p in cat.STAGES]
    items.append(_item("model3d", "3D model (360°)", "Angles", "model3d"))
    for cat_key, group, face, actions in cat.CATEGORIES:
        if cat_key == "true_animal":
            items += _move_items(cat_key, group, face, list(animal or []))
            continue
        items += _move_items(cat_key, group, face, actions)
        if cat_key == "feelings":  # talking next to the feelings
            for i, (lang, line) in enumerate(cat.TALK_LINES):
                items.append(_item(f"talk.{i + 1}", ("🇮🇳 " if lang == "hi" else "") + line.split("!")[0][:28],
                                   "Talking", "talk", stage="face34" if i % 3 == 2 else "face", lang=lang, line=line,
                                   category="talking"))
    return items


async def animal_actions(session, c, n: int = ANIMAL_ACTIONS) -> list[tuple[str, str, str]]:
    """Actions only this kind of animal (or toy, creature) does, written by the AI; safe for small children."""
    from app.services import kids
    from app.services.llm import router as llm_router

    prompt = (
        f"A cheerful 3D cartoon character for small children: {c.name}, a {c.kind}. Looks: {c.look}. Personality: "
        f"{c.personality or 'friendly'}.\nList {n} different short actions that its REAL animal (or thing) typically "
        "does and that make it recognisable and fun to watch, e.g. an elephant sprays water from its trunk, flaps "
        "its ears, trumpets, picks up a fruit with its trunk; a parrot flies, flaps its wings, cracks a seed; a turtle "
        "hides in its shell and peeks out. Not the basics (walk, run, eat, dance, wave, feelings). Nothing scary, "
        "dangerous or unsafe for children to copy.\n"
        'Answer JSON: {"actions": [{"label": "2-3 words", "prompt": "one sentence: what the character does, how its '
        'body moves, in present tense, starting with a verb"}]}')
    out: list[tuple[str, str, str]] = []
    try:
        data = await llm_router.complete_json(session, "plan", prompt, temperature=0.7, max_tokens=2000)
        for a in (data or {}).get("actions") or []:
            label, p = str(a.get("label") or "").strip()[:40], str(a.get("prompt") or "").strip()[:300]
            if label and p and not kids.rule_problems(f"{label} {p}"):
                out.append((f"a{len(out) + 1}", label, p))
    except Exception as e:  # noqa: BLE001 - the pack is still made without them
        log.info("animal actions not written for %s: %s", c.name, e)
    return out[:n]


def pack_of(c) -> dict:
    import copy

    return copy.deepcopy((c.settings or {}).get("pack") or {})


def _save(c, pack: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    pack["updated_at"] = datetime.now(UTC).isoformat()
    c.settings = {**(c.settings or {}), "pack": pack}
    flag_modified(c, "settings")


def _stage_key(it: dict) -> str | None:
    return it["key"].split("_", 1)[1] if it["kind"] == "stage" else None


async def plan(session, c, *, keys: list[str] | None = None, replan: bool = False) -> dict:
    """Start (or redo parts of) a character's pack: marks the items to make. keys: only these (made again).
    replan, or a pack of an older version: a whole new pack."""
    pack = pack_of(c)
    upgrade(pack)
    if replan or not pack.get("items") or pack.get("version") != cat.PACK_VERSION:
        items = base_items(await animal_actions(session, c))
        for it in items:
            if it.get("line"):
                it["line"] = it["line"].replace("{name}", c.name)
                it["label"] = it["label"].replace("{name}", c.name)
        pack = {"version": cat.PACK_VERSION, "items": items, "look": c.look,
                "ref_asset_id": str(c.ref_asset_id) if c.ref_asset_id else None}
    else:
        for it in pack["items"]:
            if keys is None and it["status"] in ("failed",) or keys is not None and it["key"] in keys:
                if it["status"] == "making":
                    it["requested_again"] = True  # being made right now: made once more after it
                it.update(status="todo", error=None)
            if keys is not None and it["kind"] == "stage" and it["key"] in keys:
                stage = _stage_key(it)  # a new stage picture: the clips made from it are made again too
                for other in pack["items"]:
                    if other.get("stage") == stage:
                        other.update(status="todo", error=None)
    pack["state"] = "making" if any(it["status"] == "todo" for it in pack["items"]) else "done"
    pack["requested_at"] = datetime.now(UTC).isoformat()
    _save(c, pack)
    return pack


def upgrade(pack: dict) -> bool:
    """Put a damaged or stopped pack right. True when something changed. An older version (1) is left as it is: it
    shows as out of date and "New pack" makes version 2."""
    items = pack.get("items") or []
    if not items or pack.get("version") != cat.PACK_VERSION:
        return False
    changed = False
    for it in items:  # failed only because ComfyUI wasn't ready (no models listed): made again
        if it["status"] == "failed" and str(it.get("error") or "").startswith("needs "):
            it.update(status="todo", error=None)
            changed = True
    have = {it["key"] for it in items}
    for i, base in enumerate(base_items()):  # an item lost (two saves crossing): it comes back, to be made
        if base["key"] not in have:
            items.insert(min(i, len(items)), base)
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
            "failed": sum(1 for it in items if it["status"] == "failed"),
            "cut_out": sum(1 for it in items if it.get("cutout_id")), "version": pack.get("version") or 1}


def compose_prompt(c, what: str) -> str:
    """A new picture of the character from its reference picture. Every body part is named as staying: asked for a
    close-up "with the mouth visible", the model once drew an elephant without its trunk."""
    what = what.replace(", mouth clearly visible", "")
    return (f"{what}. This is {c.name}: {c.look}. Keep the character exactly as in the picture: every part of its body "
            f"stays as it is (its trunk, beak, snout, ears, tail, shell, horns or wings, whatever it has, the same shape "
            f"and size), the same face, colours, clothes and proportions. Nothing is added or taken away. 3D animated "
            f"cartoon style.")


def _clip_prompt(c, action: str, camera: str = "the camera stays still") -> str:
    what = {"animal": f"a real {c.kind}", "toy": "a toy come to life", "creature": "a friendly creature",
            "human": "a child"}.get(c.kind, "its real animal")
    return (f"{c.name}, {c.look}. {c.name} {action}. It moves naturally and expressively like {what}, in a lively "
            f"cartoon way, smooth motion, the same character throughout, {camera}. Plain pure white background, "
            f"nothing else in the picture. Bright colourful 3D animated cartoon for young children, Pixar-like soft "
            f"lighting, cute rounded shapes.")


TALK_PROMPT = ("talks happily to the viewer: its mouth opens and closes clearly with every word (big, clear mouth "
               "movements under its trunk or beak), friendly eyes, small happy head movements")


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


def _stage_of(pack: dict, it: dict) -> dict | None:
    want = it.get("stage") or "front"
    legacy = {"body": "front", "side": "side_right"}  # version 1 names
    for k in (want, legacy.get(want, want)):
        got = next((x for x in pack["items"] if x["key"] == f"stage_{k}"), None)
        if got:
            return got
    return None


async def make_item(session, an, c, pack: dict, it: dict, tmp: Path) -> str:
    """Make one item (its plain-background version); returns the new asset id."""
    from app.services import kids_anim, kids_cast, media
    from app.services.media import release_db
    from app.services.media_render import probe, run_ffmpeg

    if not c.ref_asset_id:
        await kids_cast.make_picture(session, c)
        await session.commit()
    ref = await _asset_path(session, c.ref_asset_id, tmp, "ref.png")
    await release_db(session)  # the GPU work takes minutes: don't hold a database connection open meanwhile
    meta = {"kids_character_id": str(c.id), "pack_item": it["key"]}

    if it["kind"] == "model3d":
        from app.services import model3d_gen

        a = await model3d_gen.model_from_image(session, c.organization_id, ref.read_bytes(), f"{c.name} 3D",
                                               remove_background=True, extra_meta=meta)
        return str(a.id)

    if it["kind"] in ("stage", "view"):
        w, h = STAGE_SIZE
        if not an.kit.get("can_compose"):
            if it["kind"] == "view" or _stage_key(it) != "front":
                raise PackError("needs Qwen-Image-Edit in ComfyUI (the angles are drawn from the character's picture)")
            return str(c.ref_asset_id)  # the reference picture is the front stage
        out = tmp / f"{it['key']}.png"
        got = await an._compose([ref], compose_prompt(c, it["prompt"]), w, h, out)
        if got is None:
            raise PackError("the picture couldn't be drawn")
        a = await media.store_file(session, c.organization_id, got, "png", source="kids:pack", kind="image",
                                   alt_text=f"{c.name}: {it['label']}", meta=meta)
        return str(a.id)

    stage = _stage_of(pack, it)
    if not stage or not stage.get("asset_id"):
        raise PackError("its stage picture isn't made yet")
    pic = await _asset_path(session, stage["asset_id"], tmp, f"stage_{it.get('stage')}.png")
    await release_db(session)

    if it["kind"] == "move":
        if not an.kit.get("can_move"):
            raise PackError("needs Wan 2.2 TI2V 5B in ComfyUI (see Kids Social → series settings → animation)")
        w, h = MOVE_SIZE
        name = await an.upload(pic)
        clip = await an.run(kids_anim.ti2v_workflow(an.kit, name, _clip_prompt(c, it["prompt"], it.get("camera") or
                                                                               "the camera stays still"),
                                                    w, h, MOVE_FRAMES, random.randint(1, 2**31 - 1)),
                            tmp / f"{it['key'].replace('.', '_')}.mp4")
        dur = float((await probe(clip)).get("duration") or 0) or MOVE_FRAMES / kids_anim.TI2V_FPS
        a = await media.store_file(session, c.organization_id, clip, "mp4", source="kids:pack", kind="video",
                                   alt_text=f"{c.name}: {it['label']}", meta=meta, width=w, height=h, duration=dur)
        return str(a.id)

    # talk: the character's own voice, lip-synced (short lines: one clip, no joins)
    if not an.kit.get("can_talk"):
        raise PackError("needs Wan 2.2 S2V in ComfyUI (lip-sync)")
    line = str(it.get("line") or "").replace("{name}", c.name)
    base = it["key"].replace(".", "_")
    voice = await kids_cast.speak_as(session, kids_cast.row(c), line, it.get("lang") or "en", tmp / f"{base}.mp3")
    wav = tmp / f"{base}.wav"
    await run_ffmpeg(["-y", "-i", str(voice.path), "-ac", "1", "-ar", "16000", str(wav)])
    await release_db(session)
    silent = await an._talk(pic, wav, _clip_prompt(c, TALK_PROMPT), True, tmp / f"{base}_v.mp4", TALK_SIZE)
    out = tmp / f"{base}.mp4"
    await run_ffmpeg(["-y", "-i", str(silent), "-i", str(voice.path), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                      "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)])
    dur = float((await probe(out)).get("duration") or 0) or None
    a = await media.store_file(session, c.organization_id, out, "mp4", source="kids:pack", kind="video",
                               alt_text=f"{c.name} says: {line}", meta={**meta, "line": line}, width=TALK_SIZE[0],
                               height=TALK_SIZE[1], duration=dur)
    return str(a.id)


# ----------------------------------------------------------------------------- cut-outs (processor, beside the GPU)
async def cut_item(session, cid, key: str) -> str | None:
    """The transparent version of a made item (PNG for a picture, WebM for a clip); saved on the item as cutout_id."""
    import asyncio
    import tempfile

    from app.models import KidsCharacter, MediaAsset
    from app.services import cutout, media
    from app.services.media_render import probe

    if not cutout.available():
        return None
    c = await session.get(KidsCharacter, cid)
    if c is None:
        return None
    it = next((x for x in pack_of(c).get("items") or [] if x["key"] == key), None)
    if not it or not it.get("asset_id") or it["kind"] == "model3d":
        return None
    src_asset = await session.get(MediaAsset, uuid.UUID(str(it["asset_id"])))
    if src_asset is None:
        return None
    from app.services.media import release_db

    async with _CUT_LOCK:
        with tempfile.TemporaryDirectory(prefix="kids-cut-") as d:
            tmp = Path(d)
            src = await _asset_path(session, it["asset_id"], tmp, "src" + (".png" if src_asset.kind == "image" else ".mp4"))
            await release_db(session)
            meta = {"kids_character_id": str(c.id), "pack_item": key, "transparent": True, "cut_from": str(src_asset.id)}
            if src_asset.kind == "image":
                data = await cutout.cut_image(src.read_bytes())
                a = await media.store_bytes(session, c.organization_id, data, "png", source="kids:pack", kind="image",
                                            alt_text=f"{c.name}: {it['label']} (transparent)", meta=meta)
            else:
                info = await probe(src)
                audio = None
                if info.get("has_audio"):
                    audio = tmp / "sound.m4a"
                    from app.services.media_render import run_ffmpeg

                    await run_ffmpeg(["-y", "-i", str(src), "-vn", "-c:a", "copy", str(audio)])
                out = await cutout.cut_video(src, tmp, audio=audio)
                a = await media.store_file(session, c.organization_id, out, out.suffix.lstrip("."), source="kids:pack",
                                           kind="video", alt_text=f"{c.name}: {it['label']} (transparent)", meta=meta,
                                           width=src_asset.width, height=src_asset.height,
                                           duration=src_asset.duration_s)
    await _set_item(session, cid, key, cutout_id=str(a.id))
    await asyncio.sleep(0)
    return str(a.id)


import asyncio as _asyncio  # noqa: E402

_CUT_LOCK = _asyncio.Lock()  # one cut-out at a time: it takes every processor core


async def _queue_cut(session, org_id, cid, key: str) -> None:
    from app.services import cutout
    from app.services.jobs import enqueue

    if not cutout.available():
        return
    await enqueue(session, "kids.pack_cutout", org_id, {"character_id": str(cid), "key": key},
                  dedupe_key=f"kids.pack_cutout:{cid}:{key}", priority=7)
    await session.commit()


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
                                    seconds=round(time.monotonic() - t0), cutout_id=None)
                    if it["kind"] != "model3d":
                        await _queue_cut(session, c.organization_id, cid, key)  # on the processor, beside the GPU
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
