"""The public course page: /learn/<org slug>/<course slug>. Unauthenticated, read-only, server-rendered (no
script). Shows the course roadmap, then for every lesson that has been published: its videos, key points, the
code with its real output, the quiz with answers, the "Your turn" task and its solution, and the monthly
challenges. Drafts never appear. A course owner can switch the page off (course.settings["public_page"] = false).
Only this GET path is allowed through the public tunnel (see main.tunnel_guard)."""

from __future__ import annotations

import html
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.api.linkinbio import SECURITY_HEADERS
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models.academy import Course
from app.models.identity import Organization
from app.models.marketing import Post
from app.services import academy

public = APIRouter(tags=["course page public"], include_in_schema=False)
SLUG = re.compile(r"^[a-z0-9-]{1,80}$")
LIVE_STATUSES = {"published"}
PLATFORM_NAME = {"youtube": "YouTube", "linkedin_org": "LinkedIn", "linkedin": "LinkedIn", "x": "X", "tiktok": "TikTok"}
NOT_FOUND = ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
             "content='width=device-width,initial-scale=1'><title>Course not found</title></head><body style="
             "'font-family:system-ui,sans-serif;text-align:center;padding:60px 16px;color:#334155'><h1>Course not "
             "found</h1><p>This course page doesn't exist or isn't public.</p></body></html>")


def e(v: object) -> str:
    return html.escape(str(v or ""), quote=True)


def _is_live(p: Post) -> bool:
    return p.status in LIVE_STATUSES or bool(p.external_url)


def _safe_link(u: str | None) -> str | None:
    return u if u and re.match(r"^https://[^\s\"'<>]+$", u) else None


def lesson_material(posts: list[Post], lang: str) -> dict:
    """What the page shows for one lesson, from its published posts: video links per platform and the teaching
    content of the best post (a full lesson in the page's language first)."""
    links = []
    for p in posts:
        u = _safe_link(p.external_url)
        if u:
            fmt = (p.meta or {}).get("course_format") or "short"
            links.append({"url": u, "platform": p.platform, "format": fmt, "lang": (p.meta or {}).get("lang") or "en"})

    def rank(p: Post) -> tuple:
        m = p.meta or {}
        return (m.get("lang") != lang, m.get("course_format") != "lesson", not m.get("lesson_script"))

    best = sorted(posts, key=rank)[0] if posts else None
    script = list(((best.meta or {}).get("lesson_script") or []) if best else [])
    runs = ((best.meta or {}).get("code_runs") or {}) if best else {}
    return {"links": links, "script": script, "runs": runs, "title": best.title if best else None,
            "story": (best.meta or {}).get("story") if best else None}


def _output(live: dict, runs: dict) -> str:
    from app.services.code_runner import _key
    from app.services.media_templates.ide import code_of, norm_lang

    res = runs.get(_key(norm_lang(live.get("language") or "python"), code_of(live), str(live.get("setup") or "")))
    if res:
        return str(res.get("stdout") or res.get("stderr") or "")[:3000]
    return str(live.get("expected_output") or "")[:3000]


CODE_EXT = {"python": "py", "javascript": "js", "typescript": "ts", "sql": "sql", "bash": "sh", "shell": "sh",
            "java": "java", "c": "c", "cpp": "cpp", "go": "go", "r": "r", "html": "html", "css": "css"}
COMMENT = {"py": "#", "sh": "#", "r": "#", "sql": "--", "html": None, "css": None}
FILE_RE = re.compile(r"^lesson-(\d{1,3})\.(py|js|ts|sql|sh|java|c|cpp|go|r|html|css|txt|pdf)$")


def lesson_code(mat: dict) -> tuple[str, str] | None:
    """(file extension, the lesson's code as one file with a comment above each part), or None without code."""
    from app.services.media_templates.ide import code_of

    parts, ext = [], None
    for sc in mat.get("script") or []:
        if isinstance(sc.get("live"), dict):
            lv = sc["live"]
            ext = ext or CODE_EXT.get(str(lv.get("language") or "python").lower(), "txt")
            parts.append((str(sc.get("heading") or ""), code_of(lv)))
        elif isinstance(sc.get("code"), dict) and sc["code"].get("text"):
            parts.append((str(sc.get("heading") or ""), str(sc["code"]["text"])))
    if not parts:
        return None
    ext = ext or "txt"
    mark = COMMENT.get(ext, "//")
    out = []
    for heading, code in parts:
        if heading and mark:
            out.append(f"{mark} {heading}")
        out.append(code.rstrip() + "\n")
    return ext, "\n".join(out)


