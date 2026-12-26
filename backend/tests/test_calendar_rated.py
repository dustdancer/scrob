"""Calendar entries carry the live collected, watched and rated flags of the current user."""
import os
import unittest

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from models.base import MediaType
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
from routers.calendar import _resolve_watch_status


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(type_, compiler, **kw):
    return "JSON"


class CalendarRatedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import models  # noqa: F401
        from models.base import Base

        self.engine = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as db:
            db.add_all([User(id=i, username=f"u{i}", email=f"u{i}@x", password_hash="x", api_key=f"k{i}") for i in (1, 2)])
            db.add(Show(id=1, tmdb_id=50, title="Show"))
            for n in range(1, 6):
                db.add(Media(id=n, tmdb_id=100 + n, media_type=MediaType.episode, title=f"E{n}",
                             show_id=1, season_number=1, episode_number=n))
            await db.flush()
            db.add_all([
                Rating(user_id=1, media_id=1, rating=7),
                Rating(user_id=1, media_id=2, rating=None, review="text"),
                Rating(user_id=2, media_id=3, rating=9),
                Rating(user_id=1, media_id=4, rating=8, season_number=1),
            ])
            await db.commit()

    async def _rated(self, entries):
        async with self.Session() as db:
            await _resolve_watch_status(db, 1, entries)
        return [e["rated"] for e in entries]

    async def test_only_an_own_rating_of_the_episode_itself_counts(self):
        entries = [{"show_id": 1, "season_number": 1, "episode_number": n} for n in range(1, 6)]
        # own number, review only, other user, season rating, nothing
        self.assertEqual(await self._rated(entries), [True, False, False, False, False])

    async def test_episode_unknown_to_the_library_is_not_rated(self):
        self.assertEqual(await self._rated([{"show_id": 1, "season_number": 9, "episode_number": 9}]), [False])

    async def test_entries_without_a_local_show_are_not_rated(self):
        self.assertEqual(await self._rated([{"show_id": None, "season_number": 1, "episode_number": 1}]), [False])
