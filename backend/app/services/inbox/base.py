"""Shared inbox types, errors and platform capabilities."""

import html
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.social.common import PublishError

SYNC_DAYS = 30  # comments are collected for posts published in the last 30 days
MAX_POSTS_PER_ACCOUNT = 25


class InboxPermissionError(PublishError):
    """The connected account lacks a permission (scope) the inbox needs. The user must add it and reconnect."""

    def __init__(self, platform: str, permission: str, what: str = ""):
        self.platform = platform
        self.permission = permission
        msg = f"{what + ': ' if what else ''}needs the {permission} permission. {permission_help(platform, permission)}"
        super().__init__(msg, retryable=False, reconnect=True)


@dataclass
class Incoming:
    """One item as a collector found it, before it is stored."""

    external_id: str
    kind: str = "comment"  # comment | reply | mention | message (a direct message) | reaction | share (ACTIVITY_KINDS)
    text: str | None = None
    published_at: datetime | None = None
    author_name: str | None = None
    author_handle: str | None = None
    author_avatar_url: str | None = None
    author_url: str | None = None
    author_external_id: str | None = None
    url: str | None = None
    parent_external_id: str | None = None
    thread_key: str | None = None
    external_post_id: str | None = None
    external_post_url: str | None = None
    post_snippet: str | None = None
    is_own: bool = False
    title: str | None = None
    language: str | None = None
    keyword: str | None = None
    engagement: int | None = None
    platform: str | None = None  # listening: web | news | bluesky | ...
    raw: dict = field(default_factory=dict)


@dataclass
class PostRef:
    """One of our published posts on the account (from the posts table)."""

    external_id: str
    url: str | None = None
    text: str | None = None


@dataclass
class CollectContext:
    since: datetime
    posts: dict[str, PostRef] = field(default_factory=dict)  # by external id
    state: dict = field(default_factory=dict)  # this account's sync state (mutable; saved after the run)
    first_run: bool = False
    notes: list[str] = field(default_factory=list)  # non-fatal problems to show in the UI


# ------------------------------------------------------------------ capabilities
@dataclass(frozen=True)
class Capability:
    label: str
    sync: bool
    reply: bool
    like: bool = False
    max_reply_chars: int = 2000
    read_permissions: tuple[str, ...] = ()
    reply_permissions: tuple[str, ...] = ()
    note: str = ""
    # direct messages: read and answered in the inbox's Messages tab
    messages: bool = False
    message_permissions: tuple[str, ...] = ()
    message_note: str = ""


LINKEDIN_MESSAGES = ("LinkedIn has no API for reading messages. Add one with Add a message, or connect the mailbox your "
                     "LinkedIn message emails go to (Integrations → Email inbox) and new messages come in by themselves. "
                     "You send the reply on LinkedIn and mark it as sent here.")

