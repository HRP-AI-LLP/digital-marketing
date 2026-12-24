"""Launches: listing your products and offerings on launch sites, communities, directories and review sites.

Honest limits, built in:
- Hacker News's API is read-only and Product Hunt's API can't create posts; most directories (Indie Hackers,
  BetaList, Peerlist, DevHunt, Fazier, Microlaunch, Uneed, AI directories) have no API at all, and Reddit no longer
  gives new apps API access. Their rules also forbid bots and vote requests. So the studio does everything around
  the click: it writes each listing to the site's rules and length limits, plans the dates (Product Hunt on a
  Tuesday–Thursday at 12:01 am Pacific, Show HN on a US weekday morning, Peerlist on a Monday…), reminds you on the
  day, opens the site's submit page with the text ready to copy, and tracks the listing once you paste its link
  (Hacker News score and comments from its public API; others by hand).
- Review sites (G2, Trustpilot) get real reviews only: the studio sends review requests to your customers by
  e-mail and tracks them. It never writes reviews itself.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.launches import Launch, ReviewInvite
from app.services.llm import router as llm_router

KINDS = {"launch": "Launch sites", "community": "Communities", "directory": "Directories",
         "ai": "AI directories", "review": "Review sites", "profile": "Company profiles"}


@dataclass(frozen=True)
class Platform:
    id: str
    name: str
    kind: str
    url: str
    submit_url: str
    fields: tuple[tuple[str, str, int], ...]  # (key, label, max characters)
    guide: str  # audience, tone and rules, for the AI and for you
    timing: str = ""
    weekdays: tuple[int, ...] = ()  # 0 = Monday; empty = any day
    per: str = "subject"  # subject | company (one listing for the whole company)
    ai_only: bool = False
    color: str = "475569"
    tips: tuple[str, ...] = field(default=())


T = "title"
PLATFORMS: dict[str, Platform] = {p.id: p for p in [
    Platform("producthunt", "Product Hunt", "launch", "https://www.producthunt.com", "https://www.producthunt.com/posts/new",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 260),
              ("first_comment", "Maker's first comment", 1200), ("topics", "Topics (up to 3, comma separated)", 120)),
             "Tech early adopters. Plain, specific, benefit-first. Tagline without the product name, no hype words. "
             "The maker's comment says who you are, why you built it, what's free, and asks for feedback, never for "
             "upvotes (asking for votes breaks Product Hunt's rules).",
             "Tuesday to Thursday, 12:01 am Pacific (1:31 pm IST): the day runs on Pacific time.", (1, 2, 3),
             color="DA552F", tips=("Prepare a 1270×760 gallery image and a logo before the day.",
                                   "Reply to every comment during the day.")),
    Platform("hackernews", "Hacker News (Show HN)", "community", "https://news.ycombinator.com",
             "https://news.ycombinator.com/submit",
             ((T, "Title", 80), ("url", "Link", 300), ("text", "First comment (posted by you right after)", 2000)),
             "Engineers and founders; allergic to marketing. Title must start with 'Show HN: ' followed by the name "
             "and a plain description: no superlatives, no exclamation marks, no emoji. Show HN is only for things "
             "people can try now. The first comment tells the backstory and technical choices, honestly, and invites "
             "criticism. Never ask for upvotes.",
             "A US weekday morning, 8–10 am Eastern (6:30–8:30 pm IST).", (0, 1, 2, 3), color="FF6600",
             tips=("Make sure people can try it without a long sign-up.", "Answer questions in the thread for hours.")),
    Platform("reddit", "Reddit", "community", "https://www.reddit.com", "https://www.reddit.com/submit",
             (("subreddits", "Subreddits (with their self-promotion rules)", 400), (T, "Title", 300), ("body", "Post", 4000)),
             "Value first: share what you learned or a useful result, say plainly that you made it, and ask a real "
             "question. Suggest 3–5 fitting subreddits (e.g. r/SideProject, r/SaaS, r/startups on its feedback "
             "threads, r/IndiaStartups, topical ones) and note each one's self-promotion rule. Post to one subreddit "
             "per day, never the same text twice.",
             "Mid-morning US Eastern; one subreddit per day.", color="FF4500",
             tips=("Reddit doesn't give new apps API access, so post with your own account.",)),
    Platform("indiehackers", "Indie Hackers", "community", "https://www.indiehackers.com", "https://www.indiehackers.com",
             (("tagline", "Product tagline", 80), ("description", "Product description", 600), (T, "Post title", 120),
              ("body", "Post (story, numbers, lessons)", 4000)),
             "Bootstrapped founders who like transparent stories: what you built, why, numbers, mistakes, next steps. "
             "Conversational, specific, no sales pitch.", "Any weekday.", color="0E2439"),
    Platform("peerlist", "Peerlist Launchpad", "launch", "https://peerlist.io", "https://peerlist.io/launchpad",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500),
              ("first_comment", "First comment", 800)),
             "Builders and developers. Clear, friendly, specific; what it does and who it's for.",
             "Launches run weekly from Monday.", (0,), color="00AA45"),
    Platform("devhunt", "DevHunt", "launch", "https://devhunt.org", "https://devhunt.org",
             (("name", "Name", 40), ("tagline", "Slogan", 60), ("description", "Description", 300)),
             "Developer tools only. Technical, concrete: what developers can do with it, stack, integrations.",
             "Weekly launches; book a week ahead.", color="3B82F6"),
    Platform("fazier", "Fazier", "launch", "https://fazier.com", "https://fazier.com",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "Makers and early adopters. Short, benefit-first.", "Daily launches.", color="F97316"),
    Platform("microlaunch", "Microlaunch", "launch", "https://microlaunch.net", "https://microlaunch.net",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "Indie makers; launches run for a month and collect feedback. Friendly and clear.", "Any day.",
             color="8B5CF6"),
    Platform("betalist", "BetaList", "directory", "https://betalist.com", "https://betalist.com/submit",
             (("name", "Name", 40), ("tagline", "One-liner", 60), ("description", "Description", 500)),
             "Early adopters looking for new startups in beta or recently launched. What's new about it, who it's "
             "for. The free queue can take weeks.", "Submit early: the free queue is long.", color="1D4ED8"),
    Platform("uneed", "Uneed", "directory", "https://www.uneed.best", "https://www.uneed.best",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "Makers and tool hunters; daily launches with a queue. Clear and specific.", "Daily launches (queue).",
             color="0EA5E9"),
    Platform("stackhub", "StackHub", "directory", "", "",
             (("name", "Name", 40), ("tagline", "Tagline", 80), ("description", "Description", 500)),
             "Software directory listing. Plain and factual: what it does, for whom, key features.",
             "Any day. Add its submit link in the launch.", color="64748B"),
    Platform("taaft", "There's An AI For That", "ai", "https://theresanaiforthat.com", "https://theresanaiforthat.com",
             (("name", "Name", 40), ("tagline", "Task it does (a few words)", 60), ("description", "Description", 500)),
             "AI tools directory, organised by task. Name the single task the AI does, then how.", "Any day; listings "
             "may be paid.", ai_only=True, color="111827"),
    Platform("futurepedia", "Futurepedia", "ai", "https://www.futurepedia.io", "https://www.futurepedia.io",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "AI tools directory for professionals. Use cases and features, plain words.", "Any day; listings may be "
             "paid.", ai_only=True, color="2563EB"),
    Platform("toolify", "Toolify", "ai", "https://www.toolify.ai", "https://www.toolify.ai",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "AI tools directory. Features, use cases, pricing in plain words.", "Any day; listings may be paid.",
             ai_only=True, color="7C3AED"),
    Platform("topai", "TopAI.tools", "ai", "https://topai.tools", "https://topai.tools",
             (("name", "Name", 40), ("tagline", "Tagline", 60), ("description", "Description", 500)),
             "AI tools directory. Clear category, use cases and features.", "Any day.", ai_only=True, color="059669"),
    Platform("g2", "G2", "review", "https://www.g2.com", "https://sell.g2.com",
             (("description", "Product description for your G2 profile", 1000), ("categories", "Categories", 200)),
             "B2B software buyers. Factual product description with categories. Reviews come only from real "
             "customers: the studio sends them review requests.", "Claim the profile once; ask customers regularly.",
             color="FF492C"),
    Platform("trustpilot", "Trustpilot", "review", "https://www.trustpilot.com", "https://business.trustpilot.com",
             (("description", "Company description", 1000),),
             "Consumers and businesses checking trust. Factual company description. Reviews come only from real "
             "customers: the studio sends them review requests.", "Claim the profile once; ask customers regularly.",
             per="company", color="00B67A"),
    Platform("crunchbase", "Crunchbase", "profile", "https://www.crunchbase.com", "https://www.crunchbase.com",
             (("short_description", "Short description", 140), ("description", "Full description", 1200),
              ("categories", "Industries", 200)),
             "Investors and journalists. Factual company profile: what the company does, products, markets, founding "
             "facts that you confirm. No hype.", "Once; update after milestones.", per="company", color="0288D1"),
    # --- more launch sites and directories
    Platform("launchingnext", "Launching Next", "launch", "https://www.launchingnext.com", "https://www.launchingnext.com/submit/",
             (("name", "Name", 40), ("tagline", "Tagline", 80), ("description", "Description", 500)),
             "Startup fans browsing new launches. Plain one-liner, then what it does and for whom.",
             "Any day; free listings wait in a queue.", color="0F766E"),
    Platform("saashub", "SaaSHub", "directory", "https://www.saashub.com", "https://www.saashub.com/submit",
             (("name", "Name", 40), ("tagline", "Tagline", 80), ("description", "Description", 600),
              ("alternatives", "Well-known alternatives it competes with", 200)),
             "Buyers comparing software alternatives. Factual: what it does, who it's for, how it differs from the "
             "named alternatives. Name only real competitors you're sure of.", "Any day.", color="E11D48"),
    Platform("alternativeto", "AlternativeTo", "directory", "https://alternativeto.net", "https://alternativeto.net",
             (("name", "Name", 40), ("tagline", "Short description", 120), ("description", "Description", 800),
              ("alternatives", "Apps it's an alternative to", 200)),
             "People looking for alternatives to a known app. Sign in, then 'Add new app'. Say which apps it replaces "
             "and why someone would switch, factually.", "Any day; new apps are checked by moderators.",
             color="1E40AF"),
    Platform("saasworthy", "SaaSworthy", "directory", "https://www.saasworthy.com", "https://www.saasworthy.com",
             (("name", "Name", 40), ("tagline", "Tagline", 80), ("description", "Description", 800),
              ("features", "Key features (comma separated)", 400)),
             "Business software buyers. Factual description, features and who it suits. Use 'List your product' "
             "on the site.", "Any day.", color="F59E0B"),
    Platform("futuretools", "FutureTools", "ai", "https://www.futuretools.io", "https://www.futuretools.io/submit-a-tool",
             (("name", "Name", 40), ("tagline", "Short description", 100), ("description", "Description", 500)),
             "Curated AI tools directory. The one thing the AI does, in plain words, and who uses it.",
             "Any day; tools are curated, not all are accepted.", ai_only=True, color="4F46E5"),
    # --- communities where an honest, useful post works
    Platform("devto", "DEV Community", "community", "https://dev.to", "https://dev.to/new",
             ((T, "Article title", 120), ("tags", "Tags (up to 4, comma separated)", 80), ("body", "Article (Markdown)", 6000)),
             "Developers. A genuinely useful technical article (how you built something, a lesson, a tutorial) that "
             "mentions the product once, naturally, near the end. No sales pitch: promotional posts get removed.",
             "Any weekday morning US time.", color="0A0A0A",
             tips=("Use up to 4 tags; #showdev is for sharing what you built.",)),
    Platform("quora", "Quora", "community", "https://www.quora.com", "https://www.quora.com",
             (("questions", "Questions worth answering (search these on Quora)", 400), ("answer", "Answer", 3000)),
             "People asking practical questions. Suggest 3 real kinds of questions to search for, then write one "
             "helpful answer that stands on its own and mentions the product only where it truly helps, saying you "
             "built it. Never copy the same answer to many questions.", "Any day; one or two answers a week.",
             color="B92B27"),
    # --- review sites for software and for services
    Platform("capterra", "Capterra (with GetApp and Software Advice)", "review", "https://www.capterra.com",
             "https://www.capterra.com/vendors/sign-up",
             (("description", "Product description", 1000), ("categories", "Categories", 200),
              ("features", "Key features (comma separated)", 400)),
             "Business software buyers. One free vendor listing appears on Capterra, GetApp and Software Advice. "
             "Factual description, categories and features. Reviews come only from real customers.",
             "List once; ask customers for reviews regularly.", color="FF9D28"),
    Platform("trustradius", "TrustRadius", "review", "https://www.trustradius.com", "https://www.trustradius.com/vendors",
             (("description", "Product description", 1000), ("categories", "Categories", 200)),
             "B2B buyers who read detailed reviews. Factual description and categories. Reviews come only from "
             "real customers.", "Claim once; ask customers for reviews regularly.", color="2F6FDE"),
    Platform("clutch", "Clutch", "review", "https://clutch.co", "https://clutch.co/get-listed",
             (("tagline", "Tagline", 80), ("description", "Company description", 1500),
              ("services", "Services and focus (comma separated)", 400)),
             "Companies hiring IT, AI and consulting firms. Describe the company's services, industries and how you "
             "work, factually. Reviews come from real clients (Clutch interviews them).",
             "List once; ask happy clients for reviews.", per="company", color="17313B",
             tips=("Best for your consultancy and custom-solution offerings.",)),
    Platform("goodfirms", "GoodFirms", "review", "https://www.goodfirms.co", "https://www.goodfirms.co/get-listed",
             (("tagline", "Tagline", 80), ("description", "Company description", 1500),
              ("services", "Services (comma separated)", 400)),
             "Buyers looking for software and IT service companies. Company description, services and focus "
             "areas, factually. Reviews come only from real clients.", "List once; ask clients for reviews.",
             per="company", color="1E3A8A"),
    Platform("googlebusiness", "Google Business Profile", "profile", "https://www.google.com/business/",
             "https://www.google.com/business/",
             (("description", "Business description", 750), ("categories", "Business categories", 200),
              ("services", "Services (comma separated)", 400)),
             "People finding you on Google Search and Maps. Plain description of what the company does and where it "
             "serves; no links, no promotions in the description (Google's rule). Reviews come only from real "
             "customers.", "Once; add a post or photo now and then.", per="company", color="4285F4",
             tips=("Verification by Google can take a few days.",)),
]}


def public(p: Platform) -> dict:
    return {"id": p.id, "name": p.name, "kind": p.kind, "kind_label": KINDS[p.kind], "url": p.url,
            "submit_url": p.submit_url, "timing": p.timing, "per": p.per, "ai_only": p.ai_only, "color": p.color,
            "fields": [{"key": k, "label": label, "max": n} for k, label, n in p.fields], "guide": p.guide,
            "tips": list(p.tips)}


class LaunchError(ValueError):
    """Shown to the user as is."""


# ----------------------------------------------------------------------------- subjects
async def subjects(session: AsyncSession) -> list[dict]:
    """What can be launched: My Products and My Offerings (enabled ones)."""
    from app.services import media_policy, offerings, products

    brand = await offerings.brand_of(session)
    out: list[dict] = []
    if brand is None:
        return out
    for d in media_policy.from_settings(brand.settings).demos:
        out.append({"kind": "product", "name": d.product, "url": products.public_url(d), "ai": False, "group": "My Products"})
    for o in offerings.settings_of(brand)["items"]:
        if o.enabled:
            out.append({"kind": "offering", "name": o.name, "url": (o.urls or [None])[0],
                        "ai": o.category == "ai_solution", "group": o.group or offerings.CATEGORIES.get(o.category, "Offering")})
    return out


async def facts(session: AsyncSession, kind: str, name: str) -> tuple[str, str | None]:
    """What the studio knows about it (for writing) and the page to send people to."""
    from app.services import media_policy, offerings, products

    brand = await offerings.brand_of(session)
    if brand is None:
        raise LaunchError("Set up the brand first.")
    if kind == "product":
        d = next((x for x in media_policy.from_settings(brand.settings).demos if products.key(x.product) == products.key(name)), None)
        if d is None:
            raise LaunchError(f"{name} isn't in My Products any more.")
        prof = (await products._profiles(session)).get(products.key(d.product))
        return products.facts_text(d, prof), products.public_url(d)
    if kind == "offering":
        o = offerings.find(offerings.settings_of(brand)["items"], name)
        if o is None:
            raise LaunchError(f"{name} isn't in My Offerings any more.")
        prof = await offerings.profile_of(session, o.name)
        return offerings.facts_text(o, prof), (o.urls or [None])[0]
    # the company itself (Crunchbase, Trustpilot)
    from app.models import Organization
    from app.services import knowledge

    org = await session.scalar(select(Organization).where(Organization.id == brand.organization_id))
    text = await knowledge.company_context(session, max_chars=5000)
    head = f"Company: {org.name}" + (f" ({org.website})" if org and org.website else "") if org else ""
    return "\n".join(x for x in (head, text) if x) or name, (org.website if org else None)


def tagged(url: str | None, platform: str) -> str | None:
    """The page with UTM tags, so visits from each site show up in analytics."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    q = parts.query + ("&" if parts.query else "") + urlencode(
        {"utm_source": platform, "utm_medium": "launch", "utm_campaign": "launches"})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, q, parts.fragment))


