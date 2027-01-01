"""Academy: free IT courses for people outside IT, posted lesson by lesson.

A course (Python, C, networking, machine learning …) gets an AI-written outline: modules → lessons, from the basics
to advanced. When you click "Make this lesson", it becomes posts on the chosen accounts:
  - "short":    a Short / Reel under 60 s (one idea, an everyday analogy, maybe a few lines of code), post type video;
  - "lesson":   a full 5-10 minute lesson video, 16:9, slides + code + diagrams + 3D, for YouTube (long-form);
  - "carousel": a slide carousel (summary / cheat sheet) for LinkedIn, Instagram, Facebook.
… in every language of the course (English and Hindi), each as its own post. The posts go through the normal
pipeline (writing → checks → media) and land as drafts: Academy is used by hand, nothing is scheduled or published
until you do it from the post.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Course, Post, SocialAccount
from app.services.llm import router as llm_router

log = logging.getLogger("academy")

# ----------------------------------------------------------------------------- catalog
# (id, title, what the course covers) by group: the starting points offered in the app; any topic can be typed too.
CATALOG: dict[str, list[tuple[str, str, str]]] = {
    "Foundations": [
        ("how-computers-work", "How computers work", "bits and bytes, CPU, memory, storage, how a program runs, from switches to apps"),
        ("history-of-programming", "From machine code to Python", "the story of programming: machine code, assembly, Fortran/COBOL, C, object-oriented languages, scripting, modern languages and why each appeared"),
        ("hardware", "Computer hardware", "CPU, GPU, RAM, storage, motherboards, buses, how hardware and software talk"),
        ("operating-systems", "Operating systems", "processes, threads, memory, files, Linux and Windows basics, the command line"),
        ("internet-and-web", "How the internet and the web work", "IP addresses, DNS, HTTP/HTTPS, browsers, servers, what happens when you open a website"),
    ],
    "Programming languages": [
        ("c", "C programming", "C from zero: variables, control flow, functions, arrays, pointers, memory, structs, files"),
        ("cpp", "C++ programming", "C++ from zero: classes, objects, inheritance, templates, STL, memory management, modern C++"),
        ("java", "Java programming", "Java from zero: syntax, OOP, collections, exceptions, streams, JVM, building applications"),
        ("dotnet", "C# and .NET", "C# and .NET from zero: syntax, OOP, LINQ, async, ASP.NET Core web APIs"),
        ("python", "Python programming", "Python from zero: variables, loops, functions, data structures, files, modules, OOP, libraries"),
        ("r", "R for data analysis", "R from zero: vectors, data frames, statistics, plotting, data cleaning"),
        ("go", "Go programming", "Go from zero: syntax, structs, interfaces, goroutines, channels, building services"),
        ("scala", "Scala programming", "Scala from zero: functional and object-oriented programming, collections, Spark basics"),
        ("javascript", "JavaScript and TypeScript", "JavaScript and TypeScript from zero: the browser, DOM, async, Node.js, types"),
        ("sql", "SQL", "SQL from zero: tables, SELECT, filtering, joins, grouping, indexes, transactions"),
    ],
    "Mathematics": [
        ("math-for-programmers", "Mathematics for programmers", "number systems, logic, sets, functions, algebra, discrete maths, big-O"),
        ("probability-statistics", "Probability and statistics", "probability, distributions, mean/variance, Bayes, hypothesis testing, with everyday examples"),
        ("linear-algebra", "Linear algebra for AI", "vectors, matrices, dot products, transformations, eigenvectors, why AI needs them"),
        ("calculus-for-ml", "Calculus for machine learning", "rates of change, derivatives, gradients, gradient descent, intuition first"),
    ],
    "AI and data science": [
        ("ai-basics", "Artificial intelligence for everyone", "what AI is and isn't, history, types of AI, everyday uses, limits and ethics"),
        ("machine-learning", "Machine learning", "supervised and unsupervised learning, regression, classification, trees, evaluation, overfitting"),
        ("deep-learning", "Deep learning", "neurons, neural networks, training, CNNs, RNNs, transformers, intuition first"),
        ("generative-ai", "Generative AI", "how large language models and image generators work, prompting, tokens, embeddings, limits"),
        ("llm-apps-rag", "Building with LLMs and RAG", "APIs, prompts, embeddings, vector databases, retrieval-augmented generation, evaluation"),
        ("ai-agents", "AI agents", "what agents are, tools, planning, memory, multi-agent systems, building and testing agents safely"),
        ("data-science", "Data science", "the data science workflow: questions, data, cleaning, analysis, visualisation, storytelling"),
    ],
    "Backend and APIs": [
        ("backend", "Backend development", "servers, requests, databases, authentication, caching, queues, deploying a backend"),
        ("apis", "APIs: SOAP, REST, GraphQL, gRPC", "what an API is, SOAP and XML, REST and JSON, GraphQL, gRPC, versioning, security"),
        ("microservices", "Microservices and system design", "monoliths vs microservices, scaling, load balancing, messaging, reliability"),
        ("security", "Cybersecurity basics", "passwords, encryption, HTTPS, common attacks, safe coding, staying safe online"),
    ],
    "Infrastructure": [
        ("networking", "Computer networking", "LAN/WAN, OSI and TCP/IP models, IP, routing, TCP/UDP, DNS, Wi-Fi, firewalls"),
        ("cloud", "Cloud computing", "what the cloud is, AWS/Azure/GCP basics, compute, storage, serverless, cost"),
        ("devops", "DevOps, Docker and Kubernetes", "version control, CI/CD, containers, Docker, Kubernetes, monitoring"),
        ("git", "Git and GitHub", "version control from zero: commits, branches, merging, pull requests, teamwork"),
    ],
    "Data": [
        ("databases", "Databases", "what a database is, relational vs NoSQL, modelling, SQL, indexes, transactions, backups"),
        ("big-data", "Big data", "what makes data big, Hadoop, Spark, data lakes, warehouses, streaming"),
        ("data-engineering", "Data engineering", "pipelines, ETL/ELT, orchestration, data quality, modern data stack"),
    ],
}
CATALOG_BY_ID = {cid: (group, title, scope) for group, items in CATALOG.items() for cid, title, scope in items}

LANGS = {
    "en": {"name": "English", "voice": "en-US-AndrewMultilingualNeural",
           "rule": "Write in simple, warm English: short sentences, everyday words, no jargon without explaining it."},
    "hi": {"name": "Hindi", "voice": "hi-IN-SwaraNeural",
           "rule": ("Write in simple, everyday spoken Hindi in Devanagari script, the way a friendly teacher in India talks. "
                    "Keep technical terms in English and in Latin letters (for example variable, function, loop, API, "
                    "database, server), and explain them in Hindi. Code, hashtags and the title's course name stay in English.")},
}
FORMATS = {
    "short": {"label": "Shorts / Reels", "post_type": "video"},
    "lesson": {"label": "Full lesson video", "post_type": "video"},
    "carousel": {"label": "Carousel", "post_type": "carousel"},
}
LESSON_SCENES = (10, 24)


class AcademyError(Exception):
    pass


def format_platforms(fmt: str) -> set[str] | None:
    """Platforms a format can go to (None: any that supports its post type)."""
    return {"youtube"} if fmt == "lesson" else None


def account_fits(fmt: str, platform: str) -> bool:
    from app.services.platforms import supported_types

    allowed = format_platforms(fmt)
    if allowed is not None and platform not in allowed:
        return False
    return FORMATS[fmt]["post_type"] in supported_types(platform)


# ----------------------------------------------------------------------------- outline
LESSON_KINDS = ("lesson", "project", "capstone")


def lessons(course: Course) -> list[dict]:
    """Flat list: [{"n", "module_no", "module", "title", "summary", "kind", "module_end"}]."""
    out, n = [], 0
    for mi, m in enumerate((course.outline or {}).get("modules") or [], 1):
        items = m.get("lessons") or []
        for li, les in enumerate(items):
            n += 1
            out.append({"n": n, "module_no": mi, "module": m.get("title") or f"Module {mi}",
                        "title": les.get("title") or f"Lesson {n}", "summary": les.get("summary") or "",
                        "kind": les.get("kind") if les.get("kind") in LESSON_KINDS else "lesson",
                        "module_end": li == len(items) - 1})
    return out


def lesson(course: Course, n: int) -> dict | None:
    items = lessons(course)
    return items[n - 1] if 1 <= n <= len(items) else None


def clean_outline(raw) -> dict:
    """Validate an outline (from the AI or an edit): modules with titled lessons."""
    if isinstance(raw, dict) and "outline" in raw and isinstance(raw["outline"], dict):
        raw = raw["outline"]
    mods = raw.get("modules") if isinstance(raw, dict) else raw
    out = []
    for m in mods or []:
        if not isinstance(m, dict):
            continue
        les = []
        for x in m.get("lessons") or []:
            if isinstance(x, str):
                x = {"title": x}
            if isinstance(x, dict) and str(x.get("title") or "").strip():
                item = {"title": str(x["title"]).strip()[:160], "summary": str(x.get("summary") or "").strip()[:400]}
                if x.get("kind") in ("project", "capstone"):
                    item["kind"] = x["kind"]
                les.append(item)
        if les and str(m.get("title") or "").strip():
            out.append({"title": str(m["title"]).strip()[:160], "lessons": les[:20]})
    result: dict = {"modules": out[:25]}
    story = clean_story((raw.get("story") if isinstance(raw, dict) else None))
    if story:
        result["story"] = story
    return result


def clean_story(v) -> dict | None:
    """The course's running example: one fictional Indian business every lesson, exercise and project uses."""
    if not isinstance(v, dict) or not str(v.get("name") or "").strip():
        return None
    return {"name": str(v["name"]).strip()[:80], "business": str(v.get("business") or "").strip()[:300],
            "characters": [str(c).strip()[:80] for c in (v.get("characters") or []) if str(c).strip()][:4],
            "data": str(v.get("data") or "").strip()[:300]}


