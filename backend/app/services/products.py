"""My Products: the studio learns each of your products from its demo, then markets it.

You add a product with its demo sign-in page, a DEMO account's username and password and, when the sign-in page asks
for one, the organisation / workspace code. The password and the code are kept encrypted (with the product, in Brand
settings, the same list as Brand → Visuals → Product demos) and never sent back to the browser.

"Analyse" (a background job):
  1. opens the studio's own browser, signs in with the demo account and walks the app's menu and the pages linked from
     them (up to MAX_PAGES). It only opens links: it never clicks buttons or changes anything (except "sign in"), and
     skips sign-out, delete, billing, password, export and download links;
  2. reads each screen: title, headings, buttons and tabs, table columns, form fields and the visible text;
  3. asks the AI (task "extract", free providers first like everything else) to write a product profile: what it is,
     who it's for, the problems it solves, each module and its features, what sets it apart, and post ideas;
  4. saves the profile as company knowledge (posts and blogs are grounded in it), as a product in the company's
     products (Intelligence), and the post ideas as planner topics that carry the profile as their brief;
  5. captures fresh screenshots and screen recordings for posts about the product (Product demos).

The daily run then plans, writes and publishes posts about your products at your one daily time: about `share` per
cent of planned posts take a product idea (rotating between products) and posts about a product show its real screens.
When a product's ideas run low, new ones are written from the saved profile (no new sign-in needed).

Raw screen text is never used in posts (it is sample data): only the profile the AI writes from it.
"""

from __future__ import annotations

import logging
import random
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BrandProfile, CompanyEntity, KnowledgeDocument, KnowledgeSource, Opportunity
from app.services import demos, media_policy
from app.services.llm import router as llm_router

log = logging.getLogger("products")

MAX_PAGES = 24
READ_BUDGET = timedelta(minutes=6)  # reading stops after this long with the screens read so far
SCREENS_FRESH = timedelta(hours=24)  # a retry (e.g. after the AI was busy) reuses screens read this recently
PAGE_TEXT = 3000  # characters kept per screen
PROMPT_CHARS = 14000
DEFAULT_SHARE = 40  # per cent of planned posts about your products
IDEAS = 12
LOW_WATER = 3  # fewer unused ideas than this: write more
TOPUP_EVERY = timedelta(days=2)
SOURCE = "product"  # Opportunity.source and KnowledgeSource.kind


class ProductError(Exception):
    pass


