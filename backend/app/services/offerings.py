"""My Offerings: the consultancy, services, custom solutions and AI solutions the company provides, read from its
own website and marketed by the daily run (like My Products, without a demo sign-in).

Find on my website (job "offerings.discover"):
  1. takes the website pages already in company knowledge (the Intelligence crawl), or reads the website now when
     there are none (up to DISCOVER_PAGES pages, plain HTTP, no sign-in);
  2. asks the AI (task "extract", free providers first) which offerings the pages describe: name, kind
     (consultancy / service / custom solution / AI solution / training / other), a one-line summary, the pages about
     each and words that identify it. Products already in My Products are left out;
  3. adds the new ones (offerings you added or edited yourself are never overwritten) and analyses each.

Analyse (job "offerings.analyse"): reads the offering's own pages plus the closest passages in company knowledge and
your notes, then writes a profile (who it's for, problems, what's included, how it works, outcomes, industries, what
sets it apart, engagement) and 12 post ideas. The profile becomes company knowledge (posts and replies are grounded
in it), a "service" in the company's offerings (Intelligence), and the ideas planner topics with the profile as
their brief.

The daily run gives about `share` per cent of planned posts to offering ideas (offerings take turns), next to the
My Products share; ideas are topped up from the saved profile when they run low. Inbox replies about an offering are
written with everything known about it (see identify()).
"""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BrandProfile, CompanyEntity, KnowledgeDocument, KnowledgeSource, Opportunity, Organization
from app.services.llm import router as llm_router
from app.services.products import _strs, key

log = logging.getLogger("offerings")

SOURCE = "offering"  # Opportunity.source and KnowledgeSource.kind
ENTITY_TYPE = "service"
MAX_OFFERINGS = 30
DEFAULT_SHARE = 30
IDEAS = 12
LOW_WATER = 3
TOPUP_EVERY = timedelta(days=2)
DISCOVER_PAGES = 40
PAGE_CHARS = 2500
PROMPT_CHARS = 12000  # fits the free providers' per-minute token limits with the answer
FACTS_CHARS = 5000
CATEGORIES = {
    "consultancy": "Consultancy", "service": "Service", "custom_solution": "Custom solution",
    "ai_solution": "AI solution", "training": "Training", "other": "Other",
}
OFFER_WORDS = re.compile(r"servic|solution|consult|offer|what-we-do|capabilit|expertise|industr|ai-|/ai\b|automation|"
                         r"custom|develop|implement|integrat|training|support|managed|advisory|transform", re.I)


class OfferingError(Exception):
    pass


@dataclass
class Offering:
    name: str
    category: str = "service"
    summary: str = ""  # one line
    notes: str = ""  # your own words: what it is, for whom (guides the analysis)
    keywords: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)  # its pages on your website
    origin: str = "manual"  # manual | website
    enabled: bool = True  # off: kept, but no posts about it

    def matches(self, text: str) -> bool:
        words = [self.name, *self.keywords]
        return any(w and re.search(rf"\b{re.escape(w.strip())}\b", text, re.I) for w in words)

    def to_dict(self) -> dict:
        return {"name": self.name, "category": self.category, "summary": self.summary, "notes": self.notes,
                "keywords": self.keywords, "urls": self.urls, "origin": self.origin, "enabled": self.enabled}

    @classmethod
    def from_dict(cls, d: dict) -> Offering | None:
        name = str(d.get("name") or "").strip()[:100]
        if not name:
            return None
        cat = d.get("category") if d.get("category") in CATEGORIES else "service"
        return cls(name=name, category=cat, summary=str(d.get("summary") or "")[:300],
                   notes=str(d.get("notes") or "")[:2000],
                   keywords=[str(k).strip()[:60] for k in d.get("keywords") or [] if str(k).strip()][:12],
                   urls=[str(u).strip()[:500] for u in d.get("urls") or [] if str(u).strip().startswith(("http://", "https://"))][:8],
                   origin="website" if d.get("origin") == "website" else "manual", enabled=bool(d.get("enabled", True)))


