"""LinkedIn messages from LinkedIn's own email alerts.

LinkedIn has no API for reading a member's messages, but it emails "X sent you a message" with the sender and
the message (or its start). With an Email inbox (IMAP) integration, every inbox sync reads new alerts from that
mailbox (read-only: nothing is marked read, moved or deleted) and adds them as LinkedIn profile messages, answered
by hand (by_hand.py).

State per mailbox lives in InboxSettings.state["mail_alerts"][<integration id>]:
{"uidvalidity", "last_uid", "last_run_at", "ok", "message", "found", "added"}.
"""

from __future__ import annotations

import asyncio
import email
import email.policy
import hashlib
import html as htmllib
import imaplib
import logging
import re
import socket
import ssl
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_json
from app.models import ProviderConfig
from app.models.inbox import InboxItem
from app.services.inbox import by_hand

log = logging.getLogger("inbox")

KIND = "imap"
FIRST_RUN_DAYS = 14
MAX_PER_RUN = 60
TIMEOUT_S = 30
MIN_MINUTES = 9  # inbox sync runs every 10 minutes; a manual refresh may come sooner
SENDERS = ("messages-noreply@linkedin.com", "inmail-hit-reply@linkedin.com", "messaging-noreply@linkedin.com")

FOOTER = re.compile(
    r"^\s*(-{3,}|_{3,}|this (e-?mail|message) was (intended|sent) for|you are receiving|you're receiving|"
    r"learn why we included this|unsubscribe|help:|©|\(c\) \d{4}|linkedin corporation|linkedin and the linkedin logo|"
    r"to stop receiving|manage your (email|notification)s?|view in browser|get the new linkedin)", re.I)
ACTION = re.compile(r"^\s*(reply|view (message|conversation|messages|profile)|see (all|message|conversation)|"
                    r"mark as read|respond|open|accept|ignore|message)\s*[:\-–]?\s*$", re.I)
TIME_LINE = re.compile(r"^\s*(\d{1,2}:\d{2}\s*(am|pm)?|today|yesterday|monday|tuesday|wednesday|thursday|friday|"
                       r"saturday|sunday|\w{3} \d{1,2}(, \d{4})?)\s*$", re.I)
SUBJECT_NAME = (
    re.compile(r"^(?:re:\s*)?(?:new message from|message from|you have a new message from)\s+(.+?)\s*$", re.I),
    re.compile(r"^(?:re:\s*)?(.+?)\s+(?:just\s+)?(?:messaged you|sent you (?:a )?(?:new )?(?:message|inmail))\b", re.I),
    re.compile(r"^(?:re:\s*)?(.+?)\s+(?:has sent|wrote)\b", re.I),
)
URL = re.compile(r"https?://[^\s<>\"')]+")


class MailAlertError(RuntimeError):
    """Shown to the user as is."""


# ------------------------------------------------------------------ settings
def _sec(cfg: ProviderConfig) -> dict:
    return decrypt_json(cfg.secrets_enc) if cfg.secrets_enc else {}


def security(sec: dict) -> str:
    v = str(sec.get("security") or "").strip().lower()
    if v in ("starttls", "start_tls"):
        return "starttls"
    if v in ("none", "off", "plain"):
        return "none"
    return "ssl"


async def mailboxes(session: AsyncSession) -> list[ProviderConfig]:
    return list((await session.scalars(select(ProviderConfig).where(
        ProviderConfig.kind == KIND, ProviderConfig.enabled.is_(True)).order_by(ProviderConfig.created_at))).all())


# ------------------------------------------------------------------ IMAP (blocking; runs in a thread)
def _connect(sec: dict) -> imaplib.IMAP4:
    host = (sec.get("host") or "").strip()
    if not host:
        raise MailAlertError("Add the IMAP server (for GoDaddy: imap.secureserver.net).")
    mode = security(sec)
    port = int(sec.get("port") or (993 if mode == "ssl" else 143))
    try:
        if mode == "ssl":
            conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_S)
        else:
            conn = imaplib.IMAP4(host, port, timeout=TIMEOUT_S)
            if mode == "starttls":
                conn.starttls(ssl.create_default_context())
    except (OSError, socket.timeout, imaplib.IMAP4.error) as e:
        raise MailAlertError(f"Couldn't connect to {host}:{port} ({mode}): {e}. Check the server, port and security "
                             "(most mailboxes: port 993 with ssl).") from e
    try:
        conn.login((sec.get("username") or "").strip(), sec.get("password") or "")
    except imaplib.IMAP4.error as e:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
        said = e.args[0].decode(errors="replace") if e.args and isinstance(e.args[0], bytes) else str(e)
        raise MailAlertError(
            f"The mail server refused the sign-in for {sec.get('username')}: {said[:200]}. Check the username and "
            "password. Gmail and Zoho need an app password, and IMAP must be turned on for the mailbox.") from e
    return conn