# ----------------------------------------------------------------------------- planning
def schedule(platform_ids: list[str], start: date) -> dict[str, date]:
    """Dates for a campaign: directories and communities in the first days (one a day), then Product Hunt on the
    next Tuesday–Thursday at least a week in, Show HN two days after, Reddit after that; company profiles on day 1."""
    out: dict[str, date] = {}
    day = start
    order = sorted(platform_ids, key=lambda p: ["profile", "review", "directory", "ai", "launch", "community"].index(
        PLATFORMS[p].kind) if p in PLATFORMS else 9)
    for pid in order:
        p = PLATFORMS.get(pid)
        if p is None or pid in ("producthunt", "hackernews", "reddit"):
            continue
        if p.kind in ("profile", "review"):
            out[pid] = start
            continue
        d = day
        while p.weekdays and d.weekday() not in p.weekdays:
            d += timedelta(days=1)
        out[pid] = d
        day = d + timedelta(days=1)
    big = max(start + timedelta(days=7), day)
    if "producthunt" in platform_ids:
        d = big
        while d.weekday() not in PLATFORMS["producthunt"].weekdays:
            d += timedelta(days=1)
        out["producthunt"] = d
        big = d + timedelta(days=2)
    if "hackernews" in platform_ids:
        d = big
        while d.weekday() not in PLATFORMS["hackernews"].weekdays:
            d += timedelta(days=1)
        out["hackernews"] = d
        big = d + timedelta(days=1)
    if "reddit" in platform_ids:
        out["reddit"] = big
    return out


