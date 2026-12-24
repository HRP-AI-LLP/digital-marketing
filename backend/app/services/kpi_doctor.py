"""Why a dashboard number fell, and what to do about it.

The dashboard compares a period with the one just before it. For every KPI that got worse, `diagnose` takes
the period's own breakdowns (by channel, post type, hour, pipeline state, data coverage…) and writes plain
findings ("LinkedIn brought 610 fewer impressions") and concrete actions ("Make more carousels: they get 3×
the engagement of text posts here"). It is pure arithmetic: no AI, no cost, runs on every dashboard load.
`advise` adds an optional AI plan on request, built from the same findings.
"""
from __future__ import annotations

import json

from sqlalchemy.ext.asyncio import AsyncSession

# a KPI must move at least this much (percent) before it counts as a drop worth explaining
THRESHOLD = 5.0
MIN_POSTS = 3  # a post type / hour needs this many posts before its average means anything

LINKS_HIDDEN = {"instagram": "Instagram doesn't make links in captions clickable: point people to your link-in-bio page",
                "tiktok": "TikTok doesn't make caption links clickable: use your link-in-bio page"}
LINK_IN_COMMENT = {"linkedin_org", "linkedin_person", "facebook_page"}


def _n(v: float) -> str:
    v = float(v)
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.1f}".rstrip("0").rstrip(".") if v % 1 else f"{int(v)}"


def _pct(v: float) -> str:
    return f"{v * 100:.1f}%"


def _per(b: dict, key: str) -> float:
    return b.get(key, 0) / b["posts"] if b.get("posts") else 0.0


def _rate(b: dict) -> float:
    return b.get("engagements", 0) / max(b.get("impressions", 0), 1)


def falling(k: dict) -> bool:
    d = k.get("delta")
    if d is None:
        return False
    return d >= THRESHOLD if k.get("invert") else d <= -THRESHOLD


def _value(b: dict, metric: str) -> float:
    if metric == "engagement_rate":
        return _rate(b)
    if metric == "published":
        return b.get("posts", 0)
    return b.get(metric, 0)


def _contributors(cur: dict[str, dict], prev: dict[str, dict], metric: str, label, limit: int = 3) -> list[dict]:
    """Which channels / types lost the most of `metric` between the two periods."""
    out = []
    for key in set(cur) | set(prev):
        c, p = cur.get(key) or {}, prev.get(key) or {}
        cv, pv = _value(c, metric) if c else 0, _value(p, metric) if p else 0
        if metric == "engagement_rate" and (c.get("impressions", 0) < 50 or p.get("impressions", 0) < 50):
            continue
        if cv < pv:
            out.append({"key": key, "label": label(key), "now": cv, "before": pv, "lost": pv - cv,
                        "posts_now": c.get("posts", 0), "posts_before": p.get("posts", 0)})
    return sorted(out, key=lambda r: r["lost"], reverse=True)[:limit]


def _best(groups: dict[str, dict], metric: str, label, overall: float) -> dict | None:
    """The group (post type, pillar…) that does clearly better than average on `metric` per post."""
    rows = []
    for key, b in groups.items():
        if b.get("posts", 0) < MIN_POSTS:
            continue
        v = _rate(b) if metric == "engagement_rate" else _per(b, metric)
        rows.append((v, key, b))
    if len(rows) < 2 or overall <= 0:
        return None
    v, key, b = max(rows)
    if v < overall * 1.3:
        return None
    return {"key": key, "label": label(key), "value": v, "times": v / overall, "posts": b["posts"]}