STORY_SHAPE = ('"story": {"name": "<a fictional Indian business, e.g. Chai Point Express or Sharma Clinic>", '
               '"business": "<what it does and the problem the course helps it solve, one sentence>", '
               '"characters": ["<2-3 people with roles, e.g. Asha (owner)>"], '
               '"data": "<the kind of data or systems it has that lessons can use>"}')


def story_text(story: dict | None) -> str:
    if not story:
        return ""
    people = ", ".join(story.get("characters") or [])
    return (f"Running example for the whole course: {story['name']} — {story.get('business') or ''}"
            + (f" People: {people}." if people else "") + (f" Its data / systems: {story['data']}." if story.get("data") else "")
            + " Use it in examples, live code data, exercises and projects so every lesson builds on the last; "
              "a fictional company, never a real one.")


async def ensure_story(session: AsyncSession, course: Course) -> dict | None:
    """Courses planned before running stories existed get one (one short AI call), saved on the outline."""
    if (course.outline or {}).get("story"):
        return course.outline["story"]
    if not (course.outline or {}).get("modules"):
        return None
    prompt = (f"A free video course: \"{course.title}\" ({course.topic or course.title}). Invent one fictional Indian "
              "business to use as the running example in every lesson, exercise and project of this course. "
              "Reply with JSON: {" + STORY_SHAPE + "}")
    try:
        raw = await llm_router.complete_json(session, "plan", prompt, system="You are a curriculum designer. JSON only.",
                                             temperature=0.6, max_tokens=600)
    except Exception as e:  # noqa: BLE001
        log.info("couldn't invent a running example: %s", e)
        return None
    story = clean_story(raw.get("story") if isinstance(raw, dict) and "story" in raw else raw)
    if story:
        course.outline = {**(course.outline or {}), "story": story}
    return story


async def generate_outline(session: AsyncSession, course: Course) -> dict:
    """A complete course outline, from the very basics to advanced, as modules → lessons."""
    prompt = (
        f"Design a complete free video course: \"{course.title}\".\n"
        f"What it covers: {course.topic or course.title}.\n"
        f"Audience: {course.audience or 'people with no IT background (students, working adults, career changers)'}; "
        f"start level: {course.level}.\n"
        "Go from absolute zero to advanced, in a logical order where each lesson builds on the previous one. "
        "Each lesson teaches ONE idea that fits a 5-10 minute video. Include, where it fits the subject, a short history "
        "or 'why this exists' lesson, hands-on lessons, common mistakes and a final recap.\n"
        "Invent one fictional Indian business as the running example for the whole course (the story). Where the "
        "subject is hands-on, end each module with a 'project' lesson that builds a real piece of that business's "
        "solution with what the module taught, and end the course with a 'capstone' (2 to 4 lessons) that builds, "
        "tests and (where it fits) deploys the complete project, something a learner can put on a resume. For "
        "certification courses, follow the official exam's skill areas in order and make the last module exam "
        "practice.\n"
        "Size: 6 to 14 modules, 4 to 10 lessons each (about 40 to 90 lessons in all).\n"
        'Return JSON: {' + STORY_SHAPE + ', "modules": [{"title": "<module title>", "lessons": [{"title": "<lesson '
        'title, under 70 characters>", "summary": "<one sentence: what the learner understands after it>", '
        '"kind": "<lesson | project | capstone>"}]}]}'
    )
    raw = await llm_router.complete_json(session, "plan", prompt,
                                         system="You are an expert teacher and curriculum designer. Reply with JSON only.",
                                         temperature=0.4, max_tokens=8000)
    outline = clean_outline(raw)
    if sum(len(m["lessons"]) for m in outline["modules"]) < 5:
        raise AcademyError("The AI model returned an outline that's too short. Try again, or use a stronger model.")
    return outline


# ----------------------------------------------------------------------------- making a lesson
# Posts of a lesson that haven't gone out yet. Making the lesson again replaces them, so a lesson never goes out twice.
NOT_OUT = ("planned", "generating", "draft", "in_review", "approved", "scheduled", "failed", "rejected", "missed")


def auto_publish_on(course: Course) -> bool:
    """The course's "Publish automatically" switch: lesson posts go out on their own once written and checked."""
    return bool((course.settings or {}).get("auto_publish"))


def group_key(post: Post) -> tuple[str, str | None, str, str | None]:
    """One lesson post 'slot': lesson × format × account × language."""
    m = post.meta or {}
    return (str(m.get("lesson")), m.get("course_format"), str(post.social_account_id), m.get("lang"))


