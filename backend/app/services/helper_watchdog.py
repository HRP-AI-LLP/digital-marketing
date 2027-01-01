"""Laptop: keep the GPU helpers healthy. Every two minutes the voice server (Chatterbox / IndicF5, port 8765) and
ComfyUI are asked whether they're alive. A helper that answered before and then stops answering three checks in a
row (about six minutes, while its work runs in the background it still answers) is hung:
- the voice server is restarted (voice-server/start.bat in a minimised window), at most once every 20 minutes;
- ComfyUI (a desktop app) can't be restarted from here: the organisation's admins get a notification to restart it.
A helper that was never running is left alone (it may be switched off on purpose)."""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from pathlib import Path

import httpx

from app.core.config import ROOT_DIR, get_settings

log = logging.getLogger(__name__)
FAILS_TO_ACT = 3
RESTART_GAP_S = 20 * 60
VOICE_URL = "http://127.0.0.1:8765/health"
COMFY_URLS = ("http://127.0.0.1:8000/system_stats", "http://127.0.0.1:8188/system_stats")
_state: dict[str, dict] = {"voice": {}, "comfy": {}}


async def _alive(urls: tuple[str, ...]) -> bool:
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5)) as http:
        for u in urls:
            try:
                if (await http.get(u)).status_code < 500:
                    return True
            except httpx.HTTPError:
                continue
    return False


def _pids_on_port(port: int) -> list[int]:
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace").stdout
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING":
            pids.add(int(parts[4]))
    return sorted(pids)


def restart_voice_server() -> bool:
    """Stop whatever listens on 8765 and start voice-server/start.bat again (Windows only)."""
    bat = Path(ROOT_DIR) / "voice-server" / "start.bat"
    if sys.platform != "win32" or not bat.exists():
        return False
    for pid in _pids_on_port(8765):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    subprocess.Popen(["cmd", "/c", "start", "HRP voice helper", "/min", "cmd", "/c", str(bat)],
                     cwd=str(bat.parent), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return True


async def _tell_admins(title: str, body: str) -> None:
    from sqlalchemy import select

    from app.core.db import platform_session
    from app.models import Organization
    from app.services import notify

    async with platform_session() as s:
        orgs = (await s.scalars(select(Organization.id))).all()
    for oid in orgs:
        try:
            await notify.notify_org(oid, "helper_issue", title, body, link="/system-map", permission="integration.manage")
        except Exception:  # noqa: BLE001
            log.exception("couldn't notify about a helper")


async def check(now: float | None = None) -> dict:
    """One round of checks; returns what happened per helper."""
    if get_settings().cloud:
        return {}
    now = now or time.time()
    out = {}
    for name, urls in (("voice", (VOICE_URL,)), ("comfy", COMFY_URLS)):
        st = _state[name]
        if await _alive(urls):
            st.update(seen=True, fails=0, told=False)
            out[name] = "ok"
            continue
        if not st.get("seen"):
            out[name] = "not running"
            continue
        st["fails"] = st.get("fails", 0) + 1
        out[name] = f"no answer ({st['fails']})"
        if st["fails"] < FAILS_TO_ACT:
            continue
        if name == "voice" and now - st.get("restarted", 0) > RESTART_GAP_S:
            if restart_voice_server():
                st.update(restarted=now, fails=0)
                out[name] = "restarted"
                log.warning("the voice server stopped answering: restarted it")
                await _tell_admins("The voice server was restarted",
                                   "It stopped answering for about 6 minutes, so it was restarted. Voice-overs carry on.")
        elif name == "comfy" and not st.get("told"):
            st["told"] = True
            out[name] = "admins told"
            await _tell_admins("ComfyUI isn't answering",
                               "Pictures and video clips are waiting for it. Restart ComfyUI on the studio's laptop.")
    return out