# ----------------------------------------------------------------------------- settings
def _raw(brand: BrandProfile | None) -> dict:
    return dict(((brand.settings if brand else None) or {}).get("offerings") or {})


def settings_of(brand: BrandProfile | None) -> dict:
    st = _raw(brand)
    try:
        share = max(0, min(100, int(st.get("share", DEFAULT_SHARE))))
    except (TypeError, ValueError):
        share = DEFAULT_SHARE
    items = [o for o in (Offering.from_dict(d) for d in st.get("items") or [] if isinstance(d, dict)) if o]
    return {"share": share, "items": items, "state": dict(st.get("state") or {}), "discovery": dict(st.get("discovery") or {})}


def save(brand: BrandProfile, **kw) -> None:
    st = _raw(brand)
    if "items" in kw:
        kw["items"] = [o.to_dict() for o in kw["items"]]
    brand.settings = {**(brand.settings or {}), "offerings": {**st, **kw}}


def set_state(brand: BrandProfile, name: str, **kw) -> None:
    st = _raw(brand)
    state = dict(st.get("state") or {})
    state[key(name)] = {**(state.get(key(name)) or {}), **kw}
    brand.settings = {**(brand.settings or {}), "offerings": {**st, "state": state}}


def find(items: list[Offering], name: str) -> Offering | None:
    return next((o for o in items if key(o.name) == key(name)), None)


async def brand_of(session: AsyncSession, *, fresh: bool = False) -> BrandProfile | None:
    """fresh: re-read and lock the row before writing to it (see products.fresh_brand)."""
    if fresh:
        from app.services.products import fresh_brand

        return await fresh_brand(session)
    return await session.scalar(select(BrandProfile).limit(1))


# ----------------------------------------------------------------------------- reading the website
async def website_pages(session: AsyncSession, org_id, progress=None) -> list[dict]:
    """The company website's pages: from company knowledge when crawled, else read now. [{url, title, text}]"""
    rows = (await session.execute(
        select(KnowledgeDocument.url, KnowledgeDocument.title, KnowledgeDocument.text)
        .join(KnowledgeSource, KnowledgeSource.id == KnowledgeDocument.source_id)
        .where(KnowledgeSource.kind == "website").limit(400))).all()
    pages = [{"url": u, "title": t or "", "text": x or ""} for u, t, x in rows if u]
    if pages:
        return pages
    org = await session.get(Organization, org_id)
    if not org or not org.website:
        raise OfferingError("Add your company website in Settings → Organization first (or add offerings by hand).")
    from app.services import crawler

    if progress:
        await progress(f"Reading {org.website}…")
    try:
        result = await crawler.crawl(org.website, max_pages=DISCOVER_PAGES, render_js=False)
    except Exception as e:  # noqa: BLE001
        raise OfferingError(f"Couldn't read {org.website}: {e}") from None
    pages = [{"url": p.url, "title": p.title or "", "text": " ".join([*(p.h1 or []), *(p.h2 or []), p.text or ""])}
             for p in result.pages if p.text]
    if not pages:
        raise OfferingError(f"Couldn't read any page of {org.website}.")
    return pages


def _rank(pages: list[dict]) -> list[dict]:
    """Pages that look like offerings first (services, solutions, consulting …), then the rest; home page first."""
    def score(p):
        path = urlsplit(p["url"]).path
        return (0 if path in ("", "/") else 1 if OFFER_WORDS.search(p["url"] + " " + p["title"]) else 2, len(path))
    return sorted(pages, key=score)


DISCOVER_SYSTEM = ("You are a B2B marketing analyst. You read a company's website and list exactly what it sells. "
                   "Reply with JSON only.")