def key(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


# ----------------------------------------------------------------------------- settings
def settings_of(brand: BrandProfile | None) -> dict:
    st = ((brand.settings if brand else None) or {}).get("products") or {}
    try:
        share = max(0, min(100, int(st.get("share", DEFAULT_SHARE))))
    except (TypeError, ValueError):
        share = DEFAULT_SHARE
    return {"share": share, "state": dict(st.get("state") or {})}


async def fresh_brand(session: AsyncSession) -> BrandProfile | None:
    """The brand row as it is in the database now, locked until commit. Background tasks run for minutes: writing
    settings from the copy they loaded at the start would undo whatever changed meanwhile (new offerings, slider
    changes, other products' status), so they re-read it right before each write."""
    return await session.scalar(select(BrandProfile).limit(1).with_for_update()
                                .execution_options(populate_existing=True))


def set_state(brand: BrandProfile, name: str, **kw) -> None:
    st = dict((brand.settings or {}).get("products") or {})
    state = dict(st.get("state") or {})
    state[key(name)] = {**(state.get(key(name)) or {}), **kw}
    st["state"] = state
    brand.settings = {**(brand.settings or {}), "products": st}


# ----------------------------------------------------------------------------- reading the product
READ_JS = """() => {
  const vis = (el) => el && el.offsetParent !== null;
  const txt = (el) => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
  const uniq = (xs, n) => [...new Set(xs.filter(x => x && x.length > 1 && x.length < 80))].slice(0, n);
  const main = document.querySelector('main, [role=main]') || document.body;
  const labelOf = (el) => {
    const l = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    return (l && txt(l)) || el.getAttribute('aria-label') || el.placeholder || el.name || '';
  };
  return {
    title: document.title || '',
    headings: uniq([...main.querySelectorAll('h1,h2,h3,h4,[class*=title i]')].filter(vis).map(txt), 30),
    actions: uniq([...document.querySelectorAll('button,[role=button],[role=tab],a[class*=btn i]')].filter(vis).map(txt), 40),
    columns: uniq([...main.querySelectorAll('th,[role=columnheader]')].filter(vis).map(txt), 40),
    fields: uniq([...main.querySelectorAll('input,select,textarea')].filter(el => vis(el) && el.type !== 'hidden' && el.type !== 'password').map(labelOf), 40),
    menu: uniq([...document.querySelectorAll('nav a, aside a, [role=navigation] a, [class*=sidebar i] a, [class*=menu i] a')].filter(vis).map(txt), 80),
    text: txt(main).slice(0, %d),
  };
}""" % PAGE_TEXT


async def read_product(demo: media_policy.Demo, progress=None) -> list[dict]:
    """Sign in (when the product has a demo account) and read its screens: [{url, title, headings, actions, columns,
    fields, menu, text}]. Opens links only."""
    from app.services import media_render as render

    if not demo.urls and not demo.has_login:
        raise ProductError(f"Add the demo's sign-in page (or a web address) for {demo.product} first.")
    for url in [*demo.urls, *([demo.login_url] if demo.login_url else [])]:
        if not url.startswith(("https://", "http://")):
            raise ProductError(f"{url}: use a full address starting with https://")
    browser = await render.get_browser()
    ctx = await browser.new_context(viewport={"width": 1440, "height": 900})
    pages: list[dict] = []
    try:
        page = await ctx.new_page()
        queue: list[str] = []
        if demo.has_login:
            try:
                landing = await demos._sign_in(page, demo)
            except demos.DemoError as e:
                raise ProductError(str(e)) from None
            queue.append(landing)
        queue += [u for u in demo.urls if u not in queue]
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(queue[0]))
        seen: set[str] = set()
        started = datetime.now(UTC)
        while queue and len(pages) < MAX_PAGES and datetime.now(UTC) - started < READ_BUDGET:
            url = queue.pop(0)
            k = url if "#/" in url else url.split("#")[0]
            if k in seen:
                continue
            seen.add(k)
            try:
                if page.url != url:
                    await demos.goto(page, url)
                await page.wait_for_timeout(800)
                data = await page.evaluate(READ_JS)
            except Exception as e:  # noqa: BLE001 - one screen failing doesn't stop the reading
                log.info("product page %s: %s", url, e)
                continue
            if demo.has_login and await page.locator(demos.PASSWORD_FIELD).count():
                break  # signed out (session ended): stop here
            pages.append({"url": page.url, **data})
            if progress:
                await progress(f"Read {len(pages)} screens of {demo.product}…")
            try:
                links = await _links(page, origin)
            except Exception:  # noqa: BLE001
                links = []
            for link in links:
                lk = link if "#/" in link else link.split("#")[0]
                if lk not in seen and link not in queue:
                    queue.append(link)
    finally:
        await ctx.close()
    if not pages:
        raise ProductError(f"Couldn't open any screen of {demo.product}.")
    return pages


async def _links(page, origin: str) -> list[str]:
    """Same-site links on the screen, menu links first; nothing risky (see demos.SKIP_LINK)."""
    hrefs: list[str] = await page.evaluate("""() => {
      const vis = (a) => a.offsetParent !== null;
      const nav = [...document.querySelectorAll('nav a[href], aside a[href], [role=navigation] a[href], [class*=sidebar i] a[href], [class*=menu i] a[href]')].filter(vis).map(a => a.href);
      const rest = [...document.querySelectorAll('a[href]')].filter(vis).map(a => a.href);
      return [...nav, ...rest];
    }""")
    out: list[str] = []
    for h in hrefs:
        if h.startswith(origin) and not demos.SKIP_LINK.search(h) and h not in out:
            out.append(h)
    return out[:60]