def _downloads(n: int, mat: dict, base: str | None) -> str:
    if not base:
        return ""
    links = []
    code = lesson_code(mat)
    if code:
        links.append(f"<a href='{e(base)}/lesson-{n}.{code[0]}' download>⬇ Code (lesson-{n}.{code[0]})</a>")
    if mat.get("script"):
        links.append(f"<a href='{e(base)}/lesson-{n}.pdf'>⬇ Notes (PDF)</a>")
    return f"<p class='links'>{' '.join(links)}</p>" if links else ""


def _lesson_html(info: dict, mat: dict | None, ex: dict | None, lang: str, base: str | None = None) -> str:
    from app.services.media_templates.ide import code_of

    n = info["n"]
    tag = {"project": "Project", "capstone": "Capstone"}.get(info.get("kind") or "", "")
    head = (f"<h3 id='lesson-{n}'><span class='n'>{n}</span> {e(info['title'])}"
            + (f" <span class='tag'>{tag}</span>" if tag else "") + "</h3>")
    if mat is None:
        return f"<section class='lesson soon'>{head}<p class='muted'>Coming soon.</p></section>"
    parts = [head, f"<p class='muted'>{e(info.get('summary'))}</p>"]
    dl = _downloads(n, mat, base)
    if dl:
        parts.append(dl)
    if mat["links"]:
        parts.append("<p class='links'>" + " ".join(
            f"<a href='{e(x['url'])}' rel='noopener' target='_blank'>▶ {e(PLATFORM_NAME.get(x['platform'], x['platform'].replace('_', ' ').title()))}"
            f"{' lesson' if x['format'] == 'lesson' else (' short' if x['format'] == 'short' else '')}"
            f"{' (हिंदी)' if x['lang'] == 'hi' else ''}</a>" for x in mat["links"]) + "</p>")
    points, codes, quizzes = [], [], []
    for s in mat["script"]:
        kind = s.get("kind")
        if kind in ("explain", "analogy", "steps", "recap", "diagram", "project") and s.get("bullets"):
            points.append(f"<li><b>{e(s.get('heading'))}</b>: {e('; '.join(s['bullets']))}</li>")
        if isinstance(s.get("live"), dict):
            lv = s["live"]
            out = _output(lv, mat["runs"])
            codes.append(f"<figure><figcaption>{e(s.get('heading'))} · {e(lv.get('language'))}"
                         f"{' · ' + e(lv.get('file')) if lv.get('file') else ''}</figcaption>"
                         f"<pre><code>{e(code_of(lv))}</code></pre>"
                         + (f"<div class='out-label'>Output</div><pre class='out'>{e(out)}</pre>" if out else "")
                         + "</figure>")
        elif isinstance(s.get("code"), dict):
            codes.append(f"<figure><figcaption>{e(s.get('heading'))}</figcaption><pre><code>{e(s['code'].get('text'))}"
                         "</code></pre></figure>")
        q = s.get("quiz")
        if isinstance(q, dict) and q.get("options"):
            label = {"interview": "Interview question", "exam": "Exam-style question"}.get(kind or "", "Quiz")
            opts = "".join(f"<li>{e(o)}</li>" for o in q["options"])
            ans = q["options"][q.get("answer", 0)] if q.get("answer", 0) < len(q["options"]) else ""
            quizzes.append(f"<div class='quiz'><div class='ql'>{label}</div><p>{e(q.get('question'))}</p><ol type='A'>{opts}"
                           f"</ol><details><summary>Show the answer</summary><p><b>{e(ans)}</b>"
                           f"{' — ' + e(q.get('explain')) if q.get('explain') else ''}</p></details></div>")
    if points:
        parts.append("<h4>Notes</h4><ul class='notes'>" + "".join(points[:10]) + "</ul>")
    if codes:
        parts.append("<h4>Code</h4>" + "".join(codes))
    if quizzes:
        parts.append("<h4>Check yourself</h4>" + "".join(quizzes))
    if ex and ex.get("task"):
        sol = ""
        if ex.get("solution") or ex.get("solution_live"):
            sol = "<details><summary>Show the solution</summary>"
            if ex.get("solution"):
                sol += f"<p>{e(ex['solution'])}</p>"
            if isinstance(ex.get("solution_live"), dict):
                sol += f"<pre><code>{e(code_of(ex['solution_live']))}</code></pre>"
            sol += "</details>"
        parts.append(f"<div class='turn'><h4>Your turn</h4><p>{e(ex['task'])}</p>"
                     + (f"<p class='muted'>Hint: {e(ex['hint'])}</p>" if ex.get("hint") else "")
                     + (f"<p class='muted'>Expected: {e(ex['expected'])}</p>" if ex.get("expected") else "")
                     + sol + "</div>")
    return f"<section class='lesson'>{''.join(parts)}</section>"