async def course_posts(session: AsyncSession, course: Course, n: int | None = None) -> list[Post]:
    rows = (await session.scalars(select(Post).where(Post.meta["course_id"].as_string() == str(course.id)))).all()
    return [p for p in rows if n is None or str((p.meta or {}).get("lesson")) == str(n)]


def retire(session: AsyncSession, posts: list[Post], why: str) -> int:
    """Set aside lesson posts that haven't gone out (their queued writing then stops by itself)."""
    from app.services.content import add_activity

    k = 0
    for p in posts:
        if p.status in NOT_OUT:
            p.status, p.scheduled_at, p.approval_deadline = "skipped", None, None
            add_activity(session, p, "skipped", why)
            k += 1
    return k


async def finish_course(session: AsyncSession, course: Course, user=None) -> dict:
    """Finish everything made for the course and let it publish on its own, once per lesson slot:
    - a slot that already went out keeps nothing else (no duplicate videos);
    - otherwise the best version is kept (ready with its video > being written > newest) and the rest set aside;
    - ready drafts are approved, spaced out per account in lesson order;
    - posts being written publish when ready; writing that stopped (no task left) is started again;
    - failed ones are written again.
    Turns on the course's "Publish automatically" switch for lessons made later."""
    from collections import defaultdict

    from app.models import Job
    from app.services import content_actions
    from app.services.content import now_utc
    from app.services.jobs import enqueue

    posts = await course_posts(session, course)
    live = set((await session.scalars(select(Job.dedupe_key).where(
        Job.kind == "post.generate", Job.status.in_(["queued", "running"])))).all())
    groups: dict[tuple, list[Post]] = defaultdict(list)
    for p in posts:
        groups[group_key(p)].append(p)
    out = {"duplicates_removed": 0, "approved": 0, "writing": 0, "restarted": 0, "already_scheduled": 0, "failed": []}
    now = now_utc()
    next_slot: dict[str, datetime] = {}

    def lesson_no(k: tuple) -> int:
        return int(k[0]) if str(k[0]).isdigit() else 10 ** 6

    for key in sorted(groups, key=lambda k: (lesson_no(k), k[1] or "", k[3] or "")):
        g = [p for p in groups[key] if p.status != "skipped"]
        if not g:
            continue
        if any(p.status in ("published", "publishing") for p in g):
            out["duplicates_removed"] += retire(session, g, "This lesson already went out on this account")
            continue

        def rank(p: Post) -> tuple:
            ready = p.status in ("draft", "in_review", "approved", "scheduled") and bool(p.media_ids or p.text)
            return (ready, p.status in ("planned", "generating"), p.created_at or now)

        keep = max(g, key=rank)
        out["duplicates_removed"] += retire(session, [p for p in g if p is not keep],
                                            "A better version of this lesson post is kept")
        keep.mode = "full_auto"
        keep.meta = {**(keep.meta or {}), "publish_when_ready": True}
        if keep.status in ("scheduled", "approved"):
            out["already_scheduled"] += 1
        elif keep.status in ("draft", "in_review"):
            acc = str(keep.social_account_id)
            at = max(next_slot.get(acc, now + timedelta(minutes=15)), now + timedelta(minutes=15))
            next_slot[acc] = at + FINISH_GAP
            try:
                await content_actions.approve_by_id(session, keep.id, user, "app", scheduled_at=at)
                out["approved"] += 1
            except ValueError as e:
                out["failed"].append(f"Lesson {key[0]}: {e}")
        elif keep.status in ("planned", "generating"):
            if f"gen:{keep.id}" in live:
                out["writing"] += 1
            else:
                keep.status, keep.error = "planned", None
                await enqueue(session, "post.generate", keep.organization_id, {"post_id": str(keep.id)},
                              dedupe_key=f"gen:{keep.id}")
                out["restarted"] += 1
        else:  # failed, rejected, missed
            try:
                await content_actions.regenerate_by_id(session, keep.id, user, "app",
                                                       note="The earlier attempt couldn't be finished. Write it fresh.")
                keep.mode = "full_auto"
                out["restarted"] += 1
            except ValueError as e:
                out["failed"].append(f"Lesson {key[0]}: {e}")
    course.settings = {**(course.settings or {}), "auto_publish": True}
    return out


FINISH_GAP = timedelta(minutes=30)  # finished lesson videos on one account go out this far apart
async def make_lesson(session: AsyncSession, course: Course, n: int, *, formats: list[str] | None = None,
                      languages: list[str] | None = None, account_ids: dict | None = None,
                      new_version: bool = False) -> list[Post]:
    """Create lesson n's posts as drafts (one per format × account × language) and queue their writing. Nothing is
    scheduled or published: each post lands in Posts as a draft for review. Formats / languages / accounts default to
    the course's own choices."""
    from app.services.jobs import enqueue

    all_lessons = lessons(course)
    info = all_lessons[n - 1] if 1 <= n <= len(all_lessons) else None
    if info is None:
        raise AcademyError(f"This course has no lesson {n}.")
    fmts = [f for f in (formats if formats is not None else [k for k, on in (course.formats or {}).items() if on])
            if f in FORMATS]
    langs = [x for x in (languages if languages is not None else (course.languages or ["en"])) if x in LANGS]
    chosen = account_ids if account_ids is not None else (course.account_ids or {})
    if not fmts or not langs:
        raise AcademyError("Choose at least one format and one language.")
    accounts = {a.id: a for a in (await session.scalars(select(SocialAccount))).all()}
    created: list[Post] = []
    skipped: list[str] = []
    auto = auto_publish_on(course)
    older = await course_posts(session, course, n)
    for fmt in fmts:
        ids = chosen.get(fmt) or []
        if not ids:
            skipped.append(f"{FORMATS[fmt]['label']}: no account chosen")
        for aid in ids:
            try:
                acc = accounts.get(uuid.UUID(str(aid)))
            except ValueError:
                acc = None
            if acc is None:
                continue
            if not account_fits(fmt, acc.platform):
                skipped.append(f"{FORMATS[fmt]['label']} can't go to {acc.platform}")
                continue
            for lang in langs:
                key = (str(info["n"]), fmt, str(acc.id), lang)
                if not new_version:  # already out with its sound and picture in order: not made again
                    from app.services import duplicates

                    fine = None
                    for p in older:
                        if p.status == "published" and group_key(p) == key and await duplicates.is_fine(session, p):
                            fine = p
                            break
                    if fine is not None:
                        for p in older:
                            if group_key(p) == key and p.status not in ("published", "skipped", "removed"):
                                await duplicates.skip_as_duplicate(session, p, fine)
                        skipped.append(f"{FORMATS[fmt]['label']} ({LANGS[lang].get('name', lang)}) on {acc.name}: already published")
                        continue
                retire(session, [p for p in older if group_key(p) == key], "Replaced by a newer version of this lesson")
                post = Post(
                    id=uuid.uuid4(), organization_id=course.organization_id, social_account_id=acc.id,
                    platform=acc.platform, status="planned", mode="full_auto" if auto else "manual", scheduled_at=None,
                    post_type=FORMATS[fmt]["post_type"], topic=info["title"], hashtags=[], media_ids=[], qa={},
                    meta={"course_id": str(course.id), "course_title": course.title, "lesson": info["n"],
                          "lessons_total": len(all_lessons), "module": info["module"], "lesson_summary": info["summary"], "course_topic": course.topic or "",
                          "lang": lang, "course_format": fmt, "post_type_fixed": True, "voice": LANGS[lang]["voice"],
                          "three_d": True, "next_title": all_lessons[n]["title"] if n < len(all_lessons) else None,
                          "prev_title": all_lessons[n - 2]["title"] if n > 1 else None,
                          "lesson_kind": info.get("kind") or "lesson", "module_end": bool(info.get("module_end")),
                          **({"publish_when_ready": True} if auto else {})},
                )
                session.add(post)
                await session.flush()
                await enqueue(session, "post.generate", course.organization_id, {"post_id": str(post.id)},
                              dedupe_key=f"gen:{post.id}")
                created.append(post)
    if not created:
        if skipped and all(x.endswith("already published") for x in skipped):
            raise AcademyError("This lesson is already published in every format and language, with its sound and "
                               "picture in order: nothing was made again.")
        raise AcademyError("Nothing to make: " + ("; ".join(dict.fromkeys(skipped)) or "choose accounts for the formats") + ".")
    made = dict((course.settings or {}).get("made") or {})
    made[str(n)] = datetime.now(UTC).isoformat(timespec="seconds")
    course.settings = {**(course.settings or {}), "made": made}
    course.next_lesson = max(course.next_lesson or 1, n + 1)
    if course.status == "draft":
        course.status = "active"
    if course.next_lesson > len(all_lessons):
        course.status = "done"
    return created