def diagnose(kpis: list[dict], ctx: dict) -> dict[str, dict]:
    """{kpi key: {"summary", "findings": [..], "actions": [{"text", "link"?}]}} for every KPI that fell."""
    out: dict[str, dict] = {}
    for k in kpis:
        if not falling(k):
            continue
        fn = {"published": _published, "impressions": _reach, "engagements": _engagement,
              "engagement_rate": _engagement, "clicks": _clicks, "followers": _followers}.get(k["key"])
        if not fn:
            continue
        findings: list[str] = []
        actions: list[dict] = []
        _common(k, ctx, findings, actions)
        fn(k, ctx, findings, actions)
        # keep it readable: at most 6 of each, no duplicates
        seen: set[str] = set()
        acts = []
        for a in actions:
            if a["text"] not in seen:
                seen.add(a["text"])
                acts.append(a)
        out[k["key"]] = {"summary": _summary(k), "findings": findings[:6], "actions": acts[:6]}
    return out


def _summary(k: dict) -> str:
    fmt = _pct if k.get("format") == "pct" else _n
    return f"{k['label']} fell from {fmt(k['previous'])} to {fmt(k['value'])} ({abs(k['delta']):.1f}% down)."


def _common(k: dict, ctx: dict, findings: list[str], actions: list[dict]) -> None:
    key = k["key"]
    cur, prev = ctx["cur"], ctx["prev"]
    # broken channels hide everything that happens on them
    broken = [c for c in ctx["channels"] if c["status"] in ("expired", "error")]
    if broken:
        names = ", ".join(f"{c['platform_label']} ({c['name']})" for c in broken[:3])
        findings.append(f"{len(broken)} channel{'s' if len(broken) > 1 else ''} can't be reached: {names}. "
                        "Nothing gets posted there and no numbers come back.")
        actions.append({"text": "Reconnect the broken channels", "link": "/settings/accounts"})
    # missing numbers look like a drop
    if key in ("impressions", "engagements", "engagement_rate", "clicks") and cur["posts"]:
        cov_c = ctx["with_metrics"]["cur"] / cur["posts"]
        cov_p = ctx["with_metrics"]["prev"] / prev["posts"] if prev["posts"] else 1
        if cov_c < 0.75 and cov_c < cov_p - 0.1:
            missing = cur["posts"] - ctx["with_metrics"]["cur"]
            findings.append(f"{missing} of {cur['posts']} posts in this period have no numbers yet "
                            f"(before: {_pct(1 - cov_p)} had none). Part of this drop is missing data, not lower results.")
            actions.append({"text": "Refresh the numbers from the channels", "link": "/analytics"})
        recent = ctx.get("recent_posts", 0)
        if recent and recent / cur["posts"] >= 0.25:
            findings.append(f"{recent} posts went out in the last 3 days and are still collecting views. "
                            "Compare again in a few days.")
    # channels that went quiet
    quiet = [c for c in ctx["channels"] if c["posts"] == 0 and ctx["prev_posts_per_account"].get(c["id"], 0) > 0]
    if quiet and key != "engagement_rate":
        names = ", ".join(c["platform_label"] for c in quiet[:4])
        findings.append(f"Nothing went out on {names} this period, though it did before.")
        actions.append({"text": f"Plan posts again for {names}", "link": "/settings/schedules"})


def _volume_or_quality(metric: str, noun: str, ctx: dict, findings: list[str], actions: list[dict]) -> None:
    cur, prev = ctx["cur"], ctx["prev"]
    if not prev["posts"]:
        return
    pc, pp = _per(cur, metric), _per(prev, metric)
    if cur["posts"] < prev["posts"] * 0.9:
        findings.append(f"Fewer posts: {cur['posts']} against {prev['posts']} before, so fewer chances to earn {noun}.")
        actions.append({"text": "Bring back your usual posting rhythm", "link": "/settings/schedules"})
    if pp and pc < pp * 0.9:
        findings.append(f"Each post now gets {_n(pc)} {noun} on average, against {_n(pp)} before. "
                        "The content or its timing is landing less well, not only the amount.")