# ----------------------------------------------------------------------------- the profile
def _screens_for_prompt(pages: list[dict]) -> str:
    menu: list[str] = []
    for p in pages:
        for m in p.get("menu") or []:
            if m not in menu:
                menu.append(m)
    parts = [f"App menu: {', '.join(menu[:80])}" if menu else ""]
    budget = PROMPT_CHARS - len(parts[0])
    per = max(500, budget // max(1, len(pages)))
    for i, p in enumerate(pages, 1):
        path = urlsplit(p.get("url") or "")
        bits = [f"## Screen {i}: {p.get('title') or ''} ({path.path}{('#' + path.fragment) if path.fragment else ''})"]
        for label, k in (("Headings", "headings"), ("Buttons and tabs", "actions"), ("Table columns", "columns"),
                         ("Form fields", "fields")):
            if p.get(k):
                bits.append(f"{label}: {', '.join(p[k])}")
        if p.get("text"):
            bits.append(f"Text: {p['text']}")
        parts.append("\n".join(bits)[:per])
    return "\n\n".join(x for x in parts if x)[:PROMPT_CHARS]


def _strs(v, n: int, size: int = 200) -> list[str]:
    return [str(x).strip()[:size] for x in (v or []) if isinstance(x, (str, int, float)) and str(x).strip()][:n]


def _ideas(v, product: str) -> list[dict]:
    out = []
    for i in v or []:
        if not isinstance(i, dict) or not str(i.get("title") or "").strip():
            continue
        title = str(i["title"]).strip()[:200]
        if product.lower() not in title.lower():
            title = f"{product}: {title}"[:220]
        out.append({"title": title, "angle": str(i.get("angle") or "").strip()[:400] or None,
                    "module": str(i.get("module") or "").strip()[:80] or None,
                    "format": str(i.get("format") or "").strip()[:40] or None})
    return out


def normalize(data, product: str) -> dict:
    d = data if isinstance(data, dict) else {}
    modules = []
    for m in d.get("modules") or []:
        if isinstance(m, dict) and str(m.get("name") or "").strip():
            modules.append({"name": str(m["name"]).strip()[:80], "what_it_does": str(m.get("what_it_does") or "").strip()[:500],
                            "features": _strs(m.get("features"), 10, 160)})
    return {
        "tagline": str(d.get("tagline") or "").strip()[:200],
        "summary": str(d.get("summary") or "").strip()[:1500],
        "audience": _strs(d.get("audience"), 10),
        "problems": _strs(d.get("problems"), 10, 300),
        "modules": modules[:30],
        "differentiators": _strs(d.get("differentiators"), 10, 300),
        "integrations": _strs(d.get("integrations"), 15, 100),
        "ideas": _ideas(d.get("post_ideas"), product),
    }


PROFILE_SYSTEM = ("You are a B2B product marketer. You study a software product from what its screens show and "
                  "describe it accurately for marketing. Reply with JSON only.")


async def write_profile(session: AsyncSession, demo: media_policy.Demo, pages: list[dict]) -> dict:
    prompt = "\n\n".join(x for x in (
        f"Product: {demo.product}",
        f"What the owner says about it: {demo.notes}" if demo.notes else "",
        f"Words that identify it: {', '.join(demo.keywords)}" if demo.keywords else "",
        "Below is what each screen of its demo shows (read by signing in with a demo account). The names and numbers "
        "on the screens are sample data: never use them as facts, customers or results.",
        _screens_for_prompt(pages),
        "Write the product profile. Describe only capabilities the screens show (or the owner states); don't invent "
        "features, prices, certifications or customers. Name modules as the app names them.",
        f'Return JSON: {{"tagline": "one line", "summary": "3-5 sentences: what it is, who it is for, the outcome", '
        '"audience": ["roles and industries it serves"], "problems": ["problems it solves, in the buyer\'s words"], '
        '"modules": [{"name": "module as named in the app", "what_it_does": "1-2 sentences", "features": ["feature"]}], '
        '"differentiators": ["what stands out"], "integrations": ["other systems it connects to, if shown"], '
        f'"post_ideas": [{{"title": "post topic that names {demo.product}", "angle": "the hook: a problem, a how-to, a '
        f'before/after, a feature spotlight, a myth, a checklist", "module": "module it shows", "format": "post | '
        f'carousel | short video | blog"}}] }} with exactly {IDEAS} varied post ideas that would make a buyer want a demo.',
    ) if x)
    data = await llm_router.complete_json(session, "extract", prompt, system=PROFILE_SYSTEM, temperature=0.4,
                                          max_tokens=4000)
    prof = normalize(data, demo.product)
    if not prof["summary"] and not prof["modules"]:
        raise ProductError("The AI couldn't make sense of the screens. Try again, or add a few words about the product.")
    return prof


def brief_text(name: str, prof: dict, max_chars: int = 3000) -> str:
    """The profile as text: the brief of post ideas and the company-knowledge document."""
    lines = [f"Product: {name}" + (f" — {prof['tagline']}" if prof.get("tagline") else "")]
    if prof.get("summary"):
        lines.append(prof["summary"])
    if prof.get("audience"):
        lines.append("For: " + "; ".join(prof["audience"]))
    if prof.get("problems"):
        lines.append("Problems it solves: " + "; ".join(prof["problems"]))
    for m in prof.get("modules") or []:
        lines.append(f"- {m['name']}: {m.get('what_it_does') or ''}"
                     + (f" Features: {', '.join(m['features'])}." if m.get("features") else ""))
    if prof.get("differentiators"):
        lines.append("What sets it apart: " + "; ".join(prof["differentiators"]))
    if prof.get("integrations"):
        lines.append("Works with: " + ", ".join(prof["integrations"]))
    return "\n".join(lines)[:max_chars]


# ----------------------------------------------------------------------------- saving
def public_url(demo: media_policy.Demo) -> str | None:
    """A public page of the product (never a page inside the app or the sign-in page)."""
    return demo.urls[0] if demo.urls else None


async def save_profile(session: AsyncSession, org_id, demo: media_policy.Demo, prof: dict, pages: list[dict]) -> dict:
    from app.services import knowledge

    name = demo.product
    text = brief_text(name, prof, max_chars=8000)
    # company knowledge: one document per product (replaced on each analysis)
    src = await _source(session, name)
    if src is None:
        src = KnowledgeSource(organization_id=org_id, kind=SOURCE, title=name[:300], meta={"product": name})
        session.add(src)
        await session.flush()
    await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.source_id == src.id))
    await knowledge.add_document(session, src, url=public_url(demo), title=f"{name}: product profile", text=text,
                                 meta={"product": name})
    src.status, src.status_message, src.page_count = "ready", None, len(pages)
    src.last_crawled_at = datetime.now(UTC)
    src.url = public_url(demo)
    try:
        await knowledge.embed_pending(session, limit=50)
    except Exception:  # noqa: BLE001 - search falls back to full-text
        log.info("product profile embedding skipped", exc_info=True)

    # the company's products (Intelligence)
    ent = None
    for e in (await session.scalars(select(CompanyEntity).where(CompanyEntity.type == "product"))).all():
        if knowledge.normalize_name(e.name) == knowledge.normalize_name(name):
            ent = e
            break
    any_confirmed = bool(await session.scalar(select(func.count()).select_from(CompanyEntity)
                                               .where(CompanyEntity.confirmed.is_(True))))
    if ent is None:
        ent = CompanyEntity(organization_id=org_id, type="product", name=name[:300], source="demo", data={})
        session.add(ent)
    ent.description = (prof.get("tagline") + ". " if prof.get("tagline") else "") + prof.get("summary", "")
    ent.url = ent.url or public_url(demo)
    ent.confirmed = ent.confirmed or any_confirmed  # (when nothing is confirmed yet, every entity is used anyway)
    ent.public_mention_ok = True
    ent.data = {**(ent.data or {}), "demo_profile": {k: v for k, v in prof.items() if k != "ideas"},
                "analysed_at": datetime.now(UTC).isoformat()}

    added = await replace_ideas(session, org_id, name, prof, prof.get("ideas") or [])
    return {"ideas": added, "modules": len(prof.get("modules") or [])}


