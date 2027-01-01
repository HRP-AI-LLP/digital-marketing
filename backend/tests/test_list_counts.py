"""The summary rows under lists count everything that matches, not just the page shown."""
import uuid

from app.core.db import SessionLocal, set_tenant
from app.models import Job, Post
from tests.test_content import new_org


async def test_task_counts_and_post_counts(client):
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        for i in range(3):
            s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="post.publish", status="queued", payload={}))
        s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="post.generate", status="failed", payload={}))
        for st in ("published", "published", "failed"):
            s.add(Post(id=uuid.uuid4(), organization_id=o["id"], platform="linkedin", post_type="text", status=st, meta={}))
        await s.commit()
    c = (await client.get("/jobs/counts?status=queued", headers=o["h"])).json()
    assert c["by_status"]["queued"] == 3 and c["by_status"]["failed"] == 1 and c["shown_total"] == 3
    assert list(c["by_kind"].values()) == [3]
    r = (await client.get("/content/posts?limit=1", headers=o["h"])).json()
    assert len(r["items"]) == 1 and r["total"] == 3 and r["by_status"] == {"published": 2, "failed": 1}
    assert r["by_platform"] == {"linkedin": 3}
