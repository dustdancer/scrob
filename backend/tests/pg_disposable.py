"""A throwaway PostgreSQL database with the real schema, for the tests that
need PostgreSQL. They run only with SCROB_PG_TEST_URL set to a throwaway
server, e.g. postgresql+asyncpg://user@localhost:5432/postgres; the user
needs CREATEDB.

The schema comes from the migrations, not the models' create_all: that one
does not run on Postgres (a JSON server default), and the tests check what
the migrations build (indexes, constraints)."""
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

BACKEND_DIR = Path(__file__).resolve().parents[1]


async def migrated_database(case, prefix: str):
    """(engine, Session) on a new database `<prefix>_<random>` on the server
    of SCROB_PG_TEST_URL, migrated to head. Engine and database are dropped
    through case's async cleanups (case: an IsolatedAsyncioTestCase)."""
    base = make_url(os.environ["SCROB_PG_TEST_URL"])
    case.assertEqual(base.get_backend_name(), "postgresql")
    admin = create_async_engine(base, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    case.addAsyncCleanup(admin.dispose)
    name = f"{prefix}_{uuid4().hex[:10]}"
    async with admin.connect() as c:
        await c.execute(text(f'CREATE DATABASE "{name}"'))

    async def _drop():
        async with admin.connect() as c:
            await c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))

    case.addAsyncCleanup(_drop)
    url = base.set(database=name)
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR, capture_output=True, text=True,
        env=dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False)),
    )
    case.assertEqual(done.returncode, 0, done.stdout + done.stderr)
    engine = create_async_engine(url, poolclass=NullPool)
    case.addAsyncCleanup(engine.dispose)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