async def replace_ideas(session: AsyncSession, org_id, name: str, prof: dict, ideas: list[dict], *,
                        keep_unused: bool = False) -> int:
    """Planner topics for the product: unused ones are replaced (keep_unused adds to them)."""
    rows = await product_ideas(session, name)
    if not keep_unused:
        for o in rows:
            if o.status == "new":
                await session.delete(o)
    # never the same idea twice: used ones always, and (when adding to them) the ones still planned
    used = {key(o.title) for o in rows if o.status != "new" or keep_unused}
    start = 0 if not keep_unused else 1 + max((int((o.data or {}).get("idx") or 0) for o in rows if o.status == "new"), default=-1)
    brief = brief_text(name, prof)
    n = 0
    for i in ideas:
        if key(i["title"]) in used:
            continue
        session.add(Opportunity(
            organization_id=org_id, title=i["title"][:300], angle=i.get("angle"), source=SOURCE, score=0.7, status="new",
            data={"product": name, "brief": brief, "idx": start + n, "module": i.get("module"), "format": i.get("format"),
                  "keywords": [name] + ([i["module"]] if i.get("module") else []),
                  "generated_at": datetime.now(UTC).isoformat()}))
        n += 1
    await session.flush()
    return n


async def product_ideas(session: AsyncSession, name: str) -> list[Opportunity]:
    rows = (await session.scalars(select(Opportunity).where(Opportunity.source == SOURCE)
                                  .order_by(Opportunity.created_at))).all()
    return [o for o in rows if key((o.data or {}).get("product") or "") == key(name)]


