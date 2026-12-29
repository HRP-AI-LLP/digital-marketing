"""Run lesson code for real, on your computer's helper (voice-server/runner.py), so lesson videos show the true
output, errors and charts. When the code fails unexpectedly the AI fixes it once and it runs again. Results are
cached on the post so writing the video again doesn't run the code again.

Without a helper (or without the tool for that language on the computer) the lesson falls back to the output the
AI expects, and the post says so in its warnings.
"""
from __future__ import annotations

import hashlib
import json
import logging

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Post
from app.services import voice_clone
from app.services.media_templates.ide import SHOWN_ONLY, code_of, norm_lang

log = logging.getLogger(__name__)


class RunnerUnavailable(Exception):
    pass


def _key(language: str, code: str, setup: str) -> str:
    return hashlib.sha256(f"{language}\n{setup}\n{code}".encode()).hexdigest()[:24]


async def _run(session: AsyncSession, language: str, code: str, setup: str) -> dict:
    cfg = await voice_clone.server(session)
    if cfg is None:
        raise RunnerUnavailable("no helper is connected (Settings → Integrations → your computer's helper)")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(200, connect=15), headers=voice_clone._headers(cfg)) as c:
            r = await c.post(f"{voice_clone._base(cfg)}/run", json={"language": language, "code": code, "setup": setup})
    except httpx.HTTPError as e:
        raise RunnerUnavailable(f"the helper on your computer can't be reached ({type(e).__name__})") from e
    if r.status_code == 404:
        raise RunnerUnavailable("the helper on your computer is an older version: update the voice-server folder and restart it")
    if r.status_code in (400, 501):
        raise RunnerUnavailable(r.json().get("detail", r.text)[:300])
    if r.status_code >= 400:
        raise RunnerUnavailable(f"the helper answered {r.status_code}")
    return r.json()


async def _fix(session: AsyncSession, live: dict, error: str) -> dict | None:
    """Ask the AI to correct the live block's code (same steps and explanations) after a failed run."""
    from app.services.llm import router as llm_router

    prompt = ("This live-coding block from a lesson failed when run. Fix the code so it runs and prints what the "
              "explanation promises. Keep the same steps, explanations and highlights; change only what is needed.\n\n"
              f"Block: {json.dumps({k: live.get(k) for k in ('language', 'ide', 'file', 'setup', 'steps')}, ensure_ascii=False)}\n\n"
              f"Error:\n{error[-1500:]}\n\n"
              'Reply with ONLY JSON: {"steps": [... the corrected steps ...], "setup": "<cells, if any>"}')
    try:
        res = await llm_router.complete_json(session, "write", prompt, temperature=0.2, max_tokens=2500)
    except Exception as e:  # noqa: BLE001
        log.info("couldn't fix live code: %s", e)
        return None
    steps = res.get("steps") if isinstance(res, dict) else None
    if not isinstance(steps, list) or not steps:
        return None
    return {**live, "steps": steps, "setup": str(res.get("setup") or live.get("setup") or "")}


async def run_live(session: AsyncSession, post: Post, live: dict, warnings: list[str]) -> dict:
    """The live block with `result` filled in: from the cache, a real run (fixed once if it fails unexpectedly),
    or the AI's expected output when nothing can run it."""
    language = norm_lang(live.get("language") or "python")
    meta = dict(post.meta or {})
    cache = dict(meta.get("code_runs") or {})
    if language in SHOWN_ONLY:  # configuration, cloud CLIs, security tools: shown with their expected output
        return {**live, "result": {"ok": not live.get("expect_error"), "stdout": str(live.get("expected_output") or ""),
                                   "simulated": True}}
    for attempt in range(2):
        code, setup = code_of(live), str(live.get("setup") or "")
        if not code.strip():
            return {**live, "result": {"ok": True, "stdout": str(live.get("expected_output") or ""), "simulated": True}}
        key = _key(language, code, setup)
        if key in cache:
            return {**live, "result": cache[key]}
        try:
            res = await _run(session, language, code, setup)
        except RunnerUnavailable as e:
            warnings.append(f"Live code shown with the AI's expected output, not a real run: {e}.")
            return {**live, "result": {"ok": True, "stdout": str(live.get("expected_output") or ""), "simulated": True}}
        res = {k: res.get(k) for k in ("ok", "stdout", "stderr", "images", "grid", "exit_code", "seconds")}
        if res.get("ok") or live.get("expect_error") or attempt == 1:
            cache[key] = res
            meta["code_runs"] = dict(list(cache.items())[-30:])
            post.meta = meta
            if not res.get("ok") and not live.get("expect_error"):
                warnings.append(f"A live-coding block still fails after one automatic fix: {str(res.get('stderr'))[-200:]}")
            return {**live, "result": res}
        fixed = await _fix(session, live, str(res.get("stderr") or res.get("stdout") or "failed"))
        if fixed is None:
            cache[key] = res
            meta["code_runs"] = cache
            post.meta = meta
            return {**live, "result": res}
        live = fixed
    return live
