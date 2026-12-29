"""Academy courses on YouTube as playlists: every lesson video goes into its course's playlist, in lesson order.

One playlist per course, YouTube channel, language and format (full lessons and Shorts are kept apart, Hindi and
English too). Ids are kept in course.settings["playlists"][key] = {"id", "items": {lesson n: video id}}.
Creating playlists needs the youtube.force-ssl permission, which is turned on with "Reply to YouTube comments" when
Google is connected. Without it the video is still published; the course page shows what to do.
A playlist step never makes a publish fail."""

from __future__ import annotations

import logging
import uuid

from app.models import Course, Post, SocialAccount
from app.services.social import net
from app.services.social.common import PublishError, error_message

log = logging.getLogger(__name__)
API = "https://www.googleapis.com/youtube/v3"
NEEDS_PERMISSION = ("To group the lessons into a YouTube playlist, reconnect Google in Settings → Social accounts with "
                    "“Reply to YouTube comments” turned on (it adds the permission to manage playlists).")


def key_for(account_id, lang: str, fmt: str) -> str:
    return f"{account_id}:{lang or 'en'}:{'lesson' if fmt == 'lesson' else 'short'}"


def playlist_title(course: Course, lang: str, fmt: str) -> str:
    t = course.title.strip()
    if fmt != "lesson":
        t += " · Shorts"
    if lang == "hi":
        t += " (हिंदी)"
    return t[:150]


def _check(r, what: str) -> dict:
    if r.is_success:
        return r.json() if r.content else {}
    msg = error_message(r)
    low = msg.lower()
    if r.status_code == 403 and ("insufficient" in low or "scope" in low or "permission" in low):
        raise PublishError(NEEDS_PERMISSION, reconnect=True)
    raise PublishError(f"{what}: {msg}", retryable=r.status_code == 429 or r.status_code >= 500)


async def _ensure(c, tok: str, course: Course, key: str, lang: str, fmt: str, privacy: str) -> dict:
    """The course's playlist for this channel / language / format, made the first time (and again if it was
    deleted on YouTube)."""
    pls = dict((course.settings or {}).get("playlists") or {})
    entry = dict(pls.get(key) or {})
    h = {"Authorization": f"Bearer {tok}"}
    if entry.get("id"):
        r = await c.get(f"{API}/playlists", params={"part": "id", "id": entry["id"]}, headers=h)
        if r.is_success and (r.json().get("items") or []):
            return entry
        entry = {}  # gone on YouTube: make it again
    desc = (f"{course.topic or course.title}\n\nEvery lesson of the free course “{course.title}”, in order."
            if lang != "hi" else f"{course.topic or course.title}\n\nफ्री कोर्स “{course.title}” के सभी lessons, क्रम से।")
    body = {"snippet": {"title": playlist_title(course, lang, fmt), "description": desc[:5000],
                        "defaultLanguage": lang if lang in ("en", "hi") else "en"},
            "status": {"privacyStatus": privacy}}
    d = _check(await c.post(f"{API}/playlists", params={"part": "snippet,status"}, json=body, headers=h),
               "YouTube playlist")
    entry = {"id": d.get("id"), "items": {}, "url": f"https://www.youtube.com/playlist?list={d.get('id')}"}
    return entry


async def _insert(c, tok: str, playlist_id: str, video_id: str, position: int) -> None:
    h = {"Authorization": f"Bearer {tok}"}
    body = {"snippet": {"playlistId": playlist_id, "position": position,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
    r = await c.post(f"{API}/playlistItems", params={"part": "snippet"}, json=body, headers=h)
    if r.status_code == 400 and "position" in r.text.lower():  # playlist sorted another way on YouTube: just append
        body["snippet"].pop("position")
        r = await c.post(f"{API}/playlistItems", params={"part": "snippet"}, json=body, headers=h)
    _check(r, "YouTube playlist item")


def _save(course: Course, key: str, entry: dict, error: str | None) -> None:
    st = dict(course.settings or {})
    pls = dict(st.get("playlists") or {})
    pls[key] = entry
    st["playlists"] = pls
    if error:
        st["playlist_error"] = error
    else:
        st.pop("playlist_error", None)
    course.settings = st


async def add_video(session, tok: str, post: Post, account: SocialAccount, video_id: str) -> str | None:
    """Put a just-published lesson video into its course playlist at its lesson's place. Returns an error message
    (also saved on the course) or None. Never raises."""
    m = post.meta or {}
    if not m.get("course_id") or not m.get("lesson"):
        return None
    try:
        course = await session.get(Course, uuid.UUID(str(m["course_id"])))
    except (ValueError, TypeError):
        return None
    if course is None or (course.settings or {}).get("playlists_off"):
        return None
    lang, fmt, n = m.get("lang") or "en", m.get("course_format") or "short", int(m["lesson"])
    key = key_for(account.id, lang, fmt)
    privacy = (account.settings or {}).get("privacy") or "public"
    try:
        async with net.client() as c:
            entry = await _ensure(c, tok, course, key, lang, fmt, privacy)
            items = {int(k): v for k, v in (entry.get("items") or {}).items()}
            if video_id not in items.values():
                position = sum(1 for k in items if k < n)
                await _insert(c, tok, entry["id"], video_id, position)
                items[n] = video_id
            entry["items"] = {str(k): v for k, v in sorted(items.items())}
        _save(course, key, entry, None)
        post.meta = {**m, "playlist_id": entry["id"]}
        return None
    except PublishError as e:
        _save(course, key, dict(((course.settings or {}).get("playlists") or {}).get(key) or {}), str(e))
        log.info("playlist step skipped for %s: %s", post.id, e)
        return str(e)
    except Exception as e:  # noqa: BLE001 - the video is live; the playlist is a nicety
        log.warning("playlist step failed for %s: %s", post.id, e)
        return f"Couldn't add the video to the course playlist: {str(e)[:200]}"


async def sync_course(session, tok: str, course: Course) -> dict:
    """Put every published lesson video of the course into its playlists, in lesson order (for videos published
    before playlists existed, or after the permission was added)."""
    from sqlalchemy import select

    posts = (await session.scalars(select(Post).where(Post.platform == "youtube",
                                                      Post.meta["course_id"].as_string() == str(course.id)))).all()
    live = sorted((p for p in posts if p.external_id and p.status == "published" and (p.meta or {}).get("lesson")),
                  key=lambda p: int(p.meta["lesson"]))
    added, errors = 0, []
    accounts: dict = {}
    for p in live:
        acc = accounts.get(p.social_account_id) or await session.get(SocialAccount, p.social_account_id)
        if acc is None:
            continue
        accounts[p.social_account_id] = acc
        key = key_for(acc.id, (p.meta or {}).get("lang") or "en", (p.meta or {}).get("course_format") or "short")
        before = ((course.settings or {}).get("playlists") or {}).get(key, {}).get("items", {})
        err = await add_video(session, tok, p, acc, p.external_id)
        if err:
            errors.append(err)
            if NEEDS_PERMISSION in err:
                break
        elif p.external_id not in (before or {}).values():
            added += 1
    pls = (course.settings or {}).get("playlists") or {}
    return {"added": added, "videos": len(live), "error": errors[0] if errors else None,
            "playlists": [{"key": k, "url": v.get("url"), "count": len(v.get("items") or {})} for k, v in pls.items() if v.get("id")]}