def _channel_findings(metric: str, noun: str, ctx: dict, findings: list[str], actions: list[dict]) -> None:
    lab = ctx["platform_label"]
    for r in _contributors(ctx["by_platform"], ctx["prev_by_platform"], metric, lab, 2):
        if metric == "engagement_rate":
            findings.append(f"{r['label']}: engagement rate {_pct(r['before'])} → {_pct(r['now'])}.")
        elif metric == "published":
            findings.append(f"{r['label']}: {_n(r['before'])} → {_n(r['now'])} posts.")
        else:
            extra = f" ({r['posts_before']} → {r['posts_now']} posts)" if r["posts_now"] != r["posts_before"] else ""
            findings.append(f"{r['label']} brought {_n(r['lost'])} fewer {noun}{extra}.")


def _type_action(metric: str, noun: str, ctx: dict, actions: list[dict]) -> None:
    overall = _rate(ctx["cur"]) if metric == "engagement_rate" else _per(ctx["cur"], metric)
    b = _best(ctx["by_type"], metric, ctx["type_label"], overall)
    if b:
        what = _pct(b["value"]) if metric == "engagement_rate" else f"{_n(b['value'])} {noun} per post"
        share = b["posts"] / max(ctx["cur"]["posts"], 1)
        actions.append({"text": f"Make more {b['label'].lower()} posts: they get {what}, {b['times']:.1f}× your average, "
                                f"yet are only {_pct(share)} of what you post.", "link": "/settings/schedules"})
    p = _best(ctx["by_pillar"], metric, ctx["pillar_label"], overall)
    if p and p["key"] != "none":
        actions.append({"text": f"Lean on the “{p['label']}” topic: {p['times']:.1f}× your average {noun} per post.",
                        "link": "/settings/brand"})


def _hours_action(ctx: dict, actions: list[dict]) -> None:
    good = [h for h in ctx["heatmap"] if h["posts"] >= 2]
    if len(good) < 4:
        return
    good.sort(key=lambda h: h["engagement_rate"], reverse=True)
    top = good[:3]
    avg = sum(h["engagement_rate"] for h in good) / len(good)
    if top[0]["engagement_rate"] < avg * 1.25:
        return
    slots = ", ".join(f"{h['day']} {h['hour']:02d}:00" for h in top)
    actions.append({"text": f"Post in your best slots ({slots}): they get the highest engagement rate.",
                    "link": "/settings/schedules"})


def _published(k, ctx, findings, actions):
    pipe = ctx["pipeline"]
    waiting = pipe.get("in_review", 0) + pipe.get("draft", 0)
    if waiting:
        findings.append(f"{waiting} posts due in this period are still waiting for approval.")
        actions.append({"text": "Approve the waiting posts, or switch trusted schedules to post automatically", "link": "/approvals"})
    if pipe.get("failed"):
        findings.append(f"{pipe['failed']} posts failed to publish.")
        actions.append({"text": "Open the failed posts and retry them", "link": "/posts?status=failed"})
    if pipe.get("manual_pending"):
        findings.append(f"{pipe['manual_pending']} posts are waiting for you to post them by hand.")
        actions.append({"text": "Post the hand-posted ones", "link": "/calendar"})
    if pipe.get("skipped"):
        findings.append(f"{pipe['skipped']} planned posts were skipped.")
    planned = sum(c for s, c in pipe.items() if s != "skipped")
    if planned < ctx["prev"]["posts"]:
        findings.append(f"Only {planned} posts were planned for this period, fewer than the {ctx['prev']['posts']} published before.")
        actions.append({"text": "Add posting days or channels to your schedules", "link": "/settings/schedules"})
    _channel_findings("published", "posts", ctx, findings, actions)