def _signature(demo: media_policy.Demo) -> str:
    import hashlib

    return hashlib.sha256("|".join([demo.login_url, demo.username, demo.secret, *demo.urls]).encode()).hexdigest()[:16]


async def _source(session: AsyncSession, name: str) -> KnowledgeSource | None:
    for s in (await session.scalars(select(KnowledgeSource).where(KnowledgeSource.kind == SOURCE))).all():
        if key((s.meta or {}).get("product") or s.title) == key(name):
            return s
    return None


async def _cached_screens(session: AsyncSession, demo: media_policy.Demo) -> list[dict] | None:
    src = await _source(session, demo.product)
    c = ((src.meta or {}).get("screens_cache") if src else None) or {}
    try:
        fresh = datetime.now(UTC) - datetime.fromisoformat(c.get("read_at")) < SCREENS_FRESH
    except (TypeError, ValueError):
        return None
    return c.get("pages") if fresh and c.get("sig") == _signature(demo) and c.get("pages") else None


async def _cache_screens(session: AsyncSession, org_id, demo: media_policy.Demo, pages: list[dict]) -> None:
    """Keep what was read, so a retry after the AI was busy doesn't sign in and read every screen again."""
    src = await _source(session, demo.product)
    if src is None:
        src = KnowledgeSource(organization_id=org_id, kind=SOURCE, title=demo.product[:300], meta={"product": demo.product},
                              status="pending")
        session.add(src)
    slim = [{k: (v[:1500] if k == "text" and isinstance(v, str) else v) for k, v in p.items()} for p in pages]
    src.meta = {**(src.meta or {}), "screens_cache": {"sig": _signature(demo), "read_at": datetime.now(UTC).isoformat(),
                                                       "pages": slim}}
    await session.flush()


async def analyse(session: AsyncSession, org_id, demo: media_policy.Demo, progress=None) -> dict:
    pages = await _cached_screens(session, demo)
    if pages and progress:
        await progress(f"Using the {len(pages)} screens read earlier…")
    if not pages:
        pages = await read_product(demo, progress)
        await _cache_screens(session, org_id, demo, pages)
        await session.commit()  # kept even if writing the profile has to wait for the AI
    if progress:
        await progress(f"Writing the {demo.product} profile from {len(pages)} screens…")
    prof = await write_profile(session, demo, pages)
    out = await save_profile(session, org_id, demo, prof, pages)
    return {"screens": len(pages), **out,
            "pages": [{"url": p["url"], "title": (p.get("title") or "")[:120]} for p in pages]}


