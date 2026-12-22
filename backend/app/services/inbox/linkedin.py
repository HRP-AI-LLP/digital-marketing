"""LinkedIn company page activity (Community Management API: r_organization_social to read, w_organization_social
to reply as the page).

Collect, for the page's recent posts (GET /rest/posts?q=author: also the ones posted on LinkedIn itself):
- comments and the replies under them: GET /rest/socialActions/{post urn}/comments;
- reactions: GET /rest/reactions/(entity:{post urn})?q=entity (kind "reaction", in the Activity tab);
- mentions of the page and reshares: GET /rest/organizationalEntityNotifications (kinds "mention" and "share").
Reply: POST /rest/socialActions/{comment urn}/comments with the page as actor and parentComment set.
LinkedIn doesn't let apps look up members' names (only their URNs may be stored), so people show as "LinkedIn member"
with a link to the post. Personal profiles can't be read at all (r_member_social is closed) and LinkedIn has no
messaging API.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import quote

import httpx

from app.models import SocialAccount
from app.models.inbox import InboxItem
from app.services.inbox.base import CollectContext, Incoming, InboxPermissionError, parse_time
from app.services.social import common, net
from app.services.social import linkedin as li
from app.services.social.common import account_tokens

log = logging.getLogger("inbox.linkedin")
MAX_POSTS = 20
REACTIONS = {"LIKE": "👍 Like", "PRAISE": "👏 Celebrate", "EMPATHY": "❤️ Love", "INTEREST": "💡 Insightful",
             "APPRECIATION": "🤝 Support", "ENTERTAINMENT": "😄 Funny", "MAYBE": "🤔 Curious"}


def granted(account: SocialAccount) -> list[str]:
    scope = account_tokens(account).get("scope") or ""
    return sorted(set((scope if isinstance(scope, str) else " ".join(scope)).replace(",", " ").split()))


def _linkedin_said(r: httpx.Response) -> str:
    try:
        d = r.json()
    except ValueError:
        return (r.text or "")[:200]
    return str(d.get("message") or d.get("error_description") or d.get("serviceErrorCode") or "")[:300]


# Since June 2023 LinkedIn's comment, reaction and social-metadata APIs (/socialActions, /reactions,
# /socialMetadata) need the *_feed permissions; r_organization_social alone gets "Not enough permissions to access:
# partnerApiSocialActions.GET_ALL". r_organization_social still covers the page's posts (/posts).
FEED_READ = "r_organization_social_feed"
FEED_WRITE = "w_organization_social_feed"


def _has(got: list[str], permission: str) -> bool:
    return permission in got


def _check(r: httpx.Response, what: str, permission: str, account: SocialAccount | None = None,
           platform: str = "linkedin_org") -> dict:
    """LinkedIn's answer, or a clear error. A 403 says what LinkedIn granted and what it said, and tells a missing
    permission apart from a refusal with the permission granted (page role, API access not active)."""
    if r.status_code == 403:
        got = granted(account) if account is not None else []
        said = _linkedin_said(r)
        said_txt = f" LinkedIn said: \u201c{said}\u201d." if said else ""
        if got and _has(got, permission):
            raise common.PublishError(
                f"LinkedIn refused {what} although it granted {permission}.{said_txt} Usually the LinkedIn user who "
                "connected the page isn't a Super admin of it (LinkedIn → the page → Settings → Manage admins), or the "
                "app's Community Management API access isn't active yet (developer portal → the app → Products).",
                reconnect=False)
        extra = "; ".join(x for x in (f"LinkedIn granted only: {', '.join(got)}" if got else "",
                                      f"it said \u201c{said}\u201d" if said else "") if x)
        raise InboxPermissionError(platform, permission, what + (f" ({extra})" if extra else ""))
    return common.ok_json(r, what)


def _post_url(urn: str) -> str:
    return f"https://www.linkedin.com/feed/update/{urn}/"


def _who(actor: str, org_urn: str) -> str:
    if actor == org_urn:
        return "HRP AI"
    return "A LinkedIn page" if actor.startswith("urn:li:organization") else "LinkedIn member"


async def page_posts(c: httpx.AsyncClient, tok: str, org_urn: str, account: SocialAccount) -> dict[str, dict]:
    """The page's recent posts, newest first: {urn: {"url", "text"}} (posted from here or on LinkedIn)."""
    r = await c.get(f"{li.REST}/posts", params={"q": "author", "author": org_urn, "count": MAX_POSTS,
                                                "sortBy": "LAST_MODIFIED"},
                    headers={**li.headers(tok, False), "X-RestLi-Method": "FINDER"})
    got = granted(account)
    if r.status_code >= 400 and r.status_code != 401 and not (r.status_code == 403 and got and not _has(got, "r_organization_social")):
        # not available (the permission itself is there): the studio's own posts are still checked
        log.info("linkedin page posts: %s %s", r.status_code, r.text[:200])
        return {}
    d = _check(r, "LinkedIn page posts", "r_organization_social", account)
    out: dict[str, dict] = {}
    for el in d.get("elements") or []:
        urn = el.get("id")
        if urn:
            out[urn] = {"url": _post_url(urn), "text": (el.get("commentary") or "")[:500]}
    return out