def render_page(course: Course, org: Organization, by_lesson: dict[int, list[Post]], lang: str,
                challenge_posts: dict[str, dict[str, bool]], base: str | None = None) -> str:
    items = academy.lessons(course)
    story = (course.outline or {}).get("story")
    exercises = (course.settings or {}).get("exercises") or {}
    materials = {n: lesson_material(ps, lang) for n, ps in by_lesson.items() if ps}
    road, body, mod = [], [], None
    for it in items:
        if it["module_no"] != mod:
            if mod is not None:
                road.append("</ol></li>")
            mod = it["module_no"]
            road.append(f"<li><b>Module {mod}: {e(it['module'])}</b><ol>")
            body.append(f"<h2>Module {mod}: {e(it['module'])}</h2>")
        ready = it["n"] in materials
        mark = {"project": " 🛠", "capstone": " 🏆"}.get(it.get("kind") or "", "")
        road.append(f"<li class='{'ready' if ready else 'soon'}'>"
                    + (f"<a href='#lesson-{it['n']}'>{e(it['title'])}</a>" if ready else e(it["title"])) + mark + "</li>")
        per = exercises.get(str(it["n"])) or {}
        ex = per.get(lang) or next(iter(per.values()), None) if per else None
        # a lesson's solution is only revealed once the next lesson is out (it opens with it)
        if ex and (it["n"] + 1) not in materials:
            ex = {k: v for k, v in ex.items() if k not in ("solution", "solution_live")}
        body.append(_lesson_html(it, materials.get(it["n"]), ex, lang, base))
    if mod is not None:
        road.append("</ol></li>")
    chal = []
    for month, ch in sorted(((course.settings or {}).get("challenges") or {}).items(), reverse=True):
        state = challenge_posts.get(month) or {}
        if not state.get("challenge"):
            continue
        rules = "".join(f"<li>{e(r)}</li>" for r in ch.get("rules") or [])
        sol = ""
        if state.get("solution"):
            sol = (f"<details><summary>Show the solution</summary><p>{e(ch.get('solution'))}</p>"
                   + (f"<pre><code>{e(ch.get('solution_code'))}</code></pre>" if ch.get("solution_code") else "")
                   + "</details>")
        chal.append(f"<div class='turn'><h4>{e(month)} · {e(ch.get('title'))}</h4><p>{e(ch.get('task'))}</p>"
                    + (f"<ul>{rules}</ul>" if rules else "") + sol + "</div>")
    langs = course.languages or ["en"]
    switch = ""
    if len(langs) > 1:
        switch = " · ".join(f"<a href='?lang={x}'>{'हिंदी' if x == 'hi' else 'English'}</a>" if x != lang
                            else f"<b>{'हिंदी' if x == 'hi' else 'English'}</b>" for x in langs)
    story_html = ""
    if story:
        story_html = (f"<div class='story'><b>The running example: {e(story.get('name'))}</b><p>{e(str(story.get('business') or '').rstrip('.'))}."
                      + (f" People you'll meet: {e(', '.join(story.get('characters') or []))}." if story.get("characters") else "")
                      + "</p></div>")
    done = len(materials)
    return f"""<!doctype html><html lang='{e(lang)}'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>{e(course.title)} · free course by {e(org.name)}</title>
<meta name='description' content='{e((course.topic or course.title)[:160])}'><style>{CSS}</style></head><body>
<header><div class='wrap'><div class='eyebrow'>Free course · {e(org.name)}</div><h1>{e(course.title)}</h1>
<p>{e(course.topic)}</p><p class='muted'>{e((course.level or '').title())} · {len(items)} lessons · {done} out so far
{(' · ' + switch) if switch else ''}</p></div></header>
<main class='wrap'>{story_html}
<details class='road' open><summary><h2 style='display:inline'>Roadmap</h2></summary><ol class='mods'>{''.join(road)}</ol></details>
{('<h2>Monthly challenges</h2>' + ''.join(chal)) if chal else ''}
{''.join(body)}
</main><footer class='wrap muted'>Made with HRP AI · {e(org.name)}</footer></body></html>"""