# ----------------------------------------------------------------------------- writing
def is_course_post(post: Post) -> bool:
    return bool((post.meta or {}).get("course_id"))


def _hashtag(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s.title())[:30]


SPOKEN_STYLE = (
    "Voice-overs: write them to be spoken with feeling, like a real person: vary the energy with what you say (an "
    "exclamation for a win or a surprise, a real question to the viewer, a calm line for an explanation, a firm one for a "
    'warning), use short interjections where natural ("Wow!", "अरे वाह!", "Hmm,"), and punctuate for how it should '
    "sound: the voice follows your ! ? and full stops.")

EXERCISE_SHAPE = (
    '"exercise": {"task": "<the Your turn task, one or two sentences, using the running example>", '
    '"hint": "<one short hint>", "expected": "<what a correct answer prints or looks like, short>", '
    '"solution": "<the model answer explained in 2-4 sentences>", '
    '"solution_live": <optional, for coding topics: the typed solution and its run, the same shape as "live" above>}'
)


def lesson_extras(m: dict, fmt: str) -> list[str]:
    """Teaching extras every lesson gets: practice, projects, the interview / exam corner at module ends."""
    out: list[str] = [SPOKEN_STYLE] if fmt != "carousel" else []
    kind = m.get("lesson_kind") or "lesson"
    cert = bool(re.search(r"certif|exam|associate|practitioner|AZ-|AWS|GCP|DP-\d|AI-\d", f"{m.get('course_title')} "
                          f"{m.get('course_topic') or ''}", re.I))
    if fmt == "lesson":
        out.append("Where a physical thing helps the learner picture it (hardware, a device, a machine, an instrument, "
                   "a product, a part of the body or of nature), you may add ONE slide of kind 'model3d': heading, 2 to 4 "
                   "bullets naming its parts or what to notice, and \"object\" (what to show, in a few plain words, e.g. "
                   "\"a server rack\", \"a Raspberry Pi board\"). It is shown as a 3D model turning while you explain "
                   "it. Never for abstract ideas, code or people.")
        out.append("Before the outro add a slide of kind 'practice' (heading 'Your turn', bullets: the task, a hint, "
                   "the expected result) and fill \"exercise\" with the same task plus its model solution. The "
                   "solution is shown at the start of the next lesson, so do not reveal it in this one.")
        if kind == "project":
            out.append("This is a PROJECT lesson: build one real, working piece of the running example's solution "
                       "step by step with what this module taught (kind 'project' slides and live code), test it, "
                       "and end with what the learner should push to GitHub / add to their portfolio.")
        elif kind == "capstone":
            out.append("This is part of the CAPSTONE: build, test and, where it fits the subject, deploy the complete "
                       "project for the running example. Show the folder structure, the key code with real runs, "
                       "how to check it works and what to put in a resume line. Treat it as production work.")
        if m.get("module_end"):
            if cert:
                out.append("This is the module's last lesson: before the recap add an 'Exam corner': 2 or 3 slides of "
                           "kind 'exam', each a quiz in the style of the official exam (a scenario, four options, "
                           "the answer and why the tempting option is wrong). Never copy real exam questions.")
            else:
                out.append("This is the module's last lesson: before the recap add an 'Interview corner': 2 or 3 slides "
                           "of kind 'interview', each a quiz with a real interview question on this module (a "
                           "scenario, four options, the answer and a one-line model answer in explain).")
    else:
        out.append("End with a one-line 'Your turn' task the viewer can try (in the caption, and as the last scene "
                   "for videos); the answer comes in the next post.")
    if m.get("solution"):
        out.append(f"The previous lesson's 'Your turn' task was: {m['solution'].get('task')}. Its solution is "
                   "shown automatically right after the title slide; mention it in one line in the caption.")
    return out