async def discover(session: AsyncSession, org_id, progress=None) -> dict:
    """Find the offerings on the website and add the new ones. Returns {"found", "added", "names"}."""
    from app.services import media_policy

    pages = _rank(await website_pages(session, org_id, progress))
    brand = await brand_of(session)
    if brand is None:
        raise OfferingError("Set up the brand first.")
    st = settings_of(brand)
    products = [d.product for d in media_policy.from_settings(brand.settings).demos]
    parts, used = [], 0
    for p in pages:
        block = f"## {p['title']} ({p['url']})\n{(p['text'] or '')[:PAGE_CHARS]}"
        if used + len(block) > PROMPT_CHARS:
            block = block[: max(0, PROMPT_CHARS - used)]
        if len(block) < 200:
            break
        parts.append(block)
        used += len(block)
    if progress:
        await progress(f"Finding offerings in {len(parts)} pages…")
    prompt = "\n\n".join(x for x in (
        "Below are pages from our company website.",
        "\n\n".join(parts),
        f"Our software products are listed separately; leave them out: {', '.join(products)}." if products else "",
        "List every offering the pages describe that a client can buy or engage us for: consultancy, services, custom "
        "solutions, AI solutions, training and similar. One entry per distinct offering (don't split one offering into "
        "its features, don't list generic claims). Use only what the pages say.",
        'Return JSON: {"offerings": [{"name": "as the website names it", "category": "consultancy | service | '
        'custom_solution | ai_solution | training | other", "summary": "one sentence: what the client gets", '
        '"urls": ["the page(s) about it, copied from the list above"], "keywords": ["2-5 words that identify it"]}]}',
    ) if x)
    data = await llm_router.complete_json(session, "extract", prompt, system=DISCOVER_SYSTEM, temperature=0.2,
                                          max_tokens=2500)
    found = data.get("offerings") if isinstance(data, dict) else data
    known_urls = {p["url"] for p in pages}
    brand = await brand_of(session, fresh=True)  # after the slow part: add to the list as it is now
    st = settings_of(brand)
    skip = {key(p) for p in products} | set(_raw(brand).get("ignored") or [])  # products, and offerings you removed
    items = list(st["items"])
    added: list[str] = []
    for d in found or []:
        if not isinstance(d, dict):
            continue
        o = Offering.from_dict({**d, "origin": "website",
                                "urls": [u for u in d.get("urls") or [] if u in known_urls][:8]})
        if o is None or key(o.name) in skip:
            continue
        if find(items, o.name) is not None:
            continue  # yours (or found before): never overwritten
        if len(items) >= MAX_OFFERINGS:
            break
        items.append(o)
        added.append(o.name)
    save(brand, items=items, discovery={"at": datetime.now(UTC).isoformat(), "found": len(found or []),
                                         "added": len(added), "pages": len(parts)})
    await session.flush()
    return {"found": len(found or []), "added": len(added), "names": added}


# ----------------------------------------------------------------------------- the profile
PROFILE_SYSTEM = ("You are a B2B marketer for a consultancy and technology company. You describe one of its offerings "
                  "accurately from its own pages, for marketing. Reply with JSON only.")


async def _material(session: AsyncSession, o: Offering) -> list[dict]:
    """Its own pages (from company knowledge, else fetched) and the closest passages in company knowledge."""
    from app.services import crawler, knowledge

    out: list[dict] = []
    for url in o.urls[:6]:
        doc = await session.scalar(select(KnowledgeDocument).join(KnowledgeSource, KnowledgeSource.id == KnowledgeDocument.source_id)
                                   .where(KnowledgeSource.kind == "website", KnowledgeDocument.url == url).limit(1))
        if doc is not None:
            out.append({"url": url, "title": doc.title or "", "text": doc.text or ""})
            continue
        page = await crawler.fetch_page(url)
        if page is not None:
            out.append({"url": url, "title": page.title or "", "text": " ".join([*(page.h1 or []), *(page.h2 or []), page.text or ""])})
    try:
        hits = await knowledge.retrieve(session, f"{o.name}. {o.summary} {' '.join(o.keywords)}", k=8)
    except Exception:  # noqa: BLE001
        hits = []
    seen = {m["url"] for m in out}
    for h in hits:
        if (h.get("title") or "").endswith((": product profile", ": offering profile")):
            continue
        if h.get("url") in seen and h.get("url"):
            continue
        out.append({"url": h.get("url") or "", "title": h.get("title") or "", "text": h.get("text") or ""})
    return out


