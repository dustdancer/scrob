"""rated=rated|unrated: titles with or without an own rating, on My Collection
(real rows in SQLite) and Explore (local filter)."""
import math
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

from models.base import MediaType
from models.collection import Collection
from models.media import Media
from models.ratings import Rating
from models.show import Show
from models.users import User
import routers.media as media_router
from routers.media import _apply_local_filters, list_media
from routers.shows import list_shows


@compiles(JSONB, "sqlite")
def _jsonb_as_json_on_sqlite(type_, compiler, **kw):
    return "JSON"


class CollectionRatedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import models  # noqa: F401
        from models.base import Base

        self.engine = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        # SQLAlchemy's floor() for SQLite fails on NULL; PostgreSQL returns NULL.
        event.listen(self.engine.sync_engine, "connect", lambda conn, _: conn.create_function(
            "floor", 1, lambda v: None if v is None else math.floor(v)))
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.addAsyncCleanup(self.engine.dispose)
        names = ["Mine", "Review Only", "Someone Else", "Season Only", "Nothing"]
        async with self.Session() as db:
            db.add_all([User(id=i, username=f"u{i}", email=f"u{i}@x", password_hash="x", api_key=f"k{i}") for i in (1, 2)])
            for i, name in enumerate(names, start=1):
                db.add(Show(id=i, tmdb_id=100 + i, title=name))
                db.add(Media(id=i, tmdb_id=200 + i, media_type=MediaType.movie, title=name))
                db.add(Media(id=10 + i, tmdb_id=100 + i, media_type=MediaType.series, title=name))
                db.add(Media(id=20 + i, media_type=MediaType.episode, title="E1", show_id=i, season_number=1, episode_number=1))
            await db.flush()
            db.add_all([Collection(user_id=1, media_id=base + i) for i in range(1, 6) for base in (0, 20)])
            for base in (0, 10):
                db.add_all([
                    Rating(user_id=1, media_id=base + 1, rating=8),
                    Rating(user_id=1, media_id=base + 2, rating=None, review="no number"),
                    Rating(user_id=2, media_id=base + 3, rating=9),
                    Rating(user_id=1, media_id=base + 4, rating=7, season_number=1),
                ])
            await db.commit()

    async def _movies(self, **params):
        async with self.Session() as db:
            with patch("routers.media.enrich_with_state", AsyncMock()), \
                 patch("routers.media.get_user_metadata_language", AsyncMock(return_value=None)):
                out = await list_media(
                    type=MediaType.movie, db=db, current_user=SimpleNamespace(id=1), sort="title", page=1,
                    page_size=30, genre=[], year=[], watched=[], my_rating=[], in_list=None, **params,
                )
        self.assertEqual(out["total_results"], len(out["results"]))
        return sorted(r["title"] for r in out["results"])

    async def _shows(self, **params):
        async with self.Session() as db:
            with patch("routers.shows.enrich_with_state", AsyncMock()), \
                 patch("routers.shows.get_user_metadata_language", AsyncMock(return_value=None)):
                out = await list_shows(
                    db=db, current_user=SimpleNamespace(id=1), sort="title", page=1, page_size=30, genre=[],
                    year=[], status=[], watched=[], my_rating=[], in_list=None, **params,
                )
        self.assertEqual(out["total_results"], len(out["results"]))
        return sorted(r["title"] for r in out["results"])

    async def test_rated_means_an_own_number_for_the_whole_title(self):
        for listing in (self._movies, self._shows):
            self.assertEqual(await listing(rated="rated"), ["Mine"])

    async def test_unrated_is_the_exact_complement(self):
        for listing in (self._movies, self._shows):
            self.assertEqual(await listing(rated="unrated"), ["Nothing", "Review Only", "Season Only", "Someone Else"])

    async def test_a_show_known_only_to_thetvdb_is_matched_by_that_id(self):
        async with self.Session() as db:
            db.add_all([
                Show(id=6, tvdb_id=900, title="TVDB Only"),
                Media(id=16, tvdb_id=900, media_type=MediaType.series, title="TVDB Only"),
                Media(id=26, media_type=MediaType.episode, title="E1", show_id=6, season_number=1, episode_number=1),
            ])
            await db.flush()
            db.add_all([Collection(user_id=1, media_id=26), Rating(user_id=1, media_id=16, rating=6)])
            await db.commit()
        self.assertEqual(await self._shows(rated="rated"), ["Mine", "TVDB Only"])
        self.assertNotIn("TVDB Only", await self._shows(rated="unrated"))

    async def test_without_the_filter_everything_is_listed(self):
        for listing in (self._movies, self._shows):
            self.assertEqual(len(await listing()), 5)

    async def test_combines_with_the_my_rating_slider(self):
        for listing in (self._movies, self._shows):
            self.assertEqual(await listing(rated="rated", my_rating_from=9), [])
            self.assertEqual(await listing(rated="unrated", my_rating_from=5), [])