def _select(conn: imaplib.IMAP4, folder: str) -> int | None:
    typ, data = conn.select(_quote(folder), readonly=True)
    if typ != "OK":
        raise MailAlertError(f"The mailbox has no folder called “{folder}”. Leave Folder empty to read the inbox.")
    typ, resp = conn.response("UIDVALIDITY")
    try:
        return int(resp[0]) if resp and resp[0] else None
    except (TypeError, ValueError):
        return None


def _quote(folder: str) -> str:
    f = (folder or "INBOX").strip() or "INBOX"
    return f if re.fullmatch(r"[A-Za-z0-9_./-]+", f) else '"' + f.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _search(conn: imaplib.IMAP4, since: datetime, after_uid: int) -> list[int]:
    day = since.strftime("%d-%b-%Y")
    typ, data = conn.uid("SEARCH", None, f'(FROM "linkedin.com" SINCE {day})')
    if typ != "OK":
        raise MailAlertError("The mail server couldn't search the mailbox.")
    uids = sorted(int(x) for x in (data[0] or b"").split() if x.isdigit())
    return [u for u in uids if u > after_uid]


def _fetch(conn: imaplib.IMAP4, uid: int) -> bytes | None:
    typ, data = conn.uid("FETCH", str(uid), "(BODY.PEEK[])")  # PEEK: doesn't mark the email read
    if typ != "OK":
        return None
    for part in data or []:
        if isinstance(part, tuple) and len(part) > 1 and isinstance(part[1], bytes):
            return part[1]
    return None


def read_new(sec: dict, state: dict) -> dict:
    """Blocking: new LinkedIn emails since the last run. Returns {"uidvalidity", "last_uid", "emails": [bytes]}."""
    conn = _connect(sec)
    try:
        validity = _select(conn, sec.get("folder") or "INBOX")
        last = int(state.get("last_uid") or 0) if state.get("uidvalidity") == validity else 0
        days = FIRST_RUN_DAYS
        if last:  # since the last good run (and a day more), at least 3 and at most FIRST_RUN_DAYS days
            try:
                gap = (datetime.now(UTC) - datetime.fromisoformat(state.get("last_success_at") or "")).days + 1
            except ValueError:
                gap = FIRST_RUN_DAYS
            days = min(FIRST_RUN_DAYS, max(3, gap))
        since = datetime.now(UTC) - timedelta(days=days)
        uids = _search(conn, since, last)
        take = uids[-MAX_PER_RUN:]
        emails = [b for b in (_fetch(conn, u) for u in take) if b]
        return {"uidvalidity": validity, "last_uid": max([last, *uids]) if uids else last, "emails": emails,
                "skipped": len(uids) - len(take)}
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass


def check(sec: dict) -> str:
    """Blocking connection test for the integration's Test button."""
    conn = _connect(sec)
    try:
        folder = sec.get("folder") or "INBOX"
        _select(conn, folder)
        uids = _search(conn, datetime.now(UTC) - timedelta(days=30), 0)
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass
    n = len(uids)
    tail = (f" {n} email{'s' if n != 1 else ''} from LinkedIn in the last 30 days." if n else
            " No email from LinkedIn in the last 30 days: check that this is the address your LinkedIn account "
            "sends notifications to, and that message emails are on in LinkedIn → Settings → Notifications.")
    return f"Connected to {folder}.{tail} The inbox reads LinkedIn message alerts from it at every sync."