def system_prompt(post: Post, platform_label: str, max_chars: int, max_tags: int, title_chars: int | None) -> str:
    m = post.meta or {}
    lang = LANGS.get(m.get("lang") or "en", LANGS["en"])
    fmt = m.get("course_format") or "short"
    n, total = int(m.get("lesson") or 1), int(m.get("lessons_total") or 1)
    course = m.get("course_title") or "IT course"
    parts = [
        ("You are a friendly, patient teacher running a free IT course on social media for people who have never "
        "studied IT. Explain like to a curious 14-year-old: one idea at a time, everyday Indian examples (a chai "
        "stall, cricket, train tickets, UPI payments, a kitchen recipe), no unexplained jargon. Be technically "
        "correct: if something is simplified, say so; never invent version numbers, statistics or quotes. "
         "Write plain text, no markdown."),
        lang["rule"],
        (f"Course: {course}. This is lesson {n} of {total} (module: {m.get('module') or ''}). "
         f"Lesson: {post.topic}. Goal: {m.get('lesson_summary') or ''}"),
        (f"Platform: {platform_label}. The caption plus hashtags must fit in {max_chars} characters; at most "
        f"{max_tags} hashtags; include #{_hashtag(course)} and #LearnWithHRPAI when hashtags are allowed. "
        "End the caption with a line like 'Free course by HRP AI. Follow for the next lesson.' (in the post's language)."),
    ]
    if m.get("prev_title"):
        parts.append(f"Previous lesson (link back in one line): {m['prev_title']}")
    if m.get("story"):
        parts.append(story_text(m["story"]))
    parts.extend(lesson_extras(m, fmt))
    shape = ['"text": "<caption: what this lesson teaches and why it matters, then the follow line>"',
             '"hashtags": ["NoHashSign", ...]']
    if title_chars:
        shape.insert(0, f'"title": "<under {title_chars} characters, e.g. \'{course} #{n}: <lesson in a few words>\'>"')
    if fmt == "short":
        shape.append(
            '"video_script": [{"caption": "<on-screen text, max 8 words>", "voiceover": "<spoken, 1-3 short sentences>", '
            '"query": "<2-4 words for the background visual: objects, screens, technology, never people>", '
            + LIVE_SHAPE + ' (optional: for a coding example, at most 3 short typed steps and a run; its steps\' "say" '
            'replace the voiceover)}] '
            "(5 to 8 scenes, under 55 seconds of speech: a hook question, the idea with an analogy, a tiny live example "
            "for coding topics, a one-line recap, 'follow for part " + str(n + 1) + "')")
        parts.append(LIVE_RULES)
    elif fmt == "lesson":
        shape.append(
            '"lesson_script": [{"kind": "<title | explain | analogy | live | diagram | steps | quiz | recap | outro>", '
            '"heading": "<slide heading, max 8 words>", "bullets": ["<max 4 points, max 8 words each>"], '
            + LIVE_SHAPE + ' (for kind live; the steps\' "say" are the voiceover), '
            '"diagram": {"nodes": ["<2-6 short labels in order>"], "flow": "<row | cycle>"}, '
            '"quiz": {"question": "...", "options": ["...", "...", "...", "..."], "answer": <0-3>, '
            '"explain": "<why the answer is right and the most tempting wrong one is wrong, max 30 words>"}, '
            '"voiceover": "<what the teacher says on this slide: 40 to 90 words, natural and warm>"}] '
            f"({LESSON_SCENES[0]} to {LESSON_SCENES[1]} slides, 5 to 9 minutes of speech in all: start with a title "
            "slide and why it matters, explain step by step with analogies, show code or a diagram where it helps, "
            "add a short quiz, recap, a 'practice' slide, and an outro that names the next lesson). Only include the "
            "fields a slide uses.")
        shape.append(EXERCISE_SHAPE)
        parts.append(LIVE_RULES)
    else:
        shape.append('"slides": [{"heading": "<max 8 words>", "body": "<max 30 words; a code line is fine>"}] '
                     "(6 to 9 slides: title, the idea, an analogy, an example, common mistake, recap, next lesson)")
    shape.append('"image_brief": "<the visual for the cover: technology or objects, no people>"')
    parts.append("Reply with ONLY a JSON object: {" + ", ".join(shape) + "}")
    return "\n\n".join(parts)


def _code(v) -> dict | None:
    if isinstance(v, dict) and str(v.get("text") or "").strip():
        return {"language": str(v.get("language") or "text")[:20].lower(), "text": str(v["text"]).rstrip()[:1200]}
    return None


def clean_live(v) -> dict | None:
    """A live-coding block: code typed step by step in an IDE, explained, run (see media_templates/ide.py)."""
    from app.services.media_templates.ide import IDES, default_ide, norm_lang

    if not isinstance(v, dict) or not isinstance(v.get("steps"), list):
        return None
    steps = []
    for s in v["steps"][:12]:
        if not isinstance(s, dict):
            continue
        st: dict = {"say": str(s.get("say") or "").strip()[:320]}
        if s.get("type"):
            t = str(s["type"]).replace("\r", "")[:1500]
            st["type"] = t if t.endswith("\n") else t + "\n"
        hl = [int(x) for x in (s.get("highlight") or []) if str(x).strip().isdigit()][:6]
        if hl:
            st["highlight"] = hl
            st["note"] = str(s.get("note") or "").strip()[:140]
        if s.get("run"):
            st["run"] = True
        if st["say"] or len(st) > 1:
            steps.append(st)
    if not any(s.get("type") for s in steps):
        return None
    language = norm_lang(str(v.get("language") or "python"))
    ide = str(v.get("ide") or "").lower()
    return {"language": language, "ide": ide if ide in IDES else default_ide(language),
            "file": str(v.get("file") or "").strip()[:40], "setup": str(v.get("setup") or "")[:1500], "steps": steps,
            "command": str(v.get("command") or "")[:160],
            "expected_output": str(v.get("expected_output") or "")[:2000], "expect_error": bool(v.get("expect_error"))}


LIVE_SHAPE = ('"live": {"language": "<python | javascript | java | c | cpp | csharp | sql | pyspark | excel | vba | r | go>", '
              '"ide": "<vscode | jupyter | databricks | excel | vba>", "file": "<file name, e.g. chai_bill.py>", '
              '"setup": "<excel / vba only: cells filled before, one per line like A1: Month>", '
              '"steps": [{"say": "<what the teacher says during this step, 1-2 sentences>", "type": "<code typed now, '
              'a few lines>"}, {"say": "...", "highlight": [<line numbers>], "note": "<the key idea, max 12 words>"}, '
              '{"say": "<e.g. Let\'s run it>", "run": true}], "command": "<for files and CLIs: the command shown in the '
              'terminal, e.g. docker build -t shop . or terraform plan>", "expected_output": "<exactly what it prints>", '
              '"expect_error": <true only for a mistake shown on purpose>}')
LIVE_RULES = (
    "Live coding: for programming, data, database, Excel, cloud and AI lessons, show every code example as a 'live' "
    "block, never as a static picture of code. Teach like an expert who loves the subject: build the program step by "
    "step (each 'type' adds a few lines), say WHY each line is there, point at the important line with a highlight "
    "and a short note, run it, then read the output aloud and connect it to the idea. Once per lesson show a common "
    "mistake on purpose (expect_error true), read the error message calmly and fix it in the next block. The code "
    "must be real and complete as typed (it is actually run): no input(), no internet, no files it didn't create, "
    "print the results. Excel: language excel, steps type cells like 'B5: =SUM(B2:B4)'. VBA: language vba with a "
    "Sub Main() that writes its results into the sheet. Databricks or Spark: language pyspark, ide databricks (a "
    "Spark session called spark already exists). Data science: jupyter, and show charts with plt.show(). "
    "AI, GenAI, RAG and agent lessons call a real model on the teacher's machine, never a hard-coded key: "
    "from openai import OpenAI; client = OpenAI(base_url=os.environ['LESSON_LLM_BASE_URL'], "
    "api_key=os.environ['LESSON_LLM_API_KEY']); model=os.environ['LESSON_LLM_MODEL'] (and say why keys live in "
    "environment variables). Embeddings: sentence-transformers 'all-MiniLM-L6-v2'; vector store: chromadb in memory; "
    "ML: scikit-learn with its built-in datasets (load_iris, load_diabetes…), no downloads. "
    "Files and commands that can't be run safely here are shown, not run: Dockerfile, YAML (Kubernetes, GitHub "
    "Actions, Ansible), Terraform, Bicep, PowerShell, bash, kubectl and the aws / az / gcloud CLIs. Use language "
    "dockerfile | yaml | terraform | githubactions | kubectl | awscli | azcli | gcloud | bash | powershell, put the "
    "command in 'command' and realistic output in 'expected_output' (use clearly fake ids, accounts and IPs such "
    "as 123456789012, 10.0.0.5, example.com). Security lessons teach defence and good practice: tools only against "
    "your own lab or test sites made for it, always say that testing systems without written permission is "
    "illegal, never teach attacking real targets. Certification courses (AWS, Azure, Google Cloud, Anthropic, "
    "OpenAI and others): map each lesson to the exam's skills, add an 'exam tip' slide, compare look-alike services "
    "in a diagram or steps slide, and end with 2 scenario quiz questions in the exam's style, each with 'explain'; "
    "never claim a question is from the real exam. Keep it "
    "joyful: a relatable Indian example, a little surprise or 'aha' in the output, and praise the learner.")