CSS = """*{box-sizing:border-box}body{margin:0;font-family:'Inter',system-ui,sans-serif;color:#0f172a;background:#f8fafc;
line-height:1.6}.wrap{max-width:860px;margin:0 auto;padding:0 18px}header{background:linear-gradient(135deg,#1e1b4b,#4338ca);
color:#fff;padding:42px 0 30px}header .muted{color:#c7d2fe}header a{color:#fff}header h1{margin:.2em 0;font-size:2rem}.eyebrow{text-transform:uppercase;
letter-spacing:.08em;font-size:.75rem;opacity:.85}h2{margin-top:2.2em;border-bottom:2px solid #e2e8f0;padding-bottom:.3em}
.muted{color:#64748b}.story{background:#fef3c7;border-left:4px solid #f59e0b;padding:12px 16px;border-radius:8px;margin:22px 0}
.road{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:12px 18px;margin-top:22px}.mods>li{margin:.6em 0}
.mods ol{margin:.3em 0}.soon{color:#94a3b8}.ready a{color:#4338ca}.lesson{background:#fff;border:1px solid #e2e8f0;
border-radius:12px;padding:6px 20px 14px;margin:16px 0}.lesson.soon{opacity:.7}h3 .n{display:inline-block;min-width:2em;
color:#4338ca}.tag{font-size:.7rem;background:#e0e7ff;color:#3730a3;padding:2px 8px;border-radius:99px;vertical-align:middle}
.links a{display:inline-block;margin:0 8px 6px 0;padding:4px 12px;border-radius:99px;background:#eef2ff;color:#3730a3;
text-decoration:none;font-size:.9rem}pre{background:#0f172a;color:#e2e8f0;padding:12px 14px;border-radius:8px;overflow:auto;
font-size:.85rem}pre.out{background:#111827;color:#a7f3d0}.out-label{font-size:.75rem;color:#64748b;margin-top:4px}
figure{margin:12px 0}figcaption{font-size:.85rem;color:#475569}.quiz{border:1px dashed #cbd5e1;border-radius:8px;
padding:8px 14px;margin:10px 0}.ql{font-size:.75rem;text-transform:uppercase;color:#7c3aed}.turn{background:#ecfdf5;
border:1px solid #a7f3d0;border-radius:10px;padding:4px 16px 10px;margin:12px 0}summary{cursor:pointer;color:#4338ca}
footer{padding:30px 18px}"""


async def _find(org_slug: str, course_slug: str) -> Organization | None:
    if not SLUG.match(org_slug or "") or not SLUG.match(course_slug or ""):
        return None
    async with platform_session() as ps:
        org = await ps.scalar(select(Organization).where(Organization.slug == org_slug))
    if org is None or org.status != "active":
        return None
    return org


async def _load(org_slug: str, course_slug: str):
    """(organization, course, its posts) for a public course page, or None."""
    org = await _find(org_slug, course_slug)
    if org is None:
        return None
    async with SessionLocal() as s:
        set_tenant(s, org.id)
        courses = (await s.scalars(select(Course))).all()
        course = next((c for c in courses if (c.settings or {}).get("slug") == course_slug), None)
        if course is None or not academy.public_page_on(course) or not (course.outline or {}).get("modules"):
            return None
        posts = (await s.scalars(select(Post).where(Post.meta["course_id"].as_string() == str(course.id)))).all()
    return org, course, posts