async def plan(session: AsyncSession, org_id: uuid.UUID, *, kind: str, name: str, platform_ids: list[str],
               start: date, user_id: uuid.UUID | None = None) -> list[Launch]:
    """Create the launches of one campaign (skips sites it's already planned or listed on)."""
    unknown = [p for p in platform_ids if p not in PLATFORMS]
    if unknown:
        raise LaunchError(f"Unknown sites: {', '.join(unknown)}")
    if not platform_ids:
        raise LaunchError("Choose at least one site.")
    _facts, url = await facts(session, kind, name)
    dates = schedule(platform_ids, start)
    campaign = uuid.uuid4().hex[:12]
    made: list[Launch] = []
    for pid in platform_ids:
        p = PLATFORMS[pid]
        skind, sname = ("company", "Company profile") if p.per == "company" else (kind, name)
        exists = await session.scalar(select(Launch.id).where(
            Launch.platform == pid, Launch.subject_kind == skind, Launch.subject == sname,
            Launch.status != "skipped"))
        if exists:
            continue
        link = tagged(url, pid) if skind != "company" else None
        lr = Launch(organization_id=org_id, platform=pid, subject_kind=skind, subject=sname[:300], status="planned",
                    planned_for=dates.get(pid, start), copy={}, link=link, metrics={}, meta={"campaign": campaign},
                    created_by=user_id)
        session.add(lr)
        made.append(lr)
    await session.flush()
    return made