CAPABILITIES: dict[str, Capability] = {
    "facebook_page": Capability(
        "Facebook page", True, True, like=True, max_reply_chars=8000,
        read_permissions=("pages_read_engagement", "pages_read_user_content"), reply_permissions=("pages_manage_engagement",),
        note="Comments on your Page posts from the last 30 days.",
        messages=True, message_permissions=("pages_messaging",),
        message_note="Messenger conversations with your Page (needs pages_messaging, which Meta approves through "
                     "App Review). You can answer within 24 hours of their last message."),
    "instagram": Capability(
        "Instagram", True, True, max_reply_chars=2200,
        read_permissions=("instagram_manage_comments",), reply_permissions=("instagram_manage_comments",),
        note="Comments on your posts from the last 30 days and posts that tag or @mention you.",
        messages=True, message_permissions=("instagram_manage_messages",),
        message_note="Instagram direct messages (needs instagram_manage_messages, which Meta approves through App "
                     "Review). You can answer within 24 hours of their last message."),
    "threads": Capability(
        "Threads", True, True, max_reply_chars=500,
        read_permissions=("threads_read_replies",), reply_permissions=("threads_manage_replies",),
        note="Replies to your threads from the last 30 days."),
    "youtube": Capability(
        "YouTube", True, True, max_reply_chars=10000,
        read_permissions=("youtube.force-ssl",), reply_permissions=("youtube.force-ssl",),
        note="Comments on your channel's videos."),
    "bluesky": Capability("Bluesky", True, True, like=True, max_reply_chars=300,
                          note="Replies, mentions and quote posts.", messages=True, message_permissions=("direct-message",),
                          message_note="Direct messages (the app password needs \u201cAllow access to your direct "
                                       "messages\u201d)."),
    "mastodon": Capability("Mastodon", True, True, like=True, max_reply_chars=500,
                           read_permissions=("read:notifications",), reply_permissions=("write:statuses",),
                           note="Replies and mentions.", messages=True,
                           message_note="Direct messages (private mentions)."),
    "linkedin_org": Capability(
        "LinkedIn company page", True, True, max_reply_chars=1250,
        read_permissions=("r_organization_social", "r_organization_social_feed"), reply_permissions=("w_organization_social_feed",),
        note="Comments, replies and reactions on your company page posts from the last 30 days (also posts made on "
             "LinkedIn itself), plus posts that mention your page and reshares. LinkedIn doesn't share members' "
             "names with apps, so they show as LinkedIn member, and it has no API for page messages.",
        message_note=LINKEDIN_MESSAGES),
    "linkedin_person": Capability(
        "LinkedIn profile", True, False, read_permissions=("r_member_postAnalytics",),
        note="LinkedIn doesn't let apps read the comments or reactions on a personal profile's posts (only approved "
             "partners get that). It does share how many comments, reactions and reshares each post has: the Activity "
             "tab shows them as they grow, for posts published from the studio. Open the post on LinkedIn to reply.",
        message_note=LINKEDIN_MESSAGES),
    "pinterest": Capability(
        "Pinterest", False, False,
        note="Pinterest's API has no access to comments. Open each pin on Pinterest to read and answer comments."),
    "gbp": Capability("Google Business Profile", False, False,
                      note="Reviews and Q&A aren't part of the inbox yet. Answer them in Google Business Profile."),
}
SYNC_PLATFORMS = [p for p, c in CAPABILITIES.items() if c.sync]
# Activity: reactions, reshares and (LinkedIn profiles) comment / reaction counts. Shown in the Activity tab, already read: nothing to answer, no notifications.
ACTIVITY_KINDS = ("reaction", "share", "count")  # count: LinkedIn profile post counts
MESSAGE_REPLY_CHARS = {"facebook_page": 2000, "instagram": 1000, "bluesky": 1000, "mastodon": 500,
                       "linkedin_person": 8000, "linkedin_org": 8000}  # LinkedIn: answered by hand (by_hand.py)
OPEN_ONLY_PLATFORMS = ["linkedin_person", "pinterest"]

LISTENING_SOURCES: dict[str, dict] = {
    "web": {"label": "Web", "interval_minutes": 360, "needs": None},
    "news": {"label": "News", "interval_minutes": 180, "needs": None},
    "bluesky": {"label": "Bluesky search", "interval_minutes": 60, "needs": "bluesky"},
    "mastodon": {"label": "Mastodon hashtags", "interval_minutes": 60, "needs": "mastodon"},
    "youtube": {"label": "YouTube videos", "interval_minutes": 720, "needs": "youtube"},
    "instagram": {"label": "Instagram hashtags", "interval_minutes": 360, "needs": "instagram"},
}
LISTEN_REPLY_PLATFORMS = {"bluesky", "mastodon"}

_META_PAGE_STEPS = ("In your Meta app open Use cases → Manage everything on your Page → Customize and press Add next "
                    "to {perm}. Then reconnect Facebook and Instagram in Settings → Social accounts.")
_META_IG_STEPS = ("In your Meta app open Use cases → Manage messaging and content on Instagram → Customize and press Add "
                  "next to {perm}. Then reconnect Facebook and Instagram (with Instagram ticked) in Settings → Social accounts.")