def _ideas(v, name: str) -> list[dict]:
    out = []
    for i in v or []:
        if not isinstance(i, dict) or not str(i.get("title") or "").strip():
            continue
        title = str(i["title"]).strip()[:200]
        if name.lower() not in title.lower():
            title = f"{name}: {title}"[:220]
        out.append({"title": title, "angle": str(i.get("angle") or "").strip()[:400] or None,
                    "format": str(i.get("format") or "").strip()[:40] or None})
    return out


def normalize(data, name: str) -> dict:
    d = data if isinstance(data, dict) else {}
    steps = []
    for s in d.get("approach") or []:
        if isinstance(s, dict) and str(s.get("step") or s.get("name") or "").strip():
            steps.append({"step": str(s.get("step") or s.get("name")).strip()[:80], "what": str(s.get("what") or "").strip()[:300]})
        elif isinstance(s, str) and s.strip():
            steps.append({"step": s.strip()[:120], "what": ""})
    return {
        "tagline": str(d.get("tagline") or "").strip()[:200],
        "summary": str(d.get("summary") or "").strip()[:1500],
        "audience": _strs(d.get("audience"), 10),
        "problems": _strs(d.get("problems"), 10, 300),
        "deliverables": _strs(d.get("deliverables"), 15, 200),
        "approach": steps[:10],
        "outcomes": _strs(d.get("outcomes"), 10, 300),
        "industries": _strs(d.get("industries"), 12, 80),
        "differentiators": _strs(d.get("differentiators"), 10, 300),
        "engagement": _strs(d.get("engagement"), 6, 200),
        "ideas": _ideas(d.get("post_ideas"), name),
    }


async def write_profile(session: AsyncSession, o: Offering, material: list[dict]) -> dict:
    parts, used = [], 0
    for m in material:
        block = f"## {m['title']} ({m['url']})\n{(m['text'] or '')[:4000]}"
        if used + len(block) > PROMPT_CHARS:
            break
        parts.append(block)
        used += len(block)
    if not parts and not o.notes and not o.summary:
        raise OfferingError(f"Nothing to go on for {o.name}: add the page about it, or a few words about it.")
    prompt = "\n\n".join(x for x in (
        f"Offering: {o.name} ({CATEGORIES.get(o.category, 'Service')})",
        f"In one line: {o.summary}" if o.summary else "",
        f"What the owner says about it: {o.notes}" if o.notes else "",
        "What our website and company knowledge say:\n\n" + "\n\n".join(parts) if parts else "",
        "Write the offering profile. Use only what the material says (or the owner states); don't invent prices, "
        "durations, certifications, clients or results.",
        f'Return JSON: {{"tagline": "one line", "summary": "3-5 sentences: what it is, who it is for, the outcome", '
        '"audience": ["roles and kinds of companies"], "problems": ["problems it solves, in the buyer\'s words"], '
        '"deliverables": ["what the client gets"], "approach": [{"step": "name", "what": "what happens"}], '
        '"outcomes": ["results the client can expect, as stated"], "industries": ["industries served, if stated"], '
        '"differentiators": ["what stands out"], "engagement": ["how clients engage: workshop, project, retainer …, '
        f'only if stated"], "post_ideas": [{{"title": "post topic that names {o.name}", "angle": "the hook: a problem, '
        'a how-to, a myth, a checklist, a before/after, a client question", "format": "post | carousel | short video | '
        f'blog"}}]}} with exactly {IDEAS} varied post ideas that would make a buyer want to talk to us.',
    ) if x)
    data = await llm_router.complete_json(session, "extract", prompt, system=PROFILE_SYSTEM, temperature=0.4,
                                          max_tokens=3500)
    prof = normalize(data, o.name)
    if not prof["summary"]:
        raise OfferingError("The AI couldn't make sense of the material. Add the page about it or a few words, then try again.")
    return prof