def _tok(account: SocialAccount) -> str:
    tok = account_tokens(account).get("access_token")
    if not tok:
        raise common.PublishError("No access token stored. Connect the account again.", reconnect=True)
    return tok


def _comment_urn(el: dict) -> str | None:
    return el.get("commentUrn") or el.get("$URN") or (
        f"urn:li:comment:({el['object']},{el['id']})" if el.get("object") and el.get("id") else None)


def _to_incoming(el: dict, *, post_urn: str, post_url: str | None, org_urn: str, parent: str | None) -> Incoming | None:
    urn = _comment_urn(el)
    if not urn:
        return None
    actor = el.get("actor") or ""
    own = actor == org_urn
    text = ((el.get("message") or {}).get("text") or "").strip()
    who = "HRP AI" if own else ("A LinkedIn page" if actor.startswith("urn:li:organization") else "LinkedIn member")
    created = (el.get("created") or {}).get("time")
    return Incoming(
        external_id=urn, kind="reply" if parent else "comment", text=text,
        published_at=parse_time(created / 1000 if isinstance(created, (int, float)) else created),
        author_name=who, author_external_id=actor or None, url=post_url, parent_external_id=parent,
        thread_key=parent or urn, external_post_id=post_urn, external_post_url=post_url, is_own=own,
        engagement=((el.get("likesSummary") or {}).get("totalLikes") or None),
        raw={"post_urn": post_urn, "comment_urn": urn, "actor": actor},
    )


async def collect(session, account: SocialAccount, ctx: CollectContext) -> list[Incoming]:
    tok = _tok(account)
    org_urn = li.author_urn(account)
    out: list[Incoming] = []
    async with net.client() as c:
        posts = {urn: {"url": ref.url or _post_url(urn), "text": None} for urn, ref in ctx.posts.items()}
        for urn, p in (await page_posts(c, tok, org_urn, account)).items():
            posts.setdefault(urn, p)
        for post_urn, ref in list(posts.items())[:MAX_POSTS]:
            ref = SimpleNamespace(url=ref["url"], text=ref["text"])
            d = _check(await c.get(f"{li.REST}/socialActions/{quote(post_urn, safe='')}/comments",
                                   params={"count": 50}, headers=li.headers(tok, False)),
                       "LinkedIn comments", FEED_READ, account)
            for el in d.get("elements") or []:
                it = _to_incoming(el, post_urn=post_urn, post_url=ref.url, org_urn=org_urn, parent=None)
                if it is None or (it.published_at and it.published_at < ctx.since):
                    continue
                out.append(it)
                if int(((el.get("commentsSummary") or {}).get("aggregatedTotalComments")) or 0) > 0:
                    rd = _check(await c.get(f"{li.REST}/socialActions/{quote(it.external_id, safe='')}/comments",
                                            params={"count": 50}, headers=li.headers(tok, False)),
                                "LinkedIn replies", FEED_READ, account)
                    for rel in rd.get("elements") or []:
                        rit = _to_incoming(rel, post_urn=post_urn, post_url=ref.url, org_urn=org_urn,
                                           parent=it.external_id)
                        if rit is not None:
                            out.append(rit)
            out.extend(await _reactions(c, tok, post_urn, ref, org_urn, ctx))
        out.extend(await _page_activity(c, tok, org_urn, posts, ctx))
    return out


