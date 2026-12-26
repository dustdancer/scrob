"""GET /history/recently-unrated: finished titles without an own rating."""
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from models.base import MediaType
from models.events import WatchEvent
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
from routers.history import get_recently_unrated

DAY = datetime(2026, 1, 1)


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(type_, compiler, **kw):
    return "JSON"


class RecentlyUnratedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import models  # noqa: F401
        from models.base import Base

        self.engine = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)
        async with self.Session() as db:
            db.add_all([User(id=i, username=f"u{i}", email=f"u{i}@x", password_hash="x", api_key=f"k{i}") for i in (1, 2)])
            db.add(Show(id=1, tmdb_id=50, title="Show"))
            names = ["Twice", "Rated", "Review Only", "Other Rated", "Started", "Undated", "Other Watched"]
            for i, name in enumerate(names, start=1):
                db.add(Media(id=i, tmdb_id=100 + i, media_type=MediaType.movie, title=name))
            db.add(Media(id=8, tmdb_id=108, media_type=MediaType.episode, title="Episode", show_id=1, season_number=1, episode_number=1))
            db.add(Media(id=9, media_type=MediaType.movie, title="No Page"))
            await db.flush()

            def play(media_id, day, user_id=1, completed=True):
                when = None if day is None else DAY + timedelta(days=day)
                return WatchEvent(user_id=user_id, media_id=media_id, watched_at=when, completed=completed)

            db.add_all([
                play(1, 1), play(1, 9), play(2, 8), play(3, 7), play(4, 6), play(5, 5, completed=False),
                play(6, None), play(7, 4, user_id=2), play(8, 3), play(9, 10),
                Rating(user_id=1, media_id=2, rating=7), Rating(user_id=1, media_id=3, rating=None, review="text"),
                Rating(user_id=2, media_id=4, rating=9),
            ])
            await db.commit()

    async def _titles(self, limit=12, language=None):
        async with self.Session() as db:
            with patch("routers.history.enrich_with_state", AsyncMock()), \
                 patch("routers.history.get_user_metadata_language", AsyncMock(return_value=language)), \
                 patch("routers.history.get_media_translations", AsyncMock(return_value={1: {"title": "Zweimal"}})), \
                 patch("routers.history.get_show_translations", AsyncMock(return_value={1: {"title": "Serie"}})):
                out = await get_recently_unrated(limit=limit, db=db, current_user=SimpleNamespace(id=1))
        self.items = out["results"]
        return [i["title"] for i in out["results"]]

    async def test_finished_unrated_titles_once_and_last_watched_first(self):
        self.assertEqual(await self._titles(), ["Twice", "Review Only", "Other Rated", "Episode"])

    async def test_limit_counts_titles_after_filtering(self):
        self.assertEqual(await self._titles(limit=2), ["Twice", "Review Only"])

    async def test_a_rating_removes_the_title(self):
        async with self.Session() as db:
            db.add(Rating(user_id=1, media_id=1, rating=5))
            await db.commit()
        self.assertEqual(await self._titles(), ["Review Only", "Other Rated", "Episode"])

    async def test_titles_and_show_names_are_translated(self):
        self.assertEqual((await self._titles(language="de"))[0], "Zweimal")
        self.assertEqual(self.items[-1]["show_title"], "Serie")


if __name__ == "__main__":
    unittest.main()
