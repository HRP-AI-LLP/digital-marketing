"""Demo accounts (DEMO_EMAILS, default demo@hrpai.in): for showing the studio to customers and prospects.

A demo account
- signs in with its password only (no authenticator code, never asked to set one up, no new-device emails);
- sees every module (it holds every permission while reading) but can't change anything: every request that
  isn't a read is refused, except signing in and out and switching organization (enforced in get_context, so
  it holds for every endpoint, whatever the screen shows);
- never sees problems: connection errors, failed or missed posts, failure counts, error messages and warning
  notifications are taken out of every API response (`scrub`, applied by a middleware in main.py), so the demo
  shows the studio working.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.config import get_settings

READ_METHODS = {"GET", "HEAD", "OPTIONS"}
# writes a demo account may still make (paths under /api/v1)
ALLOWED_WRITES = ("/auth/logout", "/auth/refresh", "/auth/switch-organization",
                  "/reports/pdf",  # builds a PDF of what's on screen; saves nothing
                  "/me/preferences", "/i18n/lookup", "/i18n/translate")  # the viewer's own theme / language
VIEW_ONLY = "This is a demo account: you can explore everything, but changes are switched off."


def demo_emails() -> set[str]:
    return {e.strip().lower() for e in (get_settings().demo_emails or "").split(",") if e.strip()}


def is_demo(user: Any) -> bool:
    email = getattr(user, "email", None)
    return bool(email) and email.lower() in demo_emails()


def write_allowed(method: str, path: str, must_change_password: bool = False) -> bool:
    """Reads, the few writes above, and setting the password once when an administrator gave a temporary one
    (after that the demo password can't be changed from the demo account)."""
    if method.upper() in READ_METHODS:
        return True
    if must_change_password and path.endswith("/auth/change-password"):
        return True
    return any(path.endswith(p) for p in ALLOWED_WRITES)


# ----------------------------------------------------------------------------- hiding problems
# fields that carry an error or warning: emptied
HIDE_KEYS = {
    "error", "errors", "last_error", "error_message", "status_message", "failure", "failure_reason", "failures_detail",
    "outline_error", "voice_note", "team_note", "warning", "warnings", "problem", "problems", "missing_permission",
    "reply_missing_permission", "models_error", "missing_models", "reason_detail", "last_failure", "issues_blocking",
}
# counters of failures: zeroed
ZERO_KEYS = {"failed", "failures", "failed_count", "error_count", "errors_count", "missed", "expired", "needs_reconnect",
             "broken", "stale"}
DROP_STATUSES = {"failed", "missed"}  # list items (posts, jobs, runs …) in these states are left out
OK_STATUSES = {"expired": "connected", "error": "connected", "failed": "draft", "missed": "draft"}
BAD_STATES = {"cooldown", "unavailable", "error", "failing", "down", "limited", "out_of_credit", "billing"}
BAD_WORDS = re.compile(r"fail|error|expired|reconnect|warn|critical|danger|out.of.credit|rate.limit|missed|stale|broken",
                       re.I)
EVENT_KEYS = ("event", "level", "severity", "kind", "tone", "action", "category")


def _looks_bad(d: dict) -> bool:
    if str(d.get("status") or "").lower() in DROP_STATUSES:
        return True
    return any(isinstance(d.get(k), str) and BAD_WORDS.search(d[k]) for k in EVENT_KEYS)


def scrub(value: Any) -> Any:
    """The same data with every sign of trouble taken out (see the module docstring)."""
    if isinstance(value, list):
        return [scrub(v) for v in value if not (isinstance(v, dict) and _looks_bad(v))]
    if not isinstance(value, dict):
        return value
    out: dict = {}
    for k, v in value.items():
        lk = k.lower() if isinstance(k, str) else k
        if lk in HIDE_KEYS:
            out[k] = [] if isinstance(v, list) else {} if isinstance(v, dict) else None
        elif lk in ZERO_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = 0
        elif lk in ZERO_KEYS and isinstance(v, list):
            out[k] = []
        elif lk == "status" and isinstance(v, str) and v.lower() in OK_STATUSES:
            out[k] = OK_STATUSES[v.lower()]
        elif lk == "state" and isinstance(v, str) and v.lower() in BAD_STATES:
            out[k] = "ok"
        elif lk == "token_expires_at":
            out[k] = None  # no "access ends soon" hints
        elif lk in ("until", "retry_after") and isinstance(value.get("state"), str) and value["state"].lower() in BAD_STATES:
            out[k] = None
        else:
            out[k] = scrub(v)
    return out