def clean_lesson_script(raw) -> list[dict]:
    out = []
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        vo = str(s.get("voiceover") or "").strip()
        head = str(s.get("heading") or "").strip()
        if not vo and not head:
            continue
        item: dict = {"kind": str(s.get("kind") or "explain").lower()[:12], "heading": head[:120], "voiceover": vo[:1200],
                      "bullets": [str(b).strip()[:90] for b in (s.get("bullets") or []) if str(b).strip()][:5]}
        if c := _code(s.get("code")):
            item["code"] = c
        if item["kind"] == "model3d":  # a physical thing shown spinning in 3D (TripoSR on your computer)
            obj = " ".join(str(s.get("object") or head).split())[:120]
            if obj:
                item["object"] = obj
            else:
                item["kind"] = "explain"
        if lv := clean_live(s.get("live")):
            item["kind"], item["live"] = "live", lv
            item["voiceover"] = " ".join(x["say"] for x in lv["steps"] if x.get("say"))[:2000] or vo[:1200]
            item.pop("code", None)
        d = s.get("diagram")
        if isinstance(d, dict) and isinstance(d.get("nodes"), list):
            nodes = [str(x).strip()[:30] for x in d["nodes"] if str(x).strip()][:6]
            if len(nodes) >= 2:
                item["diagram"] = {"nodes": nodes, "flow": "cycle" if d.get("flow") == "cycle" else "row"}
        q = s.get("quiz")
        if isinstance(q, dict) and q.get("question") and isinstance(q.get("options"), list):
            opts = [str(o).strip()[:80] for o in q["options"] if str(o).strip()][:4]
            if len(opts) >= 2:
                try:
                    ans = max(0, min(len(opts) - 1, int(q.get("answer") or 0)))
                except (TypeError, ValueError):
                    ans = 0
                item["quiz"] = {"question": str(q["question"])[:220], "options": opts, "answer": ans,
                                "explain": str(q.get("explain") or "").strip()[:220]}
        out.append(item)
    return out[:30]


async def fix_caption(session: AsyncSession, post: Post, previous: dict, issues: list[str]) -> dict:
    """Fix only the caption / title / hashtags of a course draft (the scenes and slides stay as they are)."""
    from app.services.content import full_caption, normalize_draft, platform_of

    p = platform_of(post.platform)
    lang = LANGS.get((post.meta or {}).get("lang") or "en", LANGS["en"])
    prompt = ("Rewrite this lesson post's caption to fix these problems:\n- " + "\n- ".join(issues) +
              f"\n\nLimits: caption plus hashtags within {p.max_chars} characters, at most {p.max_hashtags} hashtags" +
              (f", title under {p.title_chars} characters" if p.title_chars else "") + f". {lang['rule']}\n\n"
              f"Title: {previous.get('title') or ''}\nCaption:\n{full_caption(previous.get('text'), previous.get('hashtags'))}\n\n"
              'Return JSON: {"title": "...", "text": "...", "hashtags": ["..."]}')
    raw = await llm_router.complete_json(session, "write", prompt, system="You edit social media captions. JSON only.",
                                         temperature=0.4, max_tokens=1500)
    fixed = normalize_draft(raw, post.platform, "text")
    return {**previous, "text": fixed["text"], "hashtags": fixed["hashtags"], "title": fixed.get("title") or previous.get("title")}


async def write_draft(session: AsyncSession, post: Post, *, fix_issues: list[str] | None = None,
                      previous: dict | None = None) -> dict:
    """The writer for course posts: teaching style, the lesson's language and format. Returns a normalised draft
    (text, hashtags, title, video_script/slides) plus lesson_script for full lessons."""
    from app.services.content import normalize_draft, platform_of

    if fix_issues and previous:
        return await fix_caption(session, post, previous, fix_issues)
    p = platform_of(post.platform)
    course = await _course_of(session, post)
    if course is not None:
        await _attach_course_context(session, course, post)
    m = post.meta or {}
    fmt = m.get("course_format") or "short"
    system = system_prompt(post, "YouTube (long-form video)" if fmt == "lesson" else p.label, p.max_chars,
                           p.max_hashtags, p.title_chars)
    user = f"Write lesson {m.get('lesson')}: {post.topic}."
    from app.services.content import what_worked

    worked = await what_worked(session, post)
    if worked:
        user += "\n\n" + worked
    if m.get("regenerate_note"):
        user += f" This is a new version, clearly different from the previous one: {m['regenerate_note']}"
    from app.services.content import clean_ai

    raw = clean_ai(await llm_router.complete_json(session, "write", user, system=system, temperature=0.6,
                                                  max_tokens=9000 if fmt == "lesson" else 3000))
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    draft = normalize_draft(raw, post.platform, post.post_type)
    if fmt == "short" and isinstance(raw, dict):
        rows = [s for s in raw.get("video_script") or [] if isinstance(s, dict)]
        for s, r in zip(draft.get("video_script") or [], rows):
            if lv := clean_live(r.get("live")):
                s["live"] = lv
                s["voiceover"] = " ".join(x["say"] for x in lv["steps"] if x.get("say")) or s.get("voiceover", "")
            elif c := _code(r.get("code")):
                s["code"] = c
    if fmt == "lesson":
        script = clean_lesson_script(raw.get("lesson_script") if isinstance(raw, dict) else None)
        if len(script) < 6:
            raise AcademyError("The AI model didn't return a full lesson (too few slides). It will be retried.")
        if (sol := m.get("solution")) and not any(s.get("kind") == "solution" for s in script):
            script.insert(1 if script and script[0]["kind"] == "title" else 0, solution_slide(sol, m.get("lang") or "en"))
        draft["lesson_script"] = script
    if course is not None and (ex := clean_exercise(raw.get("exercise") if isinstance(raw, dict) else None)):
        save_exercise(course, int(m.get("lesson") or 0), m.get("lang") or "en", ex, fmt == "lesson")
        draft["exercise"] = ex
    elif course is not None and fmt == "lesson":
        # no separate exercise came back: keep the practice slide's task so the next lesson can still open with it
        prac = next((s for s in draft.get("lesson_script") or [] if s.get("kind") == "practice"), None)
        if prac and prac.get("bullets"):
            save_exercise(course, int(m.get("lesson") or 0), m.get("lang") or "en",
                          {"task": prac["bullets"][0], "hint": "", "expected": "", "solution": ""}, False)
    return draft


async def _course_of(session: AsyncSession, post: Post) -> Course | None:
    cid = (post.meta or {}).get("course_id")
    if not cid:
        return None
    try:
        return await session.get(Course, uuid.UUID(str(cid)))
    except (ValueError, TypeError):
        return None


