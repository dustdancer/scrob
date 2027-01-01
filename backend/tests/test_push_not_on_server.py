"""A full push counts titles the server does not have apart from real failures."""
import os
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")

import httpx
from sqlalchemy import select

from core import jellyfin, plex
from core.push_state import MISS
from models.base import CollectionSource, MediaType
from models.connection_push_state import ConnectionPushState
from models.connections import MediaServerConnection
from models.events import WatchEvent
from models.media import Media
from models.ratings import Rating
from models.show import Show
from routers import sync
from tests import test_push_state as base  # as a module: importing the class would run its tests here again


class NotOnServerTests(base._DB):
    _push = base.ServerPushFlowTests._push

    async def _seed(self, media_type, conn_type="emby"):
        """One watched and rated title without a known file on the server."""
        async with self.Session() as db:
            conn = MediaServerConnection(
                user_id=1, type=conn_type, name="srv", url="http://srv", token="tok",
                server_user_id="u", push_ratings=True, push_watched=True,
            )
            db.add(conn)
            media = Media(tmdb_id=603, media_type=media_type, title="Title")
            if media_type == MediaType.episode:
                show = Show(tmdb_id=700, title="Show")
                db.add(show)
                await db.flush()
                media.show_id, media.season_number, media.episode_number = show.id, 1, 2
            db.add(media)
            await db.flush()
            db.add(Rating(user_id=1, media_id=media.id, rating=8.0))
            db.add(WatchEvent(user_id=1, media_id=media.id, watched_at=datetime(2026, 1, 1),
                              completed=True, play_count=1, progress_percent=1.0))
            await db.commit()
            return conn.id

    async def _seed_season_rating(self, with_show_rating=False):
        async with self.Session() as db:
            conn = MediaServerConnection(
                user_id=1, type="plex", name="srv", url="http://srv", token="tok", push_ratings=True, push_watched=False,
            )
            media = Media(tmdb_id=700, media_type=MediaType.series, title="Show")
            db.add_all([conn, media])
            await db.flush()
            db.add(Rating(user_id=1, media_id=media.id, season_number=1, rating=8.0))
            if with_show_rating:
                db.add(Rating(user_id=1, media_id=media.id, rating=7.0))
            await db.commit()
            return conn.id

    async def _misses(self):
        async with self.Session() as db:
            return (await db.execute(
                select(ConnectionPushState).where(ConnectionPushState.item_key.startswith(MISS)))).scalars().all()

    def _assert_all_missing(self, job):
        self.assertEqual((job.stats["succeeded"], job.stats["failed"], job.stats["not_found"]), (0, 0, 2))
        self.assertEqual(job.processed_items, 2)
        self.assertEqual({w["type"] for w in job.warnings}, {"watched_lookup_failed"})

    def _assert_all_failed(self, job):
        self.assertEqual((job.stats["succeeded"], job.stats["failed"], job.stats["not_found"]), (0, 2, 0))
        self.assertEqual({w["type"] for w in job.warnings}, {"push_failed"})
        self.assertEqual({w["action"] for w in job.warnings}, {"watched", "rating"})
        self.assertTrue(all("ConnectError" in w["reason"] for w in job.warnings))

    async def _push_episode_to_silo(self, season_episodes):
        """The show is on the Silo server; season_episodes stands in for the request for its episode list."""
        cid = await self._seed(MediaType.episode, "silo")
        with patch.object(sync.silo, "build_provider_indexes", AsyncMock(return_value=({700: "s1"}, {}))), \
             patch.object(sync.silo, "_season_episode_ids", season_episodes):
            return await self._push(cid, incremental=True, source=CollectionSource.silo)

    async def test_an_episode_silo_does_not_have_is_no_failure(self):
        job = await self._push_episode_to_silo(AsyncMock(return_value={1: "e1"}))
        self.assertEqual((job.stats["succeeded"], job.stats["failed"]), (0, 0))
        self.assertGreater(job.stats["not_found"], 0)

    async def test_a_failed_silo_search_counts_as_failed(self):
        job = await self._push_episode_to_silo(AsyncMock(side_effect=sync.silo.SiloAPIError("no answer")))
        self.assertEqual((job.stats["succeeded"], job.stats["not_found"]), (0, 0))
        self.assertGreater(job.stats["failed"], 0)

    async def test_a_movie_emby_does_not_have_is_no_failure(self):
        cid = await self._seed(MediaType.movie)
        with patch.object(sync.emby, "build_tmdb_index", AsyncMock(return_value={})):
            job = await self._push(cid, incremental=True, source=CollectionSource.emby)
        self._assert_all_missing(job)
        self.assertEqual([w["action"] for w in job.warnings if w.get("action")], ["rating"])

    async def test_an_episode_emby_does_not_have_is_no_failure_on_later_runs_either(self):
        cid = await self._seed(MediaType.episode)
        find = AsyncMock(return_value=None)
        with patch.object(sync.emby, "build_tmdb_index", AsyncMock(return_value={700: "s"})), \
             patch.object(sync.emby, "find_episode_in_series", find):
            self._assert_all_missing(await self._push(cid, incremental=True, source=CollectionSource.emby))
            calls = find.await_count
            self._assert_all_missing(await self._push(cid, incremental=True, source=CollectionSource.emby))
        self.assertEqual(find.await_count, calls)

    async def test_an_unreachable_server_is_a_failure_and_no_remembered_miss(self):
        cid = await self._seed(MediaType.episode)
        with patch.object(sync.emby, "build_tmdb_index", AsyncMock(return_value={700: "s"})), \
             patch("core.jellyfin._get", AsyncMock(side_effect=httpx.ConnectError("down"))):
            job = await self._push(cid, incremental=True, source=CollectionSource.emby)
        self._assert_all_failed(job)
        self.assertEqual(await self._misses(), [])

    async def _push_to_unreachable_plex(self, cid):
        with patch("core.plex._get_tmdb_index", AsyncMock(side_effect=httpx.ConnectError("down"))):
            job = await self._push(cid, incremental=True, source=CollectionSource.plex)
        self.assertEqual(await self._misses(), [])
        return job

    async def test_a_movie_on_an_unreachable_plex_is_a_failure(self):
        self._assert_all_failed(await self._push_to_unreachable_plex(await self._seed(MediaType.movie, "plex")))

    async def test_an_episode_on_an_unreachable_plex_is_a_failure(self):
        self._assert_all_failed(await self._push_to_unreachable_plex(await self._seed(MediaType.episode, "plex")))

    async def test_a_season_on_an_unreachable_plex_is_a_failure(self):
        cid = await self._seed_season_rating()
        job = await self._push_to_unreachable_plex(cid)
        self.assertEqual((job.stats["failed"], job.stats["not_found"]), (1, 0))
        self.assertIn("ConnectError", job.warnings[0]["reason"])

    async def test_a_refused_season_rating_is_a_failure_even_if_the_show_is_rated_too(self):
        # Both ratings hang on the same media row; the show's own rating is never pushed.
        cid = await self._seed_season_rating(with_show_rating=True)
        with patch.object(sync.plex, "resolve_season_rating_key", AsyncMock(return_value="9")), \
             patch.object(sync.plex, "get_item", AsyncMock(return_value=None)), \
             patch.object(sync.plex, "set_rating", AsyncMock(return_value=False)):
            job = await self._push(cid, incremental=True, source=CollectionSource.plex)
        self.assertEqual((job.stats["failed"], job.stats["not_found"]), (1, 1))
        season = [w for w in job.warnings if w["action"] == "season_rating:1"]
        self.assertEqual([(w["type"], w["reason"]) for w in season],
                         [("push_failed", sync.UNKNOWN_PUSH_FAILURE_REASON)])

    async def test_a_title_without_a_tmdb_id_is_no_failure(self):
        cid = await self._seed(MediaType.movie)
        async with self.Session() as db:
            (await db.execute(select(Media))).scalar_one().tmdb_id = None
            await db.commit()
        with patch.object(sync.emby, "build_tmdb_index", AsyncMock(return_value={})):
            self._assert_all_missing(await self._push(cid, incremental=True, source=CollectionSource.emby))

    async def test_a_found_title_that_refuses_the_rating_stays_a_failure(self):
        cid = await self._seed(MediaType.movie)
        with patch.object(sync.emby, "build_tmdb_index", AsyncMock(return_value={603: "m"})), \
             patch.object(sync.emby, "get_items_watched_state", AsyncMock(return_value={"m": True})), \
             patch.object(sync.emby, "set_rating", AsyncMock(return_value=False)):
            job = await self._push(cid, incremental=True, source=CollectionSource.emby)
        self.assertEqual((job.stats["succeeded"], job.stats["failed"], job.stats["not_found"]), (1, 1, 0))
        self.assertEqual([w["type"] for w in job.warnings], ["push_failed"])