def brief_text(o: Offering, prof: dict, max_chars: int = 3000) -> str:
    lines = [f"Offering: {o.name} ({CATEGORIES.get(o.category, 'Service')})" + (f" — {prof['tagline']}" if prof.get("tagline") else "")]
    if prof.get("summary"):
        lines.append(prof["summary"])
    for label, k in (("For", "audience"), ("Problems it solves", "problems"), ("What the client gets", "deliverables"),
                     ("Outcomes", "outcomes"), ("Industries", "industries"), ("What sets it apart", "differentiators"),
                     ("How clients engage", "engagement")):
        if prof.get(k):
            lines.append(f"{label}: " + "; ".join(prof[k]))
    if prof.get("approach"):
        lines.append("How it works: " + "; ".join(f"{s['step']}" + (f" ({s['what']})" if s.get("what") else "")
                                                  for s in prof["approach"]))
    if o.urls:
        lines.append(f"Page: {o.urls[0]}")
    return "\n".join(lines)[:max_chars]


async def _source(session: AsyncSession, name: str) -> KnowledgeSource | None:
    for s in (await session.scalars(select(KnowledgeSource).where(KnowledgeSource.kind == SOURCE))).all():
        if key((s.meta or {}).get("offering") or s.title) == key(name):
            return s
    return None


async def _entity(session: AsyncSession, name: str) -> CompanyEntity | None:
    from app.services import knowledge

    for e in (await session.scalars(select(CompanyEntity).where(CompanyEntity.type == ENTITY_TYPE))).all():
        if knowledge.normalize_name(e.name) == knowledge.normalize_name(name):
            return e
    return None


async def save_profile(session: AsyncSession, org_id, o: Offering, prof: dict) -> dict:
    from app.services import knowledge

    src = await _source(session, o.name)
    if src is None:
        src = KnowledgeSource(organization_id=org_id, kind=SOURCE, title=o.name[:300], meta={"offering": o.name})
        session.add(src)
        await session.flush()
    await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.source_id == src.id))
    await knowledge.add_document(session, src, url=o.urls[0] if o.urls else None, title=f"{o.name}: offering profile",
                                 text=brief_text(o, prof, max_chars=8000), meta={"offering": o.name})
    src.status, src.status_message, src.page_count = "ready", None, len(o.urls)
    src.last_crawled_at = datetime.now(UTC)
    src.url = o.urls[0] if o.urls else None
    try:
        await knowledge.embed_pending(session, limit=50)
    except Exception:  # noqa: BLE001
        log.info("offering profile embedding skipped", exc_info=True)

    ent = await _entity(session, o.name)
    any_confirmed = bool(await session.scalar(select(func.count()).select_from(CompanyEntity)
                                               .where(CompanyEntity.confirmed.is_(True))))
    if ent is None:
        ent = CompanyEntity(organization_id=org_id, type=ENTITY_TYPE, name=o.name[:300], source="offering", data={})
        session.add(ent)
    ent.description = (prof.get("tagline") + ". " if prof.get("tagline") else "") + prof.get("summary", "")
    ent.url = ent.url or (o.urls[0] if o.urls else None)
    ent.confirmed = ent.confirmed or any_confirmed
    ent.public_mention_ok = True
    ent.data = {**(ent.data or {}), "offering_profile": {k: v for k, v in prof.items() if k != "ideas"},
                "category": o.category, "analysed_at": datetime.now(UTC).isoformat()}
    added = await replace_ideas(session, org_id, o, prof, prof.get("ideas") or [])
    return {"ideas": added}