def _reach(k, ctx, findings, actions):
    _volume_or_quality("impressions", "impressions", ctx, findings, actions)
    _channel_findings("impressions", "impressions", ctx, findings, actions)
    tags_c, tags_p = ctx["avg_hashtags"]["cur"], ctx["avg_hashtags"]["prev"]
    if tags_p >= 1 and tags_c < tags_p * 0.6:
        findings.append(f"Posts carry fewer hashtags: {_n(tags_c)} on average, against {_n(tags_p)} before.")
        actions.append({"text": "Add 3–5 relevant hashtags per post (fewer on LinkedIn, none needed on Facebook)",
                        "link": "/settings/brand"})
    vis_c, vis_p = ctx["visual_share"]["cur"], ctx["visual_share"]["prev"]
    if vis_p and vis_c < vis_p - 0.15:
        findings.append(f"Fewer posts have an image or video: {_pct(vis_c)} against {_pct(vis_p)} before. "
                        "Feeds show visual posts to more people.")
        actions.append({"text": "Add an image, carousel or short video to more posts", "link": "/media"})
    _type_action("impressions", "impressions", ctx, actions)
    _hours_action(ctx, actions)


def _engagement(k, ctx, findings, actions):
    metric = k["key"]
    if metric == "engagements":
        _volume_or_quality("engagements", "engagements", ctx, findings, actions)
    _channel_findings(metric, "engagements", ctx, findings, actions)
    q_c, q_p = ctx["question_share"]["cur"], ctx["question_share"]["prev"]
    if q_p and q_c < q_p - 0.15:
        findings.append(f"Fewer posts ask the reader something: {_pct(q_c)} against {_pct(q_p)} before.")
    if q_c < 0.3:
        actions.append({"text": "End more posts with a real question people can answer in a comment", "link": "/settings/brand"})
    cur = ctx["cur"]
    if cur["engagements"] and (cur["comments"] / cur["engagements"]) < 0.05:
        actions.append({"text": "Reply to every comment within a few hours: replies bring more comments and reach",
                        "link": "/inbox"})
    if metric == "engagement_rate" and ctx["cur"]["impressions"] > ctx["prev"]["impressions"] * 1.2:
        findings.append("Impressions grew faster than engagement: more people saw the posts, but a wider, "
                        "less interested audience. The rate often dips when reach jumps.")
    neg = ctx["mentions_negative"]
    if neg >= 3:
        findings.append(f"{neg} negative mentions of your brand came in this period.")
        actions.append({"text": "Answer the negative mentions", "link": "/listening"})
    _type_action(metric, "engagements" if metric == "engagements" else "engagement", ctx, actions)
    _hours_action(ctx, actions)


def _clicks(k, ctx, findings, actions):
    lp_c, lp_p = ctx["link_posts"]["cur"], ctx["link_posts"]["prev"]
    if lp_p and lp_c < lp_p * 0.8:
        findings.append(f"Fewer posts carry a link: {lp_c} against {lp_p} before.")
        actions.append({"text": "Add a link to your product or offer to more posts", "link": "/products"})
    if ctx["link_clicks"]["prev"] and ctx["link_clicks"]["cur"] < ctx["link_clicks"]["prev"]:
        findings.append(f"Clicks on your short links fell from {_n(ctx['link_clicks']['prev'])} to {_n(ctx['link_clicks']['cur'])}.")
    _channel_findings("clicks", "clicks", ctx, findings, actions)
    plats = {r["key"] for r in _contributors(ctx["by_platform"], ctx["prev_by_platform"], "clicks", str, 5)} | set(ctx["by_platform"])
    for p in sorted(plats & set(LINKS_HIDDEN)):
        actions.append({"text": LINKS_HIDDEN[p], "link": "/link-in-bio"})
    if plats & LINK_IN_COMMENT:
        actions.append({"text": "On LinkedIn and Facebook, put the link in the first comment instead of the post: "
                                "posts with links in the text are shown to fewer people.", "link": "/settings/schedules"})
    actions.append({"text": "Say clearly what the reader gets by clicking (a free demo, a guide, a price) in the last line",
                    "link": "/settings/brand"})
    _type_action("clicks", "clicks", ctx, actions)