# ----------------------------------------------------------------------------- more ideas
async def more_ideas(session: AsyncSession, org_id, name: str, n: int = 8) -> int:
    """New post ideas from the saved profile (no sign-in), avoiding every idea already used or planned."""
    ent = None
    for e in (await session.scalars(select(CompanyEntity).where(CompanyEntity.type == "product"))).all():
        if key(e.name) == key(name) and (e.data or {}).get("demo_profile"):
            ent = e
            break
    if ent is None:
        raise ProductError(f"Analyse {name} first.")
    prof = ent.data["demo_profile"]
    done = [o.title for o in await product_ideas(session, name)]
    prompt = "\n\n".join(x for x in (
        brief_text(name, prof),
        "Already used or planned (don't repeat or paraphrase):\n- " + "\n- ".join(done[-60:]) if done else "",
        f'Suggest {n} new, varied social post ideas that would make a buyer want a demo of {name}. Return JSON: '
        f'{{"post_ideas": [{{"title": "names {name}", "angle": "the hook", "module": "module it shows", '
        '"format": "post | carousel | short video | blog"}]}',
    ) if x)
    data = await llm_router.complete_json(session, "plan", prompt, system=PROFILE_SYSTEM, temperature=0.9, max_tokens=1800)
    ideas = _ideas((data or {}).get("post_ideas") if isinstance(data, dict) else data, name)
    return await replace_ideas(session, org_id, name, prof, ideas, keep_unused=True)


async def top_up(session: AsyncSession, org_id) -> int:
    """Daily run: products whose ideas run low get new ones (at most every TOPUP_EVERY)."""
    brand = await session.scalar(select(BrandProfile).limit(1))
    if brand is None:
        return 0
    pol = media_policy.from_settings(brand.settings)
    st = settings_of(brand)
    if not st["share"]:
        return 0
    added = 0
    now = datetime.now(UTC)
    for d in pol.demos:
        s = st["state"].get(key(d.product)) or {}
        if not s.get("analysed_at"):
            continue
        try:
            last = datetime.fromisoformat(s.get("topped_up_at") or "2000-01-01T00:00:00+00:00")
        except ValueError:
            last = now - TOPUP_EVERY
        if now - last < TOPUP_EVERY:
            continue
        left = sum(1 for o in await product_ideas(session, d.product) if o.status == "new")
        if left >= LOW_WATER:
            continue
        set_state(await fresh_brand(session), d.product, topped_up_at=now.isoformat())
        await session.commit()  # before the (slow) AI call, so nothing written meanwhile is overwritten
        try:
            added += await more_ideas(session, org_id, d.product)
        except (ProductError, llm_router.NoProviderError, llm_router.AllProvidersFailed) as e:
            log.info("product ideas top-up for %s skipped: %s", d.product, e)
    return added


# ----------------------------------------------------------------------------- the planner's turn
async def next_idea(session: AsyncSession, rnd: random.Random | None = None) -> Opportunity | None:
    """About `share` per cent of planned posts: the next product idea, products taking turns. Marks it used."""
    brand = await session.scalar(select(BrandProfile).limit(1))
    share = settings_of(brand)["share"]
    if share <= 0 or (rnd or random).random() * 100 >= share:
        return None
    current = {key(d.product) for d in media_policy.from_settings(brand.settings if brand else None).demos}
    rows = (await session.scalars(select(Opportunity).where(Opportunity.source == SOURCE, Opportunity.status == "new")
                                  .order_by(Opportunity.created_at).with_for_update(skip_locked=True))).all()
    rows = [o for o in rows if key((o.data or {}).get("product") or "") in current]
    if not rows:
        return None
    # products take turns: the lowest position in each product's list first, then the product used longest ago
    used = (await session.execute(select(Opportunity.data, Opportunity.updated_at).where(
        Opportunity.source == SOURCE, Opportunity.status == "used"))).all()
    last_used: dict[str, datetime] = {}
    for data, at in used:
        k = key((data or {}).get("product") or "")
        if at and (k not in last_used or at > last_used[k]):
            last_used[k] = at
    old = datetime(2000, 1, 1, tzinfo=UTC)
    opp = min(rows, key=lambda o: (last_used.get(key(o.data.get("product") or ""), old),
                                   int((o.data or {}).get("idx") or 0)))
    opp.status = "used"
    opp.used_count = (opp.used_count or 0) + 1
    await session.flush()
    return opp


