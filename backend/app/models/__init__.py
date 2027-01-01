from app.models.base import Base
from app.models.identity import (
    AuditLog,
    Membership,
    MembershipRole,
    Organization,
    Permission,
    RefreshToken,
    Role,
    RolePermission,
    User,
)

from app.models.marketing import (  # noqa: E402
    AnalyticsSnapshot, BrandProfile, Campaign, CompanyEntity, CompanyProfile, Competitor, ContentPillar,
    Job, KnowledgeChunk, KnowledgeDocument, KnowledgeSource, LlmUsage, MediaAsset, ModelStatus, Notification,
    NotificationPref, OAuthState, Opportunity, Post, PostActivity, PostMetric, PresenceAudit,
    ProviderConfig, Schedule, SeoArticle, SocialAccount, TaskRoute,
)

# Tables isolated by PostgreSQL row-level security on organization_id.
TENANT_TABLES = ["roles", "role_permissions", "memberships", "membership_roles", "audit_logs"]
TENANT_TABLES_V2 = [
    "provider_configs", "task_routes", "llm_usage", "social_accounts", "brand_profiles",
    "knowledge_sources", "knowledge_documents", "knowledge_chunks", "company_profiles",
    "company_entities", "competitors", "presence_audits", "opportunities", "content_pillars",
    "campaigns", "schedules", "posts", "post_activities", "media_assets", "post_metrics",
    "notifications", "notification_prefs", "seo_articles", "analytics_snapshots", "jobs",
]
TENANT_TABLES_V3 = ["model_status"]

from app.models.analytics_ext import (  # noqa: E402
    TENANT_TABLES_ANALYTICS, AccountMetric, AnalyticsReport, CompetitorMetric, Recommendation, ReportSchedule,
)
from app.models.inbox import InboxItem, InboxSettings  # noqa: E402

TENANT_TABLES_INBOX = ["inbox_items", "inbox_settings"]

__all__ = [
    "Base",
    "AuditLog",
    "Membership",
    "MembershipRole",
    "Organization",
    "Permission",
    "RefreshToken",
    "Role",
    "RolePermission",
    "User",
    "TENANT_TABLES",
]

from app.models.research import IdeaBrief, ResearchRun, ResearchSettings, ResearchSource  # noqa: E402

TENANT_TABLES_RESEARCH = ["research_settings", "research_runs", "research_sources", "idea_briefs"]

from app.models.site import SitePublication, SiteRedirect  # noqa: E402

TENANT_TABLES_SITE = ["site_publications", "site_redirects"]
from app.models.presence import TENANT_TABLES_PRESENCE, PresenceRun, PresenceSuggestion  # noqa: E402
from app.models.aivis import AivisAnswer, AivisPrompt, AivisRun, AivisSettings  # noqa: E402

TENANT_TABLES_AIVIS = ["aivis_settings", "aivis_prompts", "aivis_runs", "aivis_answers"]
from app.models.listening import (  # noqa: E402
    TENANT_TABLES_LISTENING, ListeningMention, ListeningQuery, ListeningSettings,
)
from app.models.siteaudit import SiteAuditIssue, SiteAuditPage, SiteAuditRun, SiteAuditSettings  # noqa: E402

TENANT_TABLES_SITEAUDIT = ["site_audit_settings", "site_audit_runs", "site_audit_pages", "site_audit_issues"]
from app.models.keywords import (  # noqa: E402
    TENANT_TABLES_KEYWORDS, KeywordCache, KeywordList, KeywordReport, KeywordSettings, ProviderSpend, RankCheck,
    TrackedKeyword,
)
from app.models.networks import DesignConnection, LinkPage, LinkPageStat  # noqa: E402

TENANT_TABLES_NETWORKS = ["link_pages", "link_page_stats", "design_connections"]
from app.models.system import BackupRun, DowntimePeriod, SystemState, UiTranslation  # noqa: E402,F401
from app.models.links import LinkClick, TrackedLink  # noqa: E402,F401

TENANT_TABLES_LINKS = ["tracked_links", "link_clicks"]
from app.models.connections import TENANT_TABLES_CONNECTIONS, ApiToken, Webhook, WebhookDelivery  # noqa: E402,F401
from app.models.collab import TENANT_TABLES_COLLAB, PostComment, PostVersion, SavedReply  # noqa: E402,F401
from app.models.experiments import TENANT_TABLES_EXPERIMENTS, Experiment, ExperimentPost  # noqa: E402,F401
from app.models.academy import TENANT_TABLES_ACADEMY, Course  # noqa: E402,F401
from app.models.privacy import TENANT_TABLES_PRIVACY, BreachIncident, PrivacyRequest, PrivacySettings  # noqa: E402,F401
from app.models.launches import TENANT_TABLES_LAUNCHES, Launch, ReviewInvite  # noqa: E402,F401
from app.models.voice import TENANT_TABLES_VOICE, VoiceProfile  # noqa: E402,F401

from app.core import field_crypto as _field_crypto  # noqa: E402

_field_crypto.setup()  # private personal data is encrypted at rest (see core/field_crypto.py)
from app.models.kids import TENANT_TABLES_KIDS, KidsCharacter, KidsEpisode, KidsSeries  # noqa: E402,F401
