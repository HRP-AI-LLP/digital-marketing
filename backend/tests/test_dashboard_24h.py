"""Dashboard periods: Today (since midnight) and the last 24 hours (rolling, compared with the 24 hours before)."""
import uuid
from datetime import UTC, datetime, timedelta

from app.models import Post
from tests.test_content import add, mk_account, new_org


async def test_last_24_hours_and_today(client):
    o = await new_org(client)
    acc = await mk_account(o["id"], "linkedin_person")
    now = datetime.now(UTC)
    for hours_ago in (2, 20, 30, 60):
        await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform=acc.platform,
                                status="published", post_type="text", text="x", hashtags=[], media_ids=[], qa={}, meta={},
                                published_at=now - timedelta(hours=hours_ago), external_id=str(hours_ago)))
    d = (await client.get("/dashboard/insights?days=1&hours=24", headers=o["h"])).json()
    k = {x["key"]: x for x in d["kpis"]}
    assert d["period"]["hours"] == 24 and k["published"]["value"] == 2 and k["published"]["previous"] == 1
    t = (await client.get("/dashboard/insights?days=1", headers=o["h"])).json()
    assert t["period"]["days"] == 1 and t["period"]["hours"] is None