class ExploreRatedTests(unittest.IsolatedAsyncioTestCase):
    ITEMS = [{"id": 1, "user_rating": 8}, {"id": 2, "user_rating": None}, {"id": 3}]

    def test_local_filter(self):
        ids = lambda value: [i["id"] for i in _apply_local_filters(self.ITEMS, [], [], [], rated=value)]  # noqa: E731
        self.assertEqual(ids("rated"), [1])
        self.assertEqual(ids("unrated"), [2, 3])
        self.assertEqual(ids(None), [1, 2, 3])

    async def _get(self, path, user):
        from fastapi import FastAPI
        empty = SimpleNamespace(scalars=lambda: SimpleNamespace(all=list), all=list)
        app = FastAPI()
        app.include_router(media_router.router, prefix="/media")
        app.dependency_overrides[media_router.get_db] = lambda: SimpleNamespace(execute=AsyncMock(return_value=empty))
        app.dependency_overrides[media_router.get_optional_user_or_api_key] = lambda: user
        results = [{"id": 1, "title": "A", "release_date": "2020-01-01"}, {"id": 2, "title": "B", "release_date": "2020-01-01"}]
        page = {"results": results, "page": 1, "total_pages": 1, "total_results": 2}

        async def enrich(db, uid, items, *args, **kwargs):
            for item in items:
                item["user_rating"] = 8 if item["tmdb_id"] == 1 else None

        settings = SimpleNamespace(enable_logged_out_navigation=True, tmdb_api_key="k")
        with patch.object(media_router, "enrich_with_state", AsyncMock(side_effect=enrich)), \
             patch.object(media_router, "get_user_tmdb_key", AsyncMock(return_value="k")), \
             patch.object(media_router, "check_tmdb_key", lambda _key: True), \
             patch.object(media_router, "_get_global_settings", AsyncMock(return_value=settings)), \
             patch.object(media_router, "get_user_metadata_language", AsyncMock(return_value=None)), \
             patch.object(media_router.tmdb, "get_trending_movies", AsyncMock(return_value=page)), \
             patch.object(media_router.tmdb, "discover_movies", AsyncMock(return_value=page)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
                return await client.get(path)

    async def test_endpoint_filters_for_the_user_and_ignores_it_without_one(self):
        path = "/media/tmdb/list?type=movie&category=trending&rated="
        for value, user, expected in (
            ("rated", SimpleNamespace(id=7), [1]), ("unrated", SimpleNamespace(id=7), [2]), ("unrated", None, [1, 2]),
        ):
            with self.subTest(value=value, user=user):
                response = await self._get(path + value, user)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([r["tmdb_id"] for r in response.json()["results"]], expected)
        self.assertEqual((await self._get(path + "maybe", SimpleNamespace(id=7))).status_code, 422)


if __name__ == "__main__":
    unittest.main()