_THREADS_STEPS = ("In your Meta app open Use cases → Access the Threads API → Customize and press Add next to "
                  "threads_read_replies and threads_manage_replies. Then reconnect Threads in Settings → Social accounts.")
_YT_STEPS = ("In Google Cloud open Google Auth Platform → Data access → Add or remove scopes and add "
             "https://www.googleapis.com/auth/youtube.force-ssl. Then reconnect Google in Settings → Social accounts.")
_META_MESSAGES_STEPS = ("Direct messages need {perm}. In your Meta app add it to the use case (Messenger for Pages, or "
                        "Manage messaging and content on Instagram), then request Advanced Access for it in App Review. "
                        "Once Meta approves it, reconnect Facebook and Instagram with \u201cRead and answer direct "
                        "messages\u201d ticked in Settings → Social accounts.")
_BLUESKY_CHAT_STEPS = ("On bsky.app open Settings → Privacy and security → App passwords, add a new app password with "
                       "\u201cAllow access to your direct messages\u201d ticked, then reconnect Bluesky in Settings → "
                       "Social accounts with that password.")
_MASTODON_STEPS = ("On your Mastodon server open Preferences → Development → your app, tick {perm} (and write:favourites "
                   "to like posts), save, then add the account again with the new access token.")


_LINKEDIN_STEPS = ("The company page app needs the Community Management API with {perm}. Check the app's Auth tab on "
                   "LinkedIn, then reconnect LinkedIn with Include company pages in Settings → Social accounts.")

_LINKEDIN_PROFILE_STEPS = (
    "LinkedIn gives post counts only to your company-pages LinkedIn app (the one with the Community Management API; "
    "its Auth tab must list r_member_postAnalytics). Press Turn on post counts and sign in to LinkedIn as the person "
    "of this profile: the company page keeps its permissions.")


def permission_help(platform: str, permission: str) -> str:
    if permission in ("pages_messaging", "instagram_manage_messages"):
        return _META_MESSAGES_STEPS.format(perm=permission)
    if platform == "bluesky" and permission == "direct-message":
        return _BLUESKY_CHAT_STEPS
    if platform == "linkedin_person":
        return _LINKEDIN_PROFILE_STEPS
    if platform == "linkedin_org":
        return _LINKEDIN_STEPS.format(perm=permission)
    if platform == "facebook_page":
        return _META_PAGE_STEPS.format(perm=permission)
    if platform == "instagram":
        return _META_IG_STEPS.format(perm=permission)
    if platform == "threads":
        return _THREADS_STEPS
    if platform == "youtube":
        return _YT_STEPS
    if platform == "mastodon":
        return _MASTODON_STEPS.format(perm=permission)
    return "Add the permission to the app and reconnect the account in Settings → Social accounts."


# ------------------------------------------------------------------ helpers
_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<\s*(br|/p)\s*/?>", re.I)


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = _BR.sub("\n", s)
    return html.unescape(_TAG.sub("", s)).strip()


def parse_time(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, UTC)
    s = str(v).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if re.match(r".*[+-]\d{4}$", s):  # Graph: 2026-10-01T10:00:00+0000
        s = s[:-2] + ":" + s[-2:]
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


_TRACKING = re.compile(r"^(utm_|fbclid$|gclid$|mc_cid$|mc_eid$|ref$|ref_src$|igshid$|si$)", re.I)


def normalize_url(url: str | None) -> str | None:
    """Stable form of a URL for de-duplication: lower-case host, no fragment, no tracking parameters, no trailing slash."""
    if not url:
        return None
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    if not p.scheme or not p.netloc:
        return url.strip()
    q = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)])
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.rstrip("/") or ""
    return urlunsplit((p.scheme.lower(), host, path, q, ""))


def clip(s: str | None, n: int) -> str | None:
    if s is None:
        return None
    s = s.strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"
