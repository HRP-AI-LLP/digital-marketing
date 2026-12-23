"""A background job lets its database connection go before long non-database work (so Neon can't close it under
the job), without saving anything the job hasn't asked to save, and never inside an API request."""

from sqlalchemy import select, text

from app.core.db import SessionLocal, mark_job_session, release, unmark_job_session
from app.models import Organization


async def test_release_only_in_jobs_and_only_when_clean(client, admin):
    async with SessionLocal() as s:
        s.info["bypass_rls"] = True
        await s.execute(text("SELECT 1"))
        assert s.in_transaction()
        assert await release(s) is False  # not a job (an API request keeps all-or-nothing saving)
        token = mark_job_session(s)
        try:
            org = await s.scalar(select(Organization).limit(1))
            assert await release() is True and not s.in_transaction()
            assert org.name  # loaded objects stay usable after the release
            org.name = org.name + " (changed)"
            assert await release() is False  # unsaved changes: left to the job
            await s.rollback()
        finally:
            unmark_job_session(token)
    async with SessionLocal() as s:
        s.info["bypass_rls"] = True
        names = (await s.scalars(select(Organization.name))).all()
        assert not any(n.endswith("(changed)") for n in names)
    assert await release() is False  # outside a job
