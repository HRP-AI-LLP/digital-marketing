"""Background modules. Importing a module registers its job handlers (@handler),
periodic tasks (@periodic) and connection testers (@tester)."""

import importlib

MODULES = [
    "app.modules.notifications",
    "app.modules.intelligence",
    "app.modules.content",
    "app.modules.publishing",
    "app.modules.media",
    "app.modules.seo",
    "app.modules.site_publish",
    "app.modules.analytics",
    "app.modules.analytics_growth",
    "app.modules.ai_models",
    "app.modules.inbox",
    "app.modules.research",
    "app.modules.presence", "app.modules.aivis", "app.modules.listening", "app.modules.siteaudit", "app.modules.keywords", "app.modules.networks",
    "app.modules.webhooks", "app.modules.scheduling", "app.modules.experiments", "app.modules.security", "app.modules.academy", "app.modules.kids", "app.modules.voices", "app.modules.model3d", "app.modules.products", "app.modules.offerings", "app.modules.privacy", "app.modules.launches",
    "app.modules.cloud_sync",
]


def load_all() -> None:
    for m in MODULES:
        importlib.import_module(m)