# ----------------------------------------------------------------------------- writing
SYSTEM = ("You write launch listings for a company's products and services, one site at a time, following that "
          "site's audience, tone, rules and length limits exactly. You use only the facts given: never invent "
          "numbers, customers, awards or reviews, and never ask anyone for upvotes. Return JSON only.")


def _clip(v, n: int) -> str:
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v)
    s = re.sub(r"[ \t]+", " ", str(v or "")).strip()
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut[n // 2:] else cut).rstrip(" ,.;:-") + "…"


async def write(session: AsyncSession, lr: Launch) -> dict:
    """The listing's fields for its site, from what the studio knows about the product or offering."""
    p = PLATFORMS.get(lr.platform)
    if p is None:
        raise LaunchError("Unknown site.")
    text, url = await facts(session, lr.subject_kind, lr.subject)
    link = lr.link or tagged(url, p.id) or url or ""
    fields = {k: f"{label} (at most {n} characters)" for k, label, n in p.fields}
    prompt = "\n\n".join(x for x in (
        f"Site: {p.name} ({KINDS[p.kind]}). Audience, tone and rules: {p.guide}",
        f"Facts about what we're listing:\n{text[:6000]}",
        f"Link to use: {link}" if link else "",
        f"Notes from us: {lr.notes}" if lr.notes else "",
        "Write each field for this site. Return JSON with exactly these keys: " + json.dumps(fields, ensure_ascii=False),
    ) if x)
    data = await llm_router.complete_json(session, "write", prompt, system=SYSTEM, temperature=0.6, max_tokens=2500)
    if not isinstance(data, dict):
        raise LaunchError("The AI didn't return the listing. Try again.")
    out = {}
    for k, _label, n in p.fields:
        v = data.get(k)
        if k == "url":
            v = link or v
        out[k] = _clip(v, n) if k not in ("body", "text", "first_comment", "description") else str(v or "").strip()[:n]
    if p.id == "hackernews":
        t = re.sub(r"^\s*show\s*hn\s*[:\-]?\s*", "", out.get(T, ""), flags=re.I)
        t = re.sub(r"[!🚀✨🔥]+", "", t).strip()
        out[T] = _clip("Show HN: " + t, 80)
    return out


# ----------------------------------------------------------------------------- tracking
HN_ITEM = re.compile(r"news\.ycombinator\.com/item\?id=(\d+)")


async def refresh_metrics(lr: Launch) -> dict | None:
    """Votes and comments for a live listing, where the site shares them publicly (Hacker News; Reddit's public
    JSON when it answers). Others are tracked by hand."""
    url = lr.listing_url or ""
    data: dict | None = None
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "HRP-Studio/1.0 (launch tracker)"}) as http:
        if m := HN_ITEM.search(url):
            r = await http.get(f"https://hacker-news.firebaseio.com/v0/item/{m.group(1)}.json")
            if r.is_success and isinstance(r.json(), dict):
                j = r.json()
                data = {"score": j.get("score"), "comments": j.get("descendants")}
        elif "reddit.com/r/" in url and "/comments/" in url:
            try:
                r = await http.get(url.split("?")[0].rstrip("/") + ".json")
                j = r.json() if r.is_success else None
                post = j[0]["data"]["children"][0]["data"] if isinstance(j, list) else None
                if post:
                    data = {"score": post.get("score"), "comments": post.get("num_comments")}
            except (ValueError, KeyError, IndexError, httpx.HTTPError):
                data = None
    if data is None:
        return None
    now = datetime.now(UTC).isoformat()
    hist = list((lr.metrics or {}).get("history") or [])[-60:]
    hist.append({"at": now, **data})
    lr.metrics = {**(lr.metrics or {}), **data, "checked_at": now, "history": hist}
    return data