def _followers(k, ctx, findings, actions):
    losing = sorted((c for c in ctx["channels"] if (c["followers_change"] or 0) < 0), key=lambda c: c["followers_change"])
    for c in losing[:3]:
        findings.append(f"{c['platform_label']} ({c['name']}) lost {abs(c['followers_change'])} followers.")
    if ctx["cur"]["posts"] < ctx["prev"]["posts"]:
        findings.append(f"You posted less ({ctx['cur']['posts']} against {ctx['prev']['posts']}); people unfollow quiet accounts.")
        actions.append({"text": "Keep a steady rhythm: a few posts a week on every channel", "link": "/settings/schedules"})
    actions.append({"text": "Mix in more helpful posts (tips, how-tos) and fewer sales posts", "link": "/settings/brand"})
    actions.append({"text": "Reply to comments and messages quickly", "link": "/inbox"})
    _hours_action(ctx, actions)


# ---------------------------------------------------------------------------------------------------- AI plan
SYSTEM = ("You are a hands-on social media strategist for a small B2B company. You give specific, practical advice "
          "grounded only in the numbers you are given. Never invent numbers. Never suggest buying followers, "
          "engagement pods, or asking for likes. Reply as JSON only.")


async def advise(session: AsyncSession, data: dict, key: str, company: str) -> dict:
    """An AI-written improvement plan for one falling KPI, from the dashboard's own numbers."""
    from app.services.llm import router as llm_router

    k = next((x for x in data["kpis"] if x["key"] == key), None)
    if not k:
        raise ValueError("Unknown metric.")
    diag = data.get("diagnosis", {}).get(key) or {"summary": "", "findings": [], "actions": []}
    posts = data.get("top_posts", [])
    with_numbers = [p for p in posts if p.get("has_metrics")]
    best = with_numbers[:5]
    worst = sorted(with_numbers, key=lambda p: (p["engagements"], p["impressions"]))[:5]

    def brief(p):
        return {"channel": p["platform_label"], "type": p["post_type"], "title": p["title"][:120],
                "impressions": p["impressions"], "engagements": p["engagements"], "clicks": p["clicks"]}

    facts = {
        "metric": k["label"], "now": k["value"], "before": k["previous"], "change_percent": k["delta"],
        "period_days": data["period"]["days"], "findings": diag["findings"], "suggested": [a["text"] for a in diag["actions"]],
        "by_channel": [{"channel": r["label"], "posts": r["posts"], "impressions": r["impressions"],
                        "engagements": r["engagements"], "rate": r["engagement_rate"]} for r in data["by_platform"][:8]],
        "by_post_type": [{"type": r["label"], "posts": r["posts"], "impressions": r["impressions"],
                          "engagements": r["engagements"], "rate": r["engagement_rate"]} for r in data["by_post_type"][:8]],
        "best_posts": [brief(p) for p in best], "weakest_posts": [brief(p) for p in worst],
    }
    prompt = (f"Company: {company}\nThe dashboard metric below went down. Using only these facts, explain the most likely "
              f"causes and give a prioritised plan for the next 2 weeks.\n\n{json.dumps(facts, default=str)}\n\n"
              'Reply as JSON: {"diagnosis": "2-3 sentences on why it fell", "plan": [{"title": "short action", '
              '"why": "the number that supports it", "how": "exactly what to do this week"}], '
              '"post_ideas": ["3 concrete post ideas that fit what works best here"]}. 3 to 5 plan items.')
    res = await llm_router.complete_json(session, "plan", prompt, system=SYSTEM, temperature=0.4, max_tokens=1400)
    plan = [p for p in (res.get("plan") or []) if isinstance(p, dict) and p.get("title")][:5]
    ideas = [str(i) for i in (res.get("post_ideas") or []) if i][:5]
    return {"key": key, "diagnosis": str(res.get("diagnosis") or diag["summary"]), "plan": [
        {"title": str(p.get("title"))[:160], "why": str(p.get("why") or "")[:400], "how": str(p.get("how") or "")[:600]}
        for p in plan], "post_ideas": ideas}