# ------------------------------------------------------------------ parsing
def _html_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table)>", "\n", h)
    h = re.sub(r"(?i)<a\s[^>]*href=\"([^\"]+)\"[^>]*>", lambda m: f" {m.group(1)} ", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = htmllib.unescape(h).replace("\xa0", " ")
    return "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in h.splitlines())


def _bodies(msg: EmailMessage) -> tuple[str, str]:
    plain = htm = ""
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001 - odd charsets
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if ctype == "text/plain" and not plain:
            plain = str(content)
        elif ctype == "text/html" and not htm:
            htm = str(content)
    return plain, htm


def _sender_name(display: str, subject: str) -> str | None:
    name = re.sub(r"\s+via\s+linkedin\s*$", "", (display or "").strip(), flags=re.I).strip(' "')
    if name and name.lower() not in ("linkedin", "linkedin messaging", "linkedin messages"):
        return name
    for rx in SUBJECT_NAME:
        m = rx.match((subject or "").strip())
        if m:
            n = m.group(1).strip(' "“”')
            if 1 < len(n) <= 120 and "linkedin" not in n.lower():
                return n
    return None


def _message_text(body: str, name: str) -> tuple[str, str | None]:
    """The message itself (and the sender's headline) out of the alert's text."""
    lines = [ln.rstrip() for ln in body.replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    headline = None
    after_name = False
    low_name = name.lower()
    for ln in lines:
        s = ln.strip()
        if FOOTER.match(s):
            if out:
                break
            continue
        if not s:
            if out and out[-1] != "":
                out.append("")
            after_name = False
            continue
        if URL.search(s) and len(URL.sub("", s).strip(" :-–<>[]()")) < 3:
            continue  # a bare link (Reply, View message …)
        s = URL.sub("", s).strip()
        if ACTION.match(s) or TIME_LINE.match(s):
            continue
        if s.lower() == low_name or s.lower().startswith(low_name + " ") and len(s) <= len(name) + 25 and not out:
            after_name = True
            continue
        if after_name and headline is None and not out and len(s) <= 150 and not re.search(r"[.?!]$", s):
            headline, after_name = s, False
            continue
        after_name = False
        if not out and re.match(r"(?i)^(you have|.+ (just )?(sent you|messaged you)|new message)", s) and len(s) < 120:
            continue  # the alert's own heading
        out.append(s)
    text = "\n".join(out).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, headline


def _thread_url(body: str) -> str | None:
    for u in URL.findall(body):
        if re.search(r"linkedin\.com/(?:comm/)?messaging/thread/", u):
            return by_hand.clean_url(u)
    return None


def parse(raw: bytes) -> dict | None:
    """One LinkedIn message alert → {"name", "text", "headline", "url", "sent_at", "message_id"}; None otherwise."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    display, addr = parseaddr(str(msg.get("From") or ""))
    if addr.lower() not in SENDERS:
        return None
    subject = str(msg.get("Subject") or "")
    name = _sender_name(display, subject)
    if not name:
        return None
    plain, htm = _bodies(msg)
    body = plain if plain.strip() else _html_text(htm)
    text, headline = _message_text(body, name)
    if not text and htm and plain:  # the plain part was only links: try the HTML one
        text, headline = _message_text(_html_text(htm), name)
    if len(text) < 2:
        return None
    try:
        sent = parsedate_to_datetime(str(msg.get("Date"))) if msg.get("Date") else None
        if sent and sent.tzinfo is None:
            sent = sent.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        sent = None
    mid = str(msg.get("Message-ID") or "").strip() or hashlib.sha1(raw[:4000]).hexdigest()
    return {"name": name, "text": text[: by_hand.MAX_TEXT], "headline": headline,
            "url": _thread_url(plain + "\n" + htm), "sent_at": sent, "message_id": mid}


def mail_key(message_id: str) -> str:
    return "limail:" + hashlib.sha1(message_id.encode("utf-8", errors="replace")).hexdigest()


# ------------------------------------------------------------------ collection (runs inside inbox.sync)
async def collect(session: AsyncSession, org_id: uuid.UUID, settings, *, force: bool = False) -> list[InboxItem]:
    """Read new LinkedIn alerts from every Email inbox integration. Records state per mailbox; never raises."""
    boxes = await mailboxes(session)
    if not boxes:
        return []
    state = dict(settings.state or {})
    all_state = dict(state.get("mail_alerts") or {})
    created: list[InboxItem] = []
    now = datetime.now(UTC)
    for cfg in boxes:
        st = dict(all_state.get(str(cfg.id)) or {})
        last_run = st.get("last_run_at")
        if not force and last_run:
            try:
                if now - datetime.fromisoformat(last_run) < timedelta(minutes=MIN_MINUTES):
                    continue
            except ValueError:
                pass
        st["last_run_at"] = now.isoformat()
        try:
            got = await asyncio.wait_for(asyncio.to_thread(read_new, _sec(cfg), st), timeout=TIMEOUT_S * 4)
        except (MailAlertError, TimeoutError, OSError, imaplib.IMAP4.error) as e:
            st.update(ok=False, message=str(e)[:500] or "The mail server didn't answer in time.")
            all_state[str(cfg.id)] = st
            continue
        added = 0
        for raw in got["emails"]:
            try:
                m = parse(raw)
            except Exception:  # noqa: BLE001 - one odd email never stops the rest
                log.exception("couldn't read a LinkedIn alert")
                continue
            if not m:
                continue
            key = mail_key(m["message_id"])
            if await session.scalar(select(InboxItem.id).where(InboxItem.dedupe_key == key)):
                continue
            try:
                item, new = await by_hand.add(
                    session, org_id, author_name=m["name"], text=m["text"], headline=m["headline"], url=m["url"],
                    sent_at=m["sent_at"], via="email", dedupe_key=key, extra={"mailbox": cfg.name})
            except by_hand.ByHandError:
                continue
            if new:
                created.append(item)
                added += 1
        st.update(ok=True, message=None, uidvalidity=got["uidvalidity"], last_uid=got["last_uid"],
                  found=len(got["emails"]), added=added, last_success_at=now.isoformat(),
                  skipped=got.get("skipped") or 0)
        all_state[str(cfg.id)] = st
    state["mail_alerts"] = all_state
    settings.state = state
    await session.flush()
    return created


def status(settings, boxes: list[ProviderConfig]) -> list[dict]:
    all_state = (settings.state or {}).get("mail_alerts") or {}
    out = []
    for c in boxes:
        st = all_state.get(str(c.id)) or {}
        sec = _sec(c)
        out.append({"id": str(c.id), "name": c.name, "address": sec.get("username"), "folder": sec.get("folder") or "INBOX",
                    "last_run_at": st.get("last_run_at"), "ok": st.get("ok"), "message": st.get("message"),
                    "found": st.get("found"), "added": st.get("added")})
    return out