# ----------------------------------------------------------------------------- which product is this about?
FACTS_CHARS = 5000


async def _profiles(session: AsyncSession) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for e in (await session.scalars(select(CompanyEntity).where(CompanyEntity.type == "product"))).all():
        prof = (e.data or {}).get("demo_profile")
        if prof:
            out[key(e.name)] = prof
    return out


def facts_text(demo: media_policy.Demo, prof: dict | None) -> str:
    """Everything the studio knows about a product, for writing about it (replies, posts)."""
    parts = [brief_text(demo.product, prof, max_chars=FACTS_CHARS) if prof else f"Product: {demo.product}"]
    if demo.notes:
        parts.append(f"In the owner's words: {demo.notes}")
    if demo.urls:
        parts.append(f"Product page: {demo.urls[0]}")
    if not prof:
        parts.append("(Not analysed yet: only the facts above are known.)")
    return "\n".join(parts)[:FACTS_CHARS + 600]


async def identify(session: AsyncSession, *, comment: str | None = None, post_text: str | None = None,
                   post_id=None, thread: list[str] | None = None, limit: int = 2) -> list[dict]:
    """The My Products the conversation is about, most likely first: [{"product", "facts", "why"}].
    1. the post was planned from a product idea (post.meta.product); 2. the product's name or keywords appear in the
    post, the comment or the thread (the post counts most); 3. otherwise the product profile that company-knowledge
    search ranks first for the comment and the post."""
    brand = await session.scalar(select(BrandProfile).limit(1))
    demos_ = media_policy.from_settings(brand.settings if brand else None).demos
    if not demos_:
        return []
    by_key = {key(d.product): d for d in demos_}
    score: dict[str, float] = {}
    why: dict[str, str] = {}
    post = None
    if post_id:
        from app.models import Post

        post = await session.get(Post, post_id)
    if post is not None:
        named = key(str((post.meta or {}).get("product") or ""))
        if named in by_key:
            score[named] = score.get(named, 0) + 10
            why[named] = "the post was written about it"
        post_text = post_text or post.text
        extra = " ".join(str(x) for x in (post.topic, getattr(post, "title", None)) if x)
        post_text = f"{extra} {post_text or ''}".strip()
    for weight, label, text in ((3, "named in the post", post_text), (2, "named in the comment", comment),
                                (1, "named in the conversation", " ".join(thread or []))):
        if not text:
            continue
        for k, d in by_key.items():
            if d.matches(text):
                score[k] = score.get(k, 0) + weight
                why.setdefault(k, label)
    if not score:
        from app.services import knowledge

        query = " ".join(x for x in (comment, (post_text or "")[:600]) if x).strip()
        try:
            hits = await knowledge.retrieve(session, query, k=4) if query else []
        except Exception:  # noqa: BLE001
            hits = []
        for h in hits[:2]:
            title = str(h.get("title") or "")
            if title.endswith(": product profile"):
                k = key(title.removesuffix(": product profile"))
                if k in by_key:
                    score[k] = 0.5
                    why[k] = "closest match in company knowledge"
                    break
    profiles = await _profiles(session)
    ranked = sorted(score, key=lambda k: -score[k])[:limit]
    return [{"product": by_key[k].product, "facts": facts_text(by_key[k], profiles.get(k)), "why": why.get(k, "")}
            for k in ranked]
