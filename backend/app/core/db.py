"""Database engine and tenant-aware sessions.

Every transaction sets two PostgreSQL settings that the row-level-security policies read:
  app.org_id      -> the current tenant (organization) id
  app.bypass_rls  -> 'on' only for platform-level operations (login lookup, tenant admin)
"""

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

_s = get_settings()
engine = (
    create_async_engine(_s.database_url, poolclass=NullPool)
    if _s.db_null_pool
    else create_async_engine(_s.database_url, pool_pre_ping=True, pool_size=_s.db_pool_size, max_overflow=5,
                             pool_recycle=1800,
                             # a query to a remote database whose connection dropped silently would otherwise wait
                             # for ever (seen with Neon): give up after 3 minutes and let the task retry
                             connect_args={"command_timeout": 180} if "asyncpg" in _s.database_url else {})
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


@event.listens_for(Session, "after_begin")
def _apply_tenant_context(session: Session, transaction, connection) -> None:
    org_id = session.info.get("org_id")
    bypass = "on" if session.info.get("bypass_rls") else "off"
    connection.execute(
        text("SELECT set_config('app.org_id', :org, true), set_config('app.bypass_rls', :bypass, true)"),
        {"org": str(org_id) if org_id else "", "bypass": bypass},
    )


def set_tenant(session: AsyncSession, org_id: UUID | None) -> None:
    """Scope the session to one organization. Applies from the next transaction."""
    session.info["org_id"] = org_id
    session.info["bypass_rls"] = False


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


def platform_session() -> AsyncSession:
    """Session that bypasses tenant isolation. Use only for platform-level work."""
    session = SessionLocal()
    session.info["bypass_rls"] = True
    return session


# ----------------------------------------------------------------------------- long work inside a background job
# A job's session keeps its connection while a transaction is open. During minutes of work that don't touch the
# database (an AI call, a voice-over, rendering a video) that connection sits idle in a transaction, and Neon closes
# it (it also lets the database sleep after a few idle minutes): the next query then fails with "connection is
# closed". Before such work, release() ends the open transaction so the connection goes back to the pool; the next
# query takes a fresh, checked one. Only in background jobs (an API request keeps all-or-nothing saving), and only
# when nothing is waiting to be saved.
import contextvars  # noqa: E402
import logging  # noqa: E402

_job_session: contextvars.ContextVar[AsyncSession | None] = contextvars.ContextVar("job_session", default=None)


def mark_job_session(session: AsyncSession) -> contextvars.Token:
    session.info["job"] = True
    return _job_session.set(session)


def unmark_job_session(token: contextvars.Token) -> None:
    _job_session.reset(token)


async def release(session: AsyncSession | None = None) -> bool:
    """End the job session's open transaction before long non-database work. Returns True when it did."""
    s = session if session is not None else _job_session.get()
    if s is None or not s.info.get("job") or not s.in_transaction():
        return False
    if s.new or s.dirty or s.deleted:  # unsaved changes: the caller decides when they're saved
        return False
    lock = s.info.setdefault("release_lock", __import__("asyncio").Lock())
    if lock.locked():
        return False
    async with lock:
        try:
            await s.commit()  # expire_on_commit=False: loaded objects stay usable
            return True
        except Exception as e:  # noqa: BLE001 - never fail the work over this
            logging.getLogger("db").warning("couldn't release the job's connection: %s", e)
            return False