async def _reactions(c: httpx.AsyncClient, tok: str, post_urn: str, ref, org_urn: str, ctx: CollectContext) -> list[Incoming]:
    """Who reacted to a page post (newest first). Reactions are activity, not things to answer."""
    # Rest.li wants the parentheses of sort as they are (an encoded "(value:…)" is an "Invalid param")
    r = await c.get(f"{li.REST}/reactions/(entity:{quote(post_urn, safe='')})"
                    "?q=entity&sort=(value:REVERSE_CHRONOLOGICAL)&count=50", headers=li.headers(tok, False))
    if r.status_code >= 400 and r.status_code != 401:  # reactions are extra: comments are still collected
        note = (f"LinkedIn didn't share reactions (the sign-in needs {FEED_READ})." if r.status_code == 403
                else f"LinkedIn didn't share reactions: {_linkedin_said(r) or r.status_code}")
        if note not in ctx.notes:
            ctx.notes.append(note)
        log.info("linkedin reactions %s: %s %s", post_urn, r.status_code, r.text[:300])
        return []
    out: list[Incoming] = []
    for el in common.ok_json(r, "LinkedIn reactions").get("elements") or []:
        rid = el.get("id")
        created = el.get("created") or {}
        actor = created.get("actor") or el.get("actor") or ""
        if not rid or actor == org_urn:
            continue
        when = created.get("time")
        it = Incoming(
            external_id=rid, kind="reaction", text=REACTIONS.get(el.get("reactionType") or "", "Reacted"),
            published_at=parse_time(when / 1000 if isinstance(when, (int, float)) else when),
            author_name=_who(actor, org_urn), author_external_id=actor or None, url=ref.url,
            thread_key=f"reactions:{post_urn}", external_post_id=post_urn, external_post_url=ref.url,
            post_snippet=getattr(ref, "text", None), raw={"post_urn": post_urn, "reaction": el.get("reactionType")},
        )
        if it.published_at and it.published_at < ctx.since:
            break  # newest first
        out.append(it)
    return out


async def _page_activity(c: httpx.AsyncClient, tok: str, org_urn: str, posts: dict, ctx: CollectContext) -> list[Incoming]:
    """Mentions of the page in other posts, and reshares of the page's posts (LinkedIn's page activity feed)."""
    r = await c.get(f"{li.REST}/organizationalEntityNotifications?q=criteria&actions=List(SHARE_MENTION,SHARE)"
                    f"&organizationalEntity={quote(org_urn, safe='')}&count=50", headers=li.headers(tok, False))
    if r.status_code >= 400 and r.status_code != 401:  # extra: comments are still collected
        ctx.notes.append("LinkedIn didn't share page mentions and reshares"
                         + (f": {_linkedin_said(r)}" if r.status_code != 403 else " (needs the Community Management API)."))
        log.info("linkedin page activity: %s %s", r.status_code, r.text[:300])
        return []
    out: list[Incoming] = []
    for el in common.ok_json(r, "LinkedIn page activity").get("elements") or []:
        act, gen, src = el.get("action"), el.get("generatedActivity"), el.get("sourcePost")
        when = el.get("lastModifiedAt")
        if not gen or act not in ("SHARE_MENTION", "SHARE"):
            continue
        it = Incoming(
            external_id=f"li-note:{el.get('notificationId') or gen}", kind="mention" if act == "SHARE_MENTION" else "share",
            text="Mentioned your page in a post" if act == "SHARE_MENTION" else "Reshared your post",
            published_at=parse_time(when / 1000 if isinstance(when, (int, float)) else when),
            author_name="LinkedIn member", url=_post_url(gen), thread_key=f"li-note:{gen}",
            external_post_id=src, external_post_url=(posts.get(src) or {}).get("url") if src else None,
            post_snippet=(posts.get(src) or {}).get("text") if src else None,
            raw={"action": act, "generated_activity": gen, "source_post": src},
        )
        if it.published_at and it.published_at < ctx.since:
            continue
        out.append(it)
    return out


async def reply(session, account: SocialAccount, item: InboxItem, text: str, state: dict) -> tuple[str, str | None]:
    tok = _tok(account)
    raw = item.raw or {}
    post_urn = raw.get("post_urn") or item.external_post_id
    comment_urn = raw.get("comment_urn") or item.external_id
    if not post_urn or not comment_urn:
        raise common.PublishError("This LinkedIn comment is missing its post reference. Open it on LinkedIn to reply.")
    body = {"actor": li.author_urn(account), "object": post_urn, "message": {"text": text},
            "parentComment": comment_urn}
    async with net.client() as c:
        r = await c.post(f"{li.REST}/socialActions/{quote(comment_urn, safe='')}/comments", json=body,
                         headers=li.headers(tok))
    if r.status_code == 403:
        raise InboxPermissionError("linkedin_org", FEED_WRITE, "Replying on LinkedIn")
    d = common.ok_json(r, "Replying on LinkedIn") if r.content else {}
    new = (d or {}).get("commentUrn") or (d or {}).get("$URN") or r.headers.get("x-restli-id") or r.headers.get("x-linkedin-id")
    return str(new or ""), item.external_post_url