async def offering_ideas(session: AsyncSession, name: str) -> list[Opportunity]:
    rows = (await session.scalars(select(Opportunity).where(Opportunity.source == SOURCE)
                                  .order_by(Opportunity.created_at))).all()
    return [x for x in rows if key((x.data or {}).get("offering") or "") == key(name)]


async def replace_ideas(session: AsyncSession, org_id, o: Offering, prof: dict, ideas: list[dict], *,
                        keep_unused: bool = False) -> int:
    rows = await offering_ideas(session, o.name)
    if not keep_unused:
        for x in rows:
            if x.status == "new":
                await session.delete(x)
    # never the same idea twice: used ones always, and (when adding to them) the ones still planned
    used = {key(x.title) for x in rows if x.status != "new" or keep_unused}
    start = 0 if not keep_unused else 1 + max((int((x.data or {}).get("idx") or 0) for x in rows if x.status == "new"), default=-1)
    brief = brief_text(o, prof)
    n = 0
    for i in ideas:
        if key(i["title"]) in used:
            continue
        session.add(Opportunity(
            organization_id=org_id, title=i["title"][:300], angle=i.get("angle"), source=SOURCE, score=0.7, status="new",
            data={"offering": o.name, "brief": brief, "idx": start + n, "format": i.get("format"),
                  "keywords": [o.name, *o.keywords[:3]], "generated_at": datetime.now(UTC).isoformat()}))
        n += 1
    await session.flush()
    return n


async def profile_of(session: AsyncSession, name: str) -> dict | None:
    ent = await _entity(session, name)
    return (ent.data or {}).get("offering_profile") if ent is not None else None


async def analyse(session: AsyncSession, org_id, o: Offering, progress=None) -> dict:
    if progress:
        await progress(f"Reading what the website says about {o.name}…")
    material = await _material(session, o)
    if progress:
        await progress(f"Writing the {o.name} profile from {len(material)} pages…")
    prof = await write_profile(session, o, material)
    out = await save_profile(session, org_id, o, prof)
    return {"pages": len(material), **out}


async def more_ideas(session: AsyncSession, org_id, name: str, n: int = 8) -> int:
    brand = await brand_of(session)
    o = find(settings_of(brand)["items"], name)
    prof = await profile_of(session, name)
    if o is None or not prof:
        raise OfferingError(f"Analyse {name} first.")
    done = [x.title for x in await offering_ideas(session, name)]
    prompt = "\n\n".join(x for x in (
        brief_text(o, prof),
        "Already used or planned (don't repeat or paraphrase):\n- " + "\n- ".join(done[-60:]) if done else "",
        f'Suggest {n} new, varied social post ideas that would make a buyer want to talk to us about {o.name}. Return '
        f'JSON: {{"post_ideas": [{{"title": "names {o.name}", "angle": "the hook", "format": "post | carousel | short '
        'video | blog"}]}',
    ) if x)
    data = await llm_router.complete_json(session, "plan", prompt, system=PROFILE_SYSTEM, temperature=0.9, max_tokens=1800)
    ideas = _ideas((data or {}).get("post_ideas") if isinstance(data, dict) else data, o.name)
    return await replace_ideas(session, org_id, o, prof, ideas, keep_unused=True)


async def top_up(session: AsyncSession, org_id) -> int:
    brand = await brand_of(session)
    if brand is None:
        return 0
    st = settings_of(brand)
    if not st["share"]:
        return 0
    added, now = 0, datetime.now(UTC)
    for o in st["items"]:
        s = st["state"].get(key(o.name)) or {}
        if not o.enabled or not s.get("analysed_at"):
            continue
        try:
            last = datetime.fromisoformat(s.get("topped_up_at") or "2000-01-01T00:00:00+00:00")
        except ValueError:
            last = now - TOPUP_EVERY
        if now - last < TOPUP_EVERY:
            continue
        if sum(1 for x in await offering_ideas(session, o.name) if x.status == "new") >= LOW_WATER:
            continue
        set_state(await brand_of(session, fresh=True), o.name, topped_up_at=now.isoformat())
        await session.commit()
        try:
            added += await more_ideas(session, org_id, o.name)
        except (OfferingError, llm_router.NoProviderError, llm_router.AllProvidersFailed) as e:
            log.info("offering ideas top-up for %s skipped: %s", o.name, e)
    return added