@public.get("/learn/{org_slug}/{course_slug}/{fname}")
async def lesson_file(org_slug: str, course_slug: str, fname: str, request: Request):
    """A published lesson's code as a file (lesson-12.py) or its notes as a PDF (lesson-12.pdf)."""
    from fastapi.responses import Response

    m = FILE_RE.match(fname or "")
    found = await _load(org_slug, course_slug) if m else None
    if found is None:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=SECURITY_HEADERS)
    org, course, posts = found
    n, ext = int(m.group(1)), m.group(2)
    lesson_posts = [p for p in posts if _is_live(p) and not (p.meta or {}).get("challenge_month")
                    and str((p.meta or {}).get("lesson") or "") == str(n)]
    if not lesson_posts:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=SECURITY_HEADERS)
    lang = request.query_params.get("lang")
    if lang not in (course.languages or ["en"]):
        lang = (course.languages or ["en"])[0]
    mat = lesson_material(lesson_posts, lang)
    cache = {**SECURITY_HEADERS, "Cache-Control": "public, max-age=3600"}
    if ext != "pdf":
        code = lesson_code(mat)
        if code is None or code[0] != ext:
            return HTMLResponse(NOT_FOUND, status_code=404, headers=SECURITY_HEADERS)
        return Response(code[1], media_type="text/plain; charset=utf-8",
                        headers={**cache, "Content-Disposition": f'attachment; filename="lesson-{n}.{ext}"'})
    info = next((it for it in academy.lessons(course) if it["n"] == n), {"n": n, "title": mat.get("title") or ""})
    per = ((course.settings or {}).get("exercises") or {}).get(str(n)) or {}
    ex = per.get(lang) or (next(iter(per.values()), None) if per else None)
    if ex:
        ex = {k: v for k, v in ex.items() if k not in ("solution", "solution_live")}  # the solution stays on the page
    body = _lesson_html(info, mat, ex, lang)
    doc = (f"<!doctype html><html lang='{e(lang)}'><head><meta charset='utf-8'><style>{PDF_CSS}</style></head><body>"
           f"<p class='course'>{e(course.title)} · {e(org.name)}</p>{body}</body></html>")
    from app.services.media_render import html_to_pdf

    pdf = await html_to_pdf(doc)
    return Response(pdf, media_type="application/pdf",
                    headers={**cache, "Content-Disposition": f'inline; filename="lesson-{n}.pdf"'})


PDF_CSS = ("body{font-family:'Noto Sans','Noto Sans Devanagari',system-ui,sans-serif;color:#0f172a;margin:0;"
           "font-size:12pt;line-height:1.5}.course{color:#64748b;font-size:10pt}h3{font-size:18pt;margin:4pt 0}"
           "h3 .n{display:inline-block;background:#0ea5e9;color:#fff;border-radius:6px;padding:0 8px;margin-right:6px}"
           "h4{margin:14pt 0 4pt}pre{background:#0f172a;color:#e2e8f0;padding:8pt;border-radius:6px;white-space:pre-wrap;"
           "font-size:9.5pt}pre.out{background:#f1f5f9;color:#0f172a}.muted{color:#64748b}.links{display:none}"
           "details{display:block}details>summary{font-weight:600}.quiz,.turn{border:1px solid #e2e8f0;border-radius:6px;"
           "padding:6pt 8pt;margin:6pt 0}figure{margin:6pt 0}figcaption{font-size:9.5pt;color:#475569}")


@public.get("/learn/{org_slug}/{course_slug}")
async def course_page(org_slug: str, course_slug: str, request: Request):
    found = await _load(org_slug, course_slug)
    if found is None:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=SECURITY_HEADERS)
    org, course, posts = found
    lang = request.query_params.get("lang")
    if lang not in (course.languages or ["en"]):
        lang = (course.languages or ["en"])[0]
    by_lesson: dict[int, list[Post]] = {}
    challenge_posts: dict[str, dict[str, bool]] = {}
    for p in posts:
        m = p.meta or {}
        if not _is_live(p):
            continue
        if m.get("challenge_month"):
            challenge_posts.setdefault(m["challenge_month"], {})["solution" if m.get("challenge_solution") else "challenge"] = True
            continue
        try:
            n = int(m.get("lesson") or 0)
        except (TypeError, ValueError):
            continue
        if n:
            by_lesson.setdefault(n, []).append(p)
    page = render_page(course, org, by_lesson, lang, challenge_posts, base=f"/learn/{org_slug}/{course_slug}")
    return HTMLResponse(page, headers={**SECURITY_HEADERS, "Cache-Control": "public, max-age=300"})