# ------------------------------------------------------------------ personal profile: counts only
# LinkedIn doesn't let apps read the comments or reactions on a member's own posts (r_member_social is closed). What it
# does share, through the Community Management API's r_member_postAnalytics, is how many comments, reactions and
# reshares each post has. The Activity tab shows those counts as they grow, with a link to open the post and reply.
POST_ANALYTICS = "r_member_postAnalytics"
COUNT_POSTS = 10
METRICS = (("COMMENT", "comment", "comments"), ("REACTION", "reaction", "reactions"), ("RESHARE", "reshare", "reshares"))


async def _analytics_token(session, account: SocialAccount) -> str | None:
    """A token with r_member_postAnalytics for this member: the profile's own, or the company-pages app's (same
    LinkedIn user signs in to both)."""
    from sqlalchemy import select

    if POST_ANALYTICS in granted(account):
        return account_tokens(account).get("access_token")
    rows = (await session.scalars(select(SocialAccount).where(
        SocialAccount.platform == "linkedin_org", SocialAccount.status == "connected"))).all()
    for a in rows:
        if POST_ANALYTICS in granted(a) and a.connected_by in (None, account.connected_by):
            return account_tokens(a).get("access_token")
    return None


def _entity(urn: str) -> str:
    kind = "ugc" if ":ugcPost:" in urn else "share"
    return f"({kind}:{quote(urn, safe='')})"


async def collect_person(session, account: SocialAccount, ctx: CollectContext) -> list[Incoming]:
    tok = await _analytics_token(session, account)
    if not tok:
        raise InboxPermissionError("linkedin_person", POST_ANALYTICS, "Comment and reaction counts on your profile's posts")
    counts: dict = dict(ctx.state.get("counts") or {})
    out: list[Incoming] = []
    refused = 0
    posts = list(ctx.posts.items())[:COUNT_POSTS]
    async with net.client() as c:
        for urn, ref in posts:
            now: dict[str, int] = {}
            for metric, key, _ in METRICS:
                r = await c.get(f"{li.REST}/memberCreatorPostAnalytics?q=entity&entity={_entity(urn)}"
                                f"&queryType={metric}&aggregation=TOTAL", headers=li.headers(tok, False))
                if r.status_code in (403, 404):
                    refused += 1
                    break
                d = common.ok_json(r, "LinkedIn post analytics")
                now[key] = sum(int(el.get("count") or 0) for el in d.get("elements") or [])
            if len(now) < len(METRICS):
                continue
            before = counts.get(urn) or {}
            counts[urn] = now
            if now == before or not any(now.values()):
                continue
            parts = []
            for _, key, label in METRICS:
                n, grew = now[key], now[key] - int(before.get(key) or 0)
                if n:
                    parts.append(f"{n} {label if n != 1 else label[:-1]}" + (f" (+{grew})" if before and grew > 0 else ""))
            out.append(Incoming(
                external_id=f"li-count:{urn}:{now['comment']}:{now['reaction']}:{now['reshare']}", kind="count",
                text="Your post has " + ", ".join(parts) + ". LinkedIn doesn't let apps read profile comments: "
                     "open the post to read and answer them.",
                published_at=datetime.now(UTC), author_name="LinkedIn", url=ref.url or _post_url(urn),
                thread_key=f"counts:{urn}", external_post_id=urn, external_post_url=ref.url or _post_url(urn),
                post_snippet=(ref.text or "")[:500] or None, engagement=now["reaction"],
                raw={"post_urn": urn, **now}))
    if posts and refused >= len(posts):
        raise InboxPermissionError("linkedin_person", POST_ANALYTICS, "Comment and reaction counts on your profile's posts")
    if not posts:
        ctx.notes.append("No posts published from the studio on this profile in the last 30 days: counts are kept for "
                         "those posts (LinkedIn doesn't let apps list a profile's posts).")
    ctx.state["counts"] = counts
    return out