async def _attach_course_context(session: AsyncSession, course: Course, post: Post) -> None:
    """The running story and last lesson's exercise travel on the post's meta, so the writer (and the public
    course page) see them."""
    m = dict(post.meta or {})
    story = await ensure_story(session, course)
    if story:
        m["story"] = story
    n = int(m.get("lesson") or 0)
    prev = ((course.settings or {}).get("exercises") or {}).get(str(n - 1)) or {}
    sol = prev.get(m.get("lang") or "en") or next(iter(prev.values()), None) if prev else None
    if sol and sol.get("task"):
        m["solution"] = sol
    else:
        m.pop("solution", None)
    post.meta = m


def clean_exercise(v) -> dict | None:
    if not isinstance(v, dict) or not str(v.get("task") or "").strip():
        return None
    ex = {k: str(v.get(k) or "").strip()[:lim] for k, lim in
          (("task", 400), ("hint", 200), ("expected", 400), ("solution", 900))}
    if lv := clean_live(v.get("solution_live")):
        ex["solution_live"] = lv
    return ex


def save_exercise(course: Course, n: int, lang: str, ex: dict, authoritative: bool) -> None:
    """course.settings["exercises"][n][lang]. A full lesson's exercise wins over one from a short or carousel."""
    if n < 1:
        return
    settings = dict(course.settings or {})
    allx = dict(settings.get("exercises") or {})
    per = dict(allx.get(str(n)) or {})
    if authoritative or lang not in per:
        per[lang] = ex
    allx[str(n)] = per
    settings["exercises"] = allx
    course.settings = settings


SOLUTION_LEAD = {"en": "Before we start, here is the solution to last lesson's challenge. ",
                 "hi": "शुरू करने से पहले, पिछले lesson के challenge का solution देखते हैं। "}


def solution_slide(sol: dict, lang: str) -> dict:
    """The deterministic slide that opens a lesson with the previous lesson's solution."""
    lead = SOLUTION_LEAD.get(lang, SOLUTION_LEAD["en"])
    slide: dict = {"kind": "solution", "heading": "Your turn: solved" if lang != "hi" else "आपकी बारी: हल",
                   "bullets": [b for b in (sol.get("task"), sol.get("expected")) if b][:2],
                   "voiceover": (lead + (sol.get("solution") or sol.get("task") or ""))[:1200]}
    if lv := sol.get("solution_live"):
        slide["kind"], slide["live"] = "live", {**lv, "steps": [{"say": lead.strip()}] + list(lv.get("steps") or [])}
        slide["voiceover"] = " ".join(x["say"] for x in slide["live"]["steps"] if x.get("say"))[:2000]
        slide["solution"] = True
    return slide


async def judge(session: AsyncSession, post: Post, draft: dict) -> tuple[float | None, list[str]]:
    """Reviewer for lessons: correct, simple, well taught (instead of the company-post reviewer)."""
    from app.services.content import VIDEO_RUBRIC, full_caption

    m = post.meta or {}
    body = full_caption(draft.get("text"), draft.get("hashtags"))
    scenes = draft.get("lesson_script") or draft.get("video_script") or draft.get("slides") or []
    said = "\n".join(str(s.get("voiceover") or s.get("body") or "") for s in scenes if isinstance(s, dict))[:5000]
    prompt = (f"Review this lesson for beginners with no IT background. Course: {m.get('course_title')}; "
              f"lesson {m.get('lesson')}: {post.topic}; language: {LANGS.get(m.get('lang') or 'en', LANGS['en'])['name']}.\n\n"
              f"Caption:\n{body}\n\nWhat is said / shown:\n{said or '(none)'}\n\n"
              "Score 0-10 for technical correctness, simplicity, clear teaching and engagement. List concrete issues "
              '(wrong facts or code, unexplained jargon, confusing order).\n\n' + VIDEO_RUBRIC +
              '\n\nReturn JSON: {"score": <number>, "issues": ["..."]}')
    try:
        data = await llm_router.complete_json(session, "qa", prompt, system="You are a strict teacher and editor. JSON only.",
                                              temperature=0.1, max_tokens=1200)
    except Exception as e:  # noqa: BLE001
        log.info("lesson judge skipped: %s", e)
        return None, []
    if not isinstance(data, dict):
        return None, []
    try:
        score = max(0.0, min(10.0, float(data.get("score"))))
    except (TypeError, ValueError):
        score = None
    return score, [str(i)[:300] for i in (data.get("issues") or []) if isinstance(i, (str, int, float))][:8]


# ============================================================================ YouTube chapters + course page links
CHAPTER_MIN_S = 10.0
CHAPTER_NAMES = {"en": {"title": "Intro", "solution": "Last lesson's challenge solved", "practice": "Your turn",
                        "quiz": "Quick quiz", "recap": "Recap", "outro": "What's next", "interview": "Interview corner",
                        "exam": "Exam corner"},
                 "hi": {"title": "Intro", "solution": "पिछले challenge का हल", "practice": "अब आपकी बारी",
                        "quiz": "Quick quiz", "recap": "Recap", "outro": "आगे क्या", "interview": "Interview corner",
                        "exam": "Exam corner"}}


def chapters(script: list[dict], starts: list[float], total: float, lang: str = "en") -> list[dict]:
    """YouTube chapters from slide start times: first at 0:00, each at least 10 seconds, at least three (else none).
    Neighbouring slides of the same kind (two quiz slides, say) merge into one chapter."""
    names = CHAPTER_NAMES.get(lang, CHAPTER_NAMES["en"])
    raw: list[dict] = []
    for s, t in zip(script, starts):
        kind = "solution" if s.get("solution") else s.get("kind")
        label = names.get(kind) or str(s.get("heading") or "").strip() or names["title"]
        if raw and (raw[-1]["kind"] == kind and kind in names):
            continue
        raw.append({"t": float(t), "label": label[:60], "kind": kind})
    if not raw:
        return []
    raw[0]["t"] = 0.0
    out: list[dict] = []
    for i, c in enumerate(raw):
        end = raw[i + 1]["t"] if i + 1 < len(raw) else total
        if out and (c["t"] - out[-1]["t"] < CHAPTER_MIN_S):
            continue  # the previous chapter would be too short: this slide joins it
        if end - c["t"] < CHAPTER_MIN_S and i + 1 < len(raw) and out:
            continue
        out.append(c)
    if out and total - out[-1]["t"] < CHAPTER_MIN_S and len(out) > 1:
        out.pop()
    out = [{"t": round(c["t"], 1), "label": c["label"]} for c in out]
    return out if len(out) >= 3 else []