def out(lr: Launch) -> dict:
    p = PLATFORMS.get(lr.platform)
    today = date.today()
    return {
        "id": str(lr.id), "platform": lr.platform, "platform_name": p.name if p else lr.platform,
        "kind": p.kind if p else "directory", "color": p.color if p else "475569",
        "subject_kind": lr.subject_kind, "subject": lr.subject, "status": lr.status,
        "planned_for": lr.planned_for.isoformat() if lr.planned_for else None,
        "due": bool(lr.planned_for and lr.planned_for <= today and lr.status in ("planned", "ready", "writing")),
        "copy": lr.copy or {}, "link": lr.link, "listing_url": lr.listing_url,
        "submitted_at": lr.submitted_at.isoformat() if lr.submitted_at else None, "metrics": lr.metrics or {},
        "notes": lr.notes, "error": lr.error, "submit_url": (lr.meta or {}).get("submit_url") or (p.submit_url if p else ""),
        "timing": p.timing if p else "", "tips": list(p.tips) if p else [],
    }


# ----------------------------------------------------------------------------- reviews
def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def review_link(platform: str, settings: dict) -> str | None:
    """Where customers leave a review: the link you saved, or the site's standard review page for your domain."""
    r = (settings or {}).get("reviews") or {}
    if r.get(f"{platform}_url"):
        return r[f"{platform}_url"]
    if platform == "trustpilot" and r.get("domain"):
        return f"https://www.trustpilot.com/evaluate/{r['domain']}"
    return None


async def recently_invited(session: AsyncSession, platform: str, emails: list[str], days: int = 90) -> set[str]:
    since = datetime.now(UTC) - timedelta(days=days)
    hashes = [email_hash(e) for e in emails]
    rows = (await session.scalars(select(ReviewInvite.email_hash).where(
        ReviewInvite.platform == platform, ReviewInvite.email_hash.in_(hashes), ReviewInvite.status != "failed",
        ReviewInvite.created_at >= since))).all()
    return set(rows)
