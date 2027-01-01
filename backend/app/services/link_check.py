"""Every link in a post is opened just before it's published: a dead link (page not found, gone, or a site that
doesn't exist) holds the post for review instead of going out. Sites that refuse robots (403, 429) or are briefly
down (5xx, timeouts) don't count as dead: only a clear "not here" does. Results are remembered for an hour."""

from __future__ import annotations

import asyncio
import re
import time

import httpx

URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.I)
DEAD = {404, 410}
TTL_S = 3600
_seen: dict[str, tuple[float, str | None]] = {}
UA = {"User-Agent": "Mozilla/5.0 (compatible; HRP-Studio-LinkCheck/1.0)"}


def links_in(*texts: str | None) -> list[str]:
    out: list[str] = []
    for t in texts:
        for u in URL_RE.findall(t or ""):
            u = u.rstrip(".,;:!?…")
            if u not in out:
                out.append(u)
    return out


async def _why_dead(http: httpx.AsyncClient, url: str) -> str | None:
    try:
        r = await http.head(url)
        if r.status_code in (405, 403, 400, 501) or r.status_code >= 500:  # some sites don't answer HEAD properly
            r = await http.get(url)
    except (httpx.ConnectError, httpx.UnsupportedProtocol) as e:
        text = str(e).lower()
        if "name or service not known" in text or "getaddrinfo" in text or "nodename" in text or "no address" in text:
            return "the site doesn't exist"
        return None  # refused / reset: maybe briefly down
    except httpx.HTTPError:
        return None  # timeouts and the like: not proof it's dead
    if r.status_code in DEAD:
        return f"the page isn't there ({r.status_code})"
    return None


async def dead_links(*texts: str | None) -> list[str]:
    """Sentences for each dead link found in the texts (empty: all fine)."""
    from app.core.config import get_settings

    urls = links_in(*texts)
    if not urls or not get_settings().link_check:
        return []
    now = time.time()
    todo = [u for u in urls if u not in _seen or now - _seen[u][0] > TTL_S]
    if todo:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=8), follow_redirects=True, headers=UA) as http:
            results = await asyncio.gather(*[_why_dead(http, u) for u in todo])
        for u, why in zip(todo, results):
            _seen[u] = (now, why)
    return [f"the link {u} is broken: {_seen[u][1]}" for u in urls if _seen[u][1]]