class StrictLookupTests(unittest.IsolatedAsyncioTestCase):
    EPISODES = {"Items": [{"Id": "e2", "IndexNumber": 2}]}
    LEAVES = {"MediaContainer": {"Metadata": [{"parentIndex": 1, "index": 2, "ratingKey": "5"}]}}

    async def test_jellyfin_reports_a_found_but_unreadable_episode(self):
        with patch("core.jellyfin._get", AsyncMock(return_value=self.EPISODES)), \
             patch("core.jellyfin.get_item", AsyncMock(return_value=None)):
            self.assertIsNone(await jellyfin.find_episode_in_series("u", "t", "s", 1, 2))
            with self.assertRaises(LookupError):
                await jellyfin.find_episode_in_series("u", "t", "s", 1, 2, strict=True)
            self.assertIsNone(await jellyfin.find_episode_in_series("u", "t", "s", 1, 9, strict=True))

    async def test_plex_reports_a_found_but_unreadable_item(self):
        index = AsyncMock(return_value={"movie": {603: "4"}, "show": {700: "3"}})
        with patch("core.plex._get_tmdb_index", index), \
             patch("core.plex._get", AsyncMock(return_value=self.LEAVES)), \
             patch("core.plex.get_item", AsyncMock(return_value=None)):
            self.assertIsNone(await plex.find_movie_by_tmdb_id("u", "t", 603))
            self.assertIsNone(await plex.find_episode_by_ids("u", "t", 700, 1, 2))
            with self.assertRaises(LookupError):
                await plex.find_movie_by_tmdb_id("u", "t", 603, strict=True)
            with self.assertRaises(LookupError):
                await plex.find_episode_by_ids("u", "t", 700, 1, 2, strict=True)
            self.assertIsNone(await plex.find_movie_by_tmdb_id("u", "t", 1, strict=True))
            self.assertIsNone(await plex.find_episode_by_ids("u", "t", 1, 1, 2, strict=True))
            self.assertIsNone(await plex.find_episode_by_ids("u", "t", 700, 1, 9, strict=True))


if __name__ == "__main__":
    unittest.main()