def _stamp(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


CHAPTER_HEAD = "Chapters"
NOTES_HEAD = "Code, notes & quiz:"
_BLOCK_RE = re.compile(r"\n*" + CHAPTER_HEAD + r"\n(?:\d+:\d{2}(?::\d{2})? .*(?:\n|$))+", re.M)
_NOTES_RE = re.compile(r"\n*" + re.escape(NOTES_HEAD) + r" \S+[^\n]*\n?")


def with_chapters(text: str | None, chs: list[dict], notes_url: str | None, max_chars: int = 5000) -> str:
    """The YouTube description with one chapters block and one link to the lesson's code and notes (replacing any
    earlier ones). Leaves the text alone when it would not fit."""
    base = _NOTES_RE.sub("\n", _BLOCK_RE.sub("\n", text or "")).rstrip()
    extra = ""
    if notes_url:
        extra += f"\n\n{NOTES_HEAD} {notes_url}"
    if chs:
        extra += f"\n\n{CHAPTER_HEAD}\n" + "\n".join(f"{_stamp(c['t'])} {c['label']}" for c in chs)
    out = base + extra
    return out if len(out) <= max_chars else (text or "")


def course_slug(course: Course) -> str:
    """Stable: set once from the title (plus a short id so two courses never clash)."""
    s = (course.settings or {}).get("slug")
    if s:
        return s
    base = re.sub(r"[^a-z0-9]+", "-", (course.title or "course").lower()).strip("-")[:50] or "course"
    s = f"{base}-{str(course.id)[:6]}"
    course.settings = {**(course.settings or {}), "slug": s}
    return s


def public_page_on(course: Course) -> bool:
    return (course.settings or {}).get("public_page", True) is not False


def course_url(org_slug: str, course: Course) -> str:
    from app.services.linkinbio import public_base

    return f"{public_base()}/learn/{org_slug}/{course_slug(course)}"


# ============================================================================ companion article per lesson
async def companion_article(session: AsyncSession, post: Post) -> uuid.UUID | None:
    """When a full lesson goes live, a companion blog article for it is written (Company → SEO articles), once per
    lesson and language: it teaches the same topic in writing and links to the video and the course page (code,
    notes PDF, quiz). Off with the course setting companion_article = false. Returns the article id, or None."""
    from app.models import Organization, SeoArticle
    from app.services import seo
    from app.services.jobs import enqueue

    m = post.meta or {}
    if m.get("course_format") != "lesson" or not m.get("course_id") or not m.get("lesson"):
        return None
    course = await session.get(Course, uuid.UUID(str(m["course_id"])))
    if course is None or (course.settings or {}).get("companion_article", True) is False:
        return None
    key = f"{m['lesson']}:{m.get('lang') or 'en'}"
    made = dict((course.settings or {}).get("articles") or {})
    if key in made:
        return None
    org = await session.get(Organization, post.organization_id)
    page = f"{course_url(org.slug, course)}#lesson-{m['lesson']}" if org is not None and public_page_on(course) else None
    keyword = " ".join(f"{post.topic or post.title or ''} {course.topic or course.title or ''}".split())[:190]
    if not keyword:
        return None
    a = SeoArticle(organization_id=post.organization_id, title=(post.title or keyword)[:300], keyword=keyword,
                   slug=await seo.unique_slug(session, seo.slugify(keyword)), secondary_keywords=[],
                   audience="beginners learning " + (course.topic or course.title or "this subject"), status="queued",
                   outline=[])
    notes = (f"Companion article for lesson {m['lesson']} of the course \"{course.title}\". Teach the same topic in "
             f"writing for beginners, with the same running example. Link to the video lesson: {post.external_url}. ")
    if page:
        notes += f"Link to the lesson page with the code file, PDF notes and quiz: {page}. "
    if (m.get("lang") or "en") != "en":
        notes += f"Write it in {LANGS.get(m.get('lang'), LANGS['en'])['name']}."
    seo.set_article_meta(a, notes=notes)
    session.add(a)
    await session.flush()
    await enqueue(session, "seo.write", post.organization_id, {"article_id": str(a.id)}, dedupe_key=f"seo.write:{a.id}",
                  max_attempts=2)
    made[key] = str(a.id)
    course.settings = {**(course.settings or {}), "articles": made}
    return a.id


# ============================================================================ monthly challenges (made by a button)
CHALLENGE_SHAPE = ('{"title": "<short, catchy>", "task": "<the challenge: a realistic problem for the running example, '
                   '3-5 sentences, clear inputs and what to produce>", "rules": ["<2-4 short rules or constraints>"], '
                   '"levels": {"easy": "<a smaller version>", "hard": "<a stretch goal>"}, "solution": "<the model '
                   'solution explained step by step, 4-8 sentences>", "solution_code": "<optional: the full solution '
                   'code for coding topics>", "language": "<code language, if any>"}')


async def make_challenge(session: AsyncSession, course: Course, month: str) -> dict:
    """One challenge for this month, using what the course has taught so far and its running example. Saved in
    course.settings["challenges"][month]; posts are made from it by the API (a challenge post, later a solution)."""
    story = await ensure_story(session, course)
    taught = [x["title"] for x in lessons(course) if str(x["n"]) in ((course.settings or {}).get("made") or {})]
    upto = ", ".join(taught[-12:]) or ", ".join(x["title"] for x in lessons(course)[:6])
    prompt = (f"Course: \"{course.title}\" ({course.topic or course.title}), level {course.level}. Lessons covered so far: "
              f"{upto}.\n{story_text(story)}\nDesign this month's community challenge: one realistic problem a learner "
              "can solve in an evening with only what was covered, fun and practical, solvable without paid tools. "
              "Reply with JSON: " + CHALLENGE_SHAPE)
    raw = await llm_router.complete_json(session, "plan", prompt, system="You are an expert teacher. JSON only.",
                                         temperature=0.7, max_tokens=2500)
    if not isinstance(raw, dict) or not str(raw.get("task") or "").strip():
        raise AcademyError("The AI model didn't return a challenge. Try again.")
    ch = {"month": month, "title": str(raw.get("title") or f"{course.title} challenge").strip()[:120],
          "task": str(raw["task"]).strip()[:1500],
          "rules": [str(r).strip()[:200] for r in (raw.get("rules") or []) if str(r).strip()][:4],
          "levels": {k: str((raw.get("levels") or {}).get(k) or "").strip()[:300] for k in ("easy", "hard")},
          "solution": str(raw.get("solution") or "").strip()[:2500],
          "solution_code": str(raw.get("solution_code") or "").strip()[:4000],
          "language": str(raw.get("language") or "").strip()[:30], "post_ids": [], "solution_post_ids": []}
    settings = dict(course.settings or {})
    settings["challenges"] = {**(settings.get("challenges") or {}), month: ch}
    course.settings = settings
    return ch


def challenge_text(course: Course, ch: dict, *, solution: bool, url: str | None) -> str:
    if solution:
        body = (f"Solution: {ch['title']}\n\nThe challenge: {ch['task']}\n\nHow to solve it:\n{ch['solution']}"
                + (f"\n\n{ch['solution_code']}" if ch.get("solution_code") else ""))
    else:
        rules = "\n".join(f"• {r}" for r in ch.get("rules") or [])
        lv = ch.get("levels") or {}
        body = (f"Monthly challenge: {ch['title']}\n\n{ch['task']}"
                + (f"\n\nRules:\n{rules}" if rules else "")
                + (f"\n\nEasier version: {lv['easy']}" if lv.get("easy") else "")
                + (f"\nStretch goal: {lv['hard']}" if lv.get("hard") else "")
                + "\n\nPost your solution in the comments. The solution comes at the end of the month.")
    return body + (f"\n\nCourse page: {url}" if url else "") + f"\n\nFree course by HRP AI: {course.title}"