# ----------------------------------------------------------------------------- the planner's turn
async def next_idea(session: AsyncSession, rnd: random.Random | None = None, *, of_remaining: int = 100) -> Opportunity | None:
    """About `share` per cent of all planned posts: the next offering idea, offerings taking turns. Marks it used.
    of_remaining: the per cent of posts still to share out (after My Products took its turn), so the overall share
    stays as set."""
    brand = await brand_of(session)
    st = settings_of(brand)
    share = st["share"]
    if share <= 0 or of_remaining <= 0:
        return None
    chance = min(100.0, share * 100.0 / of_remaining)
    if (rnd or random).random() * 100 >= chance:
        return None
    current = {key(o.name) for o in st["items"] if o.enabled}
    rows = (await session.scalars(select(Opportunity).where(Opportunity.source == SOURCE, Opportunity.status == "new")
                                  .order_by(Opportunity.created_at).with_for_update(skip_locked=True))).all()
    rows = [x for x in rows if key((x.data or {}).get("offering") or "") in current]
    if not rows:
        return None
    used = (await session.execute(select(Opportunity.data, Opportunity.updated_at).where(
        Opportunity.source == SOURCE, Opportunity.status == "used"))).all()
    last_used: dict[str, datetime] = {}
    for data, at in used:
        k = key((data or {}).get("offering") or "")
        if at and (k not in last_used or at > last_used[k]):
            last_used[k] = at
    old = datetime(2000, 1, 1, tzinfo=UTC)
    opp = min(rows, key=lambda x: (last_used.get(key(x.data.get("offering") or ""), old), int((x.data or {}).get("idx") or 0)))
    opp.status = "used"
    opp.used_count = (opp.used_count or 0) + 1
    await session.flush()
    return opp


# ----------------------------------------------------------------------------- which offering is this about?
def facts_text(o: Offering, prof: dict | None) -> str:
    parts = [brief_text(o, prof, max_chars=FACTS_CHARS) if prof else
             f"Offering: {o.name} ({CATEGORIES.get(o.category, 'Service')})" + (f" — {o.summary}" if o.summary else "")]
    if o.notes:
        parts.append(f"In the owner's words: {o.notes}")
    if not prof:
        parts.append("(Not analysed yet: only the facts above are known.)")
    return "\n".join(parts)[:FACTS_CHARS + 600]


async def identify(session: AsyncSession, *, comment: str | None = None, post_text: str | None = None,
                   post=None, thread: list[str] | None = None, limit: int = 2) -> list[dict]:
    """The offerings a conversation is about (same rules as products.identify): [{"offering", "facts", "why"}]."""
    brand = await brand_of(session)
    items = [o for o in settings_of(brand)["items"] if o.enabled]
    if not items:
        return []
    by_key = {key(o.name): o for o in items}
    score: dict[str, float] = {}
    why: dict[str, str] = {}
    if post is not None:
        named = key(str((post.meta or {}).get("offering") or ""))
        if named in by_key:
            score[named] = 10
            why[named] = "the post was written about it"
    for weight, label, text in ((3, "named in the post", post_text), (2, "named in the comment", comment),
                                (1, "named in the conversation", " ".join(thread or []))):
        if not text:
            continue
        for k, o in by_key.items():
            if o.matches(text):
                score[k] = score.get(k, 0) + weight
                why.setdefault(k, label)
    out = []
    for k in sorted(score, key=lambda k: -score[k])[:limit]:
        out.append({"offering": by_key[k].name, "facts": facts_text(by_key[k], await profile_of(session, by_key[k].name)),
                    "why": why.get(k, "")})
    return out
