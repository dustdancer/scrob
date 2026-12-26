"""Daily automatic database backup (core/daily_backup.py) and the backup file
format it shares with the manual download (core/backup.py).

Clock, database dump and free space are handed in, so the whole sequence runs
here. DailyBackupPostgresTests needs a real server (SCROB_PG_TEST_URL):
backup -> change everything -> restore -> compare."""
import asyncio
import contextlib
import gzip
import io
import json
import os
import re
import stat
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import asyncpg
from pydantic import ValidationError

from core import backup, daily_backup
from core.config import Settings
from core.daily_backup import DailyBackup, is_due

COPY_DATA = b"PGCOPY\n\xff\r\n\x00" + b"\x00" * 8 + b"\xff\xff"
MB = 1024 * 1024


def backup_bytes(tables=("users",), present=None, data=COPY_DATA) -> bytes:
    header = json.dumps({"version": 1, "tables": list(tables)}).encode()
    raw = struct.pack(">I", len(header)) + header
    for name in tables if present is None else present:
        raw += struct.pack(">H", len(name)) + name.encode() + struct.pack(">Q", len(data)) + data
    return gzip.compress(raw)


class ConfigTests(unittest.TestCase):
    def _days(self, **env):
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("BACKUP_")}
        with patch.dict(os.environ, {**clean, **env}, clear=True):
            return Settings(_env_file=None, secret_key="x").backup_retention_days

    def test_default_is_7_days_and_the_variable_overrides_it(self):
        self.assertEqual(self._days(), 7)
        self.assertEqual(self._days(BACKUP_RETENTION_DAYS="30"), 30)
        self.assertEqual(self._days(BACKUP_RETENTION_DAYS="0"), 0)

    def test_invalid_values_are_refused_by_name(self):
        for bad in ("-1", "a week", "7.5", ""):
            with self.subTest(bad), self.assertRaisesRegex(ValidationError, "backup_retention_days"):
                self._days(BACKUP_RETENTION_DAYS=bad)


class IsDueTests(unittest.TestCase):
    def test_schedule(self):
        day = datetime(2026, 12, 24)
        cases = [
            ("first backup ever, any time", day.replace(hour=1), None, True),
            ("already one today", day.replace(hour=23), day.replace(hour=3, minute=30), False),
            ("a catch-up at night counts for the day", day.replace(hour=4), day.replace(hour=1), False),
            ("yesterday's exists, before the planned time", day.replace(hour=3, minute=29), day - timedelta(hours=20), False),
            ("yesterday's exists, planned time reached", day.replace(hour=3, minute=30), day - timedelta(hours=20), True),
            ("missed the planned time, started in the evening", day.replace(hour=20), day - timedelta(hours=20), True),
            ("missed yesterday, started before the planned time", day.replace(hour=1), day - timedelta(hours=30), True),
        ]
        for label, now, newest, expected in cases:
            with self.subTest(label):
                self.assertEqual(is_due(now, newest), expected)


class DailyBackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "data" / "backups"
        self.now = datetime(2026, 12, 24, 4, 0, 0)
        self.payload = backup_bytes()
        self.free = 10 * 1024 * MB
        self.dumps = 0

    async def _dump(self, output, make_spool):
        self.dumps += 1
        output.write(self.payload)
        return True

    def service(self, keep=7, dump=None):
        return DailyBackup(self.folder, keep, dump=dump or self._dump,
                           now=lambda: self.now, free_bytes=lambda _folder: self.free)

    def names(self):
        return sorted(p.name for p in self.folder.iterdir())

    def add(self, *names):
        self.folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (self.folder / name).write_bytes(b"old")

    async def fails(self, service, message):
        with self.assertLogs("uvicorn.error", "ERROR") as log:
            delay = await service.tick()
        self.assertIn("DAILY BACKUP FAILED", log.output[0])
        self.assertIn(message, log.output[0])
        self.assertIn(message, service.status()["error"]["message"])
        self.assertEqual(delay, daily_backup.RETRY_SECONDS)

    async def test_writes_one_backup_a_day_even_after_a_restart(self):
        with self.assertLogs("uvicorn.error", "INFO") as log:
            self.assertEqual(await self.service().tick(), daily_backup.CHECK_SECONDS)
        self.assertIn("scrob-daily-20261224-040000.bak", log.output[0])
        self.now += timedelta(hours=5)
        await self.service().tick()  # a new instance = a restarted container
        self.assertEqual(self.names(), ["scrob-daily-20261224-040000.bak"])
        self.assertEqual(self.dumps, 1)
        self.assertEqual((self.folder / self.names()[0]).read_bytes(), self.payload)
        self.now += timedelta(days=1)
        await self.service().tick()
        self.assertEqual(self.dumps, 2)

    async def test_keeps_the_newest_n_and_only_touches_its_own_files(self):
        foreign = ["scrob-20261201-033000.dump", "scrob_backup_20261201_033000.bak", "scrob-daily-2026121-033000.bak",
                   "scrob-daily-20261201-033000.bak.txt", "x-scrob-daily-20261201-033000.bak",
                   "scrob-daily-20261399-033000.bak", "notes.txt"]
        self.add(*foreign, *(f"scrob-daily-202612{d:02}-033000.bak" for d in range(14, 24)))
        (self.folder / "scrob-daily-20261101-033000.bak").mkdir()  # a folder is not ours either
        await self.service(keep=3).tick()
        kept = ["scrob-daily-20261222-033000.bak", "scrob-daily-20261223-033000.bak", "scrob-daily-20261224-040000.bak"]
        self.assertEqual(self.names(), sorted([*foreign, *kept, "scrob-daily-20261101-033000.bak"]))

    async def test_the_new_backup_survives_files_dated_in_the_future(self):
        self.add("scrob-daily-20300101-033000.bak", "scrob-daily-20300102-033000.bak")
        await self.service(keep=1).tick()
        self.assertEqual(self.names(), ["scrob-daily-20261224-040000.bak"])

    async def test_a_file_dated_in_the_future_does_not_push_out_the_real_backups(self):
        # The clock was ahead once. Seen as "newest", that file made every look
        # due, and each new backup removed one of the days before.
        real = [f"scrob-daily-202612{d:02}-033000.bak" for d in range(18, 24)]
        self.add(*real, "scrob-daily-20270601-033000.bak")
        service = self.service(keep=7)
        for _ in range(12):
            await service.tick()
            self.now += timedelta(minutes=10)
        self.assertEqual(self.dumps, 1)
        self.assertEqual(self.names(), [*real, "scrob-daily-20261224-040000.bak"])  # the wrong date went first

    async def test_a_file_dated_tomorrow_does_not_repeat_todays_backup(self):
        self.add("scrob-daily-20261225-003000.bak")  # TZ moved west
        for _ in range(3):
            await self.service().tick()
            self.now += timedelta(minutes=10)
        self.assertEqual(self.dumps, 1)

    async def test_status_does_not_show_a_date_in_the_future_as_last_backup(self):
        self.add("scrob-daily-20270601-033000.bak")
        self.assertIsNone(self.service().status()["last"])
        self.add("scrob-daily-20261223-033000.bak")
        status = self.service().status()
        self.assertTrue(status["last"]["at"].startswith("2026-12-23"))
        self.assertEqual(status["count"], 2)

    async def test_a_failed_dump_keeps_the_old_backups_and_leaves_no_file(self):
        old = [f"scrob-daily-202611{d:02}-033000.bak" for d in range(1, 10)]
        self.add(*old)

        async def broken(output, make_spool):
            output.write(b"half")
            raise ConnectionError("server closed the connection")

        await self.fails(self.service(keep=2, dump=broken), "server closed the connection")
        self.assertEqual(self.names(), old)

    async def test_an_unreadable_dump_never_becomes_a_backup(self):
        self.add("scrob-daily-20261101-033000.bak")
        for label, payload in {
            "empty": b"", "cut off": backup_bytes()[:-9], "not gzip": b"x" * 100,
            "table missing": backup_bytes(("users", "media"), present=("users",)),
            "no tables": backup_bytes(()),
            "header is no object": gzip.compress(struct.pack(">I", 2) + b"[]"),
            "table data cut off": backup_bytes(data=COPY_DATA[:-2]),
            "not COPY data": backup_bytes(data=b"x" * 30 + b"\xff\xff"),
        }.items():
            with self.subTest(label):
                self.payload = payload
                await self.fails(self.service(keep=1), "cannot be read back")
                self.assertEqual(self.names(), ["scrob-daily-20261101-033000.bak"])

    async def test_the_error_goes_away_with_the_next_good_backup(self):
        service = self.service()
        good, self.payload = self.payload, b""
        await self.fails(service, "cannot be read back")
        self.payload = good
        await service.tick()
        self.assertIsNone(service.status()["error"])

    async def test_too_little_free_space_stops_before_and_during_the_dump(self):
        self.free = daily_backup.MIN_FREE_BYTES - 1
        await self.fails(self.service(), "free space")
        self.assertEqual(self.dumps, 0)
        self.free = daily_backup.MIN_FREE_BYTES

        async def big(output, make_spool):
            with make_spool() as spool:
                self.free = 1
                for _ in range(40):
                    spool.write(b"x" * MB)
            self.fail("wrote on although the disk was nearly full")

        await self.fails(self.service(dump=big), "free space")
        self.assertEqual(self.names(), [])

    async def test_an_unusable_folder_is_reported_not_raised(self):
        self.folder.parent.mkdir(parents=True)
        self.folder.write_text("a file where the folder should be")
        service = self.service()
        await self.fails(service, "")
        self.assertEqual(service.status()["count"], 0)

    async def test_a_dump_that_hangs_is_given_up(self):
        async def hangs(output, make_spool):
            await asyncio.sleep(60)

        with patch.object(daily_backup, "TIMEOUT_SECONDS", 0.05):
            await self.fails(self.service(dump=hangs), "TimeoutError: the backup took too long")
        self.assertEqual(self.names(), [])

    async def test_a_database_that_does_not_answer_is_named(self):
        # asyncpg's own time limit has no text either.
        with patch.object(daily_backup, "asyncpg_conn", AsyncMock(side_effect=TimeoutError())):
            await self.fails(self.service(dump=daily_backup.dump_database),
                             "TimeoutError: the database did not answer")

    async def test_stopping_scrob_mid_dump_leaves_no_partial_file(self):
        started = asyncio.Event()

        async def slow(output, make_spool):
            started.set()
            await asyncio.sleep(60)

        task = asyncio.create_task(self.service(dump=slow).tick())
        await asyncio.wait_for(started.wait(), 5)
        self.assertTrue(self.names()[0].endswith(".partial"))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.names(), [])

    async def test_a_partial_file_of_a_killed_run_is_cleared(self):
        self.add("scrob-daily-20261223-033000.bak.partial", "other.partial")
        await self.service().tick()
        self.assertEqual(self.names(), ["other.partial", "scrob-daily-20261224-040000.bak"])

    async def test_an_empty_instance_is_not_backed_up(self):
        """After a lost database, empty backups must not push out the good ones."""
        self.add("scrob-daily-20261101-033000.bak")

        async def empty(output, make_spool):
            return False

        service = self.service(keep=1, dump=empty)
        self.assertEqual(await service.tick(), daily_backup.RETRY_SECONDS)
        self.assertEqual(self.names(), ["scrob-daily-20261101-033000.bak"])
        self.assertIsNone(service.status()["error"])

    async def test_an_old_backup_that_cannot_be_deleted_is_no_failure(self):
        self.add("scrob-daily-20261101-033000.bak")
        real = Path.unlink

        def unlink(path, *args, **kwargs):
            if "20261101" in path.name:
                raise PermissionError("locked")
            return real(path, *args, **kwargs)

        service = self.service(keep=1)
        with patch.object(Path, "unlink", unlink), self.assertLogs("uvicorn.error", "WARNING") as log:
            self.assertEqual(await service.tick(), daily_backup.CHECK_SECONDS)
        self.assertIn("locked", "".join(log.output))
        self.assertIsNone(service.status()["error"])
        self.assertIn("scrob-daily-20261224-040000.bak", self.names())

    async def test_a_folder_that_refuses_chmod_is_only_a_warning(self):
        with patch.object(daily_backup.os, "chmod", side_effect=PermissionError("not permitted")), \
                self.assertLogs("uvicorn.error", "WARNING") as log:
            await self.service().tick()
        self.assertIn("not permitted", "".join(log.output))
        self.assertEqual(len(self.names()), 1)

    async def test_file_and_folder_modes(self):
        """The modes asked for; Windows ignores them, Linux applies them."""
        real, opened = os.open, []

        def spy(path, flags, mode=0o777, **kwargs):
            opened.append((str(path), flags, mode))
            return real(path, flags, mode, **kwargs)

        with patch.object(daily_backup.os, "open", spy), patch.object(daily_backup.os, "chmod") as chmod:
            await self.service().tick()
        chmod.assert_called_once_with(self.folder, 0o700)
        partial = [o for o in opened if o[0].endswith(".partial")]
        self.assertEqual([mode for _, _, mode in partial], [0o600])
        self.assertTrue(partial[0][1] & os.O_EXCL)

    @unittest.skipIf(sys.platform == "win32", "POSIX modes")
    async def test_file_and_folder_modes_on_disk(self):
        await self.service().tick()
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.folder / self.names()[0]).stat().st_mode), 0o600)

    async def test_status(self):
        service = self.service(keep=30)
        self.assertEqual(service.status(), {"retention_days": 30, "count": 0, "last": None, "error": None})
        self.add("scrob-daily-20261220-033000.bak", "notes.txt")
        await service.tick()
        status = service.status()
        self.assertEqual(status["count"], 2)
        self.assertEqual(status["last"]["size_bytes"], len(self.payload))
        self.assertEqual(datetime.fromisoformat(status["last"]["at"]), self.now.astimezone())
        self.assertIsNone(status["error"])

    async def test_status_of_an_unreadable_folder(self):
        with patch.object(daily_backup, "_list_backups", side_effect=PermissionError("denied")):
            status = self.service().status()
        self.assertEqual((status["count"], status["last"]), (0, None))
        self.assertIn("denied", status["error"]["message"])


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_runs_shortly_after_the_start_and_then_waits_what_tick_says(self):
        import main

        service = AsyncMock(keep=7)
        service.tick.return_value = 77
        sleep = AsyncMock(side_effect=[None, None, asyncio.CancelledError])
        with patch.object(main.asyncio, "sleep", sleep), self.assertRaises(asyncio.CancelledError):
            await main._daily_backup_scheduler(service)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [120, 77, 77])
        self.assertEqual(service.tick.await_count, 2)

    async def test_zero_days_switches_it_off(self):
        import main

        service = AsyncMock(keep=0)
        with patch.object(main.asyncio, "sleep", AsyncMock(side_effect=AssertionError("still running"))):
            await main._daily_backup_scheduler(service)
        service.tick.assert_not_awaited()

    def test_the_lifespan_starts_it(self):
        source = Path(daily_backup.__file__).parents[1].joinpath("main.py").read_text(encoding="utf-8")
        self.assertIn("asyncio.create_task(_daily_backup_scheduler())", source)
        self.assertIn("daily_backup_task.cancel()", source)


class StatusEndpointTests(unittest.TestCase):
    def test_only_admins_see_the_status(self):
        from dependencies import require_admin
        from routers import admin

        route = next(r for r in admin.router.routes if r.path == "/backup/daily")
        self.assertIn(require_admin, [d.call for d in route.dependant.dependencies])

    def test_no_route_hands_out_the_backup_folder(self):
        import main

        mounted = [r for r in main.app.routes if type(r).__name__ == "Mount"]
        self.assertEqual(mounted, [])


class ConnectOptionsTests(unittest.TestCase):
    def test_password_with_url_characters(self):
        options = backup.connect_options("postgresql+asyncpg://scrob:pa/ss#1@db:5433/scrob")
        self.assertEqual(options, {"user": "scrob", "password": "pa/ss#1", "host": "db", "port": 5433, "database": "scrob"})

    def test_engine_options_in_the_url(self):
        options = backup.connect_options("postgresql+asyncpg://u@db/x?ssl=require&prepared_statement_cache_size=0")
        self.assertEqual(options, {"user": "u", "host": "db", "database": "x", "ssl": "require"})


class RestoreInputTests(unittest.IsolatedAsyncioTestCase):
    async def test_damaged_files_are_refused_before_the_database_is_touched(self):
        connect = AsyncMock()
        for label, content in {
            "not gzip": b"nope", "cut off": backup_bytes()[:-9], "empty": gzip.compress(b""),
            "header is no object": gzip.compress(struct.pack(">I", 2) + b"[]"),
            "columns are no object": gzip.compress(struct.pack(">I", 27) + b'{"tables":[],"columns":[1]}'),
            "table data shorter than announced": gzip.compress(gzip.decompress(backup_bytes())[:-3]),
            "a listed table has no data": backup_bytes(("users", "ratings"), present=("users",)),
            "data of a table that is not listed": backup_bytes(("users",), present=("users", "ratings")),
        }.items():
            with self.subTest(label), patch.object(backup, "asyncpg_conn", connect), \
                    self.assertRaisesRegex(ValueError, "Invalid backup file"):
                await backup.restore_backup(content)
        connect.assert_not_awaited()


class _RefusingConnection:
    """A database that knows the table users and fails with `error` while restoring."""

    def __init__(self, error):
        self.error = error

    async def fetch(self, query):
        return [{"tablename": "users"}] if "pg_tables" in query else []

    @contextlib.asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, *_args):
        raise self.error

    async def close(self):
        pass


class RestoreErrorTests(unittest.IsolatedAsyncioTestCase):
    async def message(self, error):
        with patch.object(backup, "asyncpg_conn", AsyncMock(return_value=_RefusingConnection(error))), \
                self.assertRaises(ValueError) as caught:
            await backup.restore_backup(backup_bytes())
        self.assertIn("nothing was changed", str(caught.exception))
        self.assertIn(error.args[0], str(caught.exception))
        return str(caught.exception)

    async def test_only_data_that_does_not_fit_points_to_the_scrob_version(self):
        for error in (asyncpg.NotNullViolationError("null value"), asyncpg.BadCopyFileFormatError("row field count")):
            with self.subTest(type(error).__name__):
                self.assertIn("the Scrob version that made it", await self.message(error))
        for error in (asyncpg.DeadlockDetectedError("deadlock detected"), asyncpg.DiskFullError("no space left"),
                      asyncpg.AdminShutdownError("shutting down"), asyncpg.InsufficientPrivilegeError("denied")):
            with self.subTest(type(error).__name__):
                message = await self.message(error)
                self.assertNotIn("version", message)
                self.assertIn("try again", message)


@unittest.skipUnless(os.environ.get("SCROB_PG_TEST_URL"), "needs PostgreSQL (SCROB_PG_TEST_URL)")
class DailyBackupPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from tests.pg_disposable import migrated_database

        self.engine, self.Session = await migrated_database(self, "scrob_backup")
        url = self.engine.url.render_as_string(hide_password=False)
        patcher = patch.object(backup.settings, "database_url", url)
        patcher.start()
        self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "backups"
        self.service = DailyBackup(self.folder, 7, now=lambda: datetime(2026, 12, 24, 4), free_bytes=lambda _f: 1 << 40)

    async def sql(self, statement):
        from sqlalchemy import text

        async with self.engine.begin() as c:
            result = await c.execute(text(statement))
            return [tuple(r) for r in result] if result.returns_rows else None

    async def contents(self):
        tables = [r[0] for r in await self.sql(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename != 'alembic_version' ORDER BY 1")]
        return {t: await self.sql(f'SELECT x::text FROM "{t}" x ORDER BY 1') for t in tables}

    async def add_user(self, name):
        from models.users import User, UserSettings

        async with self.Session() as db:
            user = User(email=f"{name}@example.org", username=name, password_hash="x", api_key=name)
            db.add(user)
            await db.flush()
            db.add(UserSettings(user_id=user.id))
            await db.commit()

    async def seed(self):
        await self.add_user("éñï")
        await self.add_user("b")

    async def one_backup(self) -> bytes:
        await self.service.tick()
        self.assertIsNone(self.service.status()["error"])
        (path,) = self.folder.iterdir()
        return path.read_bytes()

    async def test_backup_change_restore_compare(self):
        await self.seed()
        before = await self.contents()
        self.assertEqual(len(before["user_settings"]), 2)
        content = await self.one_backup()

        await self.sql("DELETE FROM users WHERE username = 'b'")
        await self.sql("UPDATE users SET email = 'changed@example.org' WHERE username != 'b'")
        await self.add_user("new")
        self.assertNotEqual(await self.contents(), before)

        await backup.restore_backup(content)
        self.assertEqual(await self.contents(), before)
        # Sequences were reset as well: a new row gets a free id.
        await self.add_user("n2")

    async def test_the_manual_download_uses_the_same_format(self):
        from routers import admin
        from sqlalchemy import text

        await self.seed()
        before = await self.contents()
        write = admin.write_backup

        async def checked_write(*args):
            # An open login session keeps a lock on users: a restore would wait
            # for it while this download waits for the restore, forever.
            self.assertFalse(db.in_transaction())
            await write(*args)

        async with self.Session() as db:
            await db.execute(text("SELECT id FROM users"))  # as require_admin does
            with patch.object(admin, "write_backup", checked_write):
                response = await admin.backup_database(db, None)
        self.assertRegex(response.headers["content-disposition"], r'filename="scrob_backup_\d{8}_\d{6}\.bak"')
        await self.sql("DELETE FROM users")
        await backup.restore_backup(response.body)
        self.assertEqual(await self.contents(), before)

    async def test_a_backup_from_before_a_column_was_added_still_restores(self):
        await self.seed()
        content = await self.one_backup()
        await self.sql("ALTER TABLE users ADD COLUMN added_later integer NOT NULL DEFAULT 5")
        await self.sql("DELETE FROM users WHERE username = 'b'")
        await backup.restore_backup(content)
        self.assertEqual(await self.sql("SELECT username, added_later FROM users ORDER BY id"), [("éñï", 5), ("b", 5)])

    async def test_a_backup_with_an_unknown_column_changes_nothing(self):
        await self.seed()
        await self.sql("ALTER TABLE users ADD COLUMN newer_version integer")
        content = await self.one_backup()
        await self.sql("ALTER TABLE users DROP COLUMN newer_version")
        await self.sql("UPDATE users SET email = username")
        before = await self.contents()
        with self.assertRaisesRegex(ValueError, "users.newer_version"):
            await backup.restore_backup(content)
        self.assertEqual(await self.contents(), before)

    async def test_a_backup_with_an_unknown_table_changes_nothing(self):
        await self.seed()
        await self.sql("CREATE TABLE newer_version (id integer)")
        content = await self.one_backup()
        await self.sql("DROP TABLE newer_version")
        await self.sql("UPDATE users SET email = username")
        before = await self.contents()
        with self.assertRaisesRegex(ValueError, "no table newer_version"):
            await backup.restore_backup(content)
        self.assertEqual(await self.contents(), before)

    async def test_a_backup_the_database_refuses_changes_nothing_and_quotes_no_row(self):
        await self.seed()
        content = await self.one_backup()
        await self.sql("DELETE FROM users WHERE username = 'b'")
        await self.sql("ALTER TABLE users ADD COLUMN required_later integer NOT NULL DEFAULT 5")
        await self.sql("ALTER TABLE users ALTER COLUMN required_later DROP DEFAULT")
        before = await self.contents()
        with self.assertRaisesRegex(ValueError, "refused this backup, nothing was changed.*required_later") as caught:
            await backup.restore_backup(content)
        self.assertNotIn("Failing row", str(caught.exception))
        self.assertEqual(await self.contents(), before)

    async def test_backups_without_column_names_still_restore(self):
        """Files written before this feature."""
        await self.seed()
        before = await self.contents()
        raw = gzip.decompress(await self.one_backup())
        size = struct.unpack_from(">I", raw)[0]
        header = json.loads(raw[4:4 + size])
        del header["columns"]
        old = json.dumps(header).encode()
        await self.sql("DELETE FROM users")
        await backup.restore_backup(gzip.compress(struct.pack(">I", len(old)) + old + raw[4 + size:]))
        self.assertEqual(await self.contents(), before)

    async def test_all_tables_come_from_one_moment(self):
        """A user added while the dump runs is in no table of the backup."""
        await self.seed()
        done = []

        def make_spool():
            spool = io.BytesIO()
            done.append(spool)
            return spool

        conn = await backup.asyncpg_conn()
        try:
            real = conn.copy_from_table

            async def copy(table, **kwargs):
                if len(done) == 1:
                    await self.add_user("c")
                return await real(table, **kwargs)

            out = io.BytesIO()
            with patch.object(type(conn), "copy_from_table", lambda _self, table, **kw: copy(table, **kw)):
                await backup.write_backup(conn, out, make_spool)
        finally:
            await conn.close()
        await backup.restore_backup(out.getvalue())
        self.assertEqual(await self.sql("SELECT count(*) FROM users"), [(2,)])

    async def test_a_backup_during_a_restore_waits_for_it(self):
        """TRUNCATE ignores snapshots: without waiting, the tables looked empty."""
        await self.seed()
        content = await self.one_backup()
        out, tasks = io.BytesIO(), []

        async def download():
            conn = await backup.asyncpg_conn()
            try:
                await backup.write_backup(conn, out)
            finally:
                await conn.close()

        real = asyncpg.Connection.copy_to_table

        async def copy(conn, *args, **kwargs):
            if not tasks:  # the tables are empty at this point
                tasks.append(asyncio.create_task(download()))
                await asyncio.sleep(0.5)
                self.assertFalse(tasks[0].done())
            return await real(conn, *args, **kwargs)

        with patch.object(asyncpg.Connection, "copy_to_table", copy):
            await backup.restore_backup(content)
        await asyncio.wait_for(tasks[0], 20)
        await self.sql("DELETE FROM users")
        await backup.restore_backup(out.getvalue())
        self.assertEqual(await self.sql("SELECT count(*) FROM users"), [(2,)])

    async def test_a_restore_during_a_backup_waits_for_it(self):
        await self.seed()
        content = await self.one_backup()
        tasks = []

        def make_spool():
            if not tasks:
                tasks.append(asyncio.create_task(backup.restore_backup(content)))
            return io.BytesIO()

        out = io.BytesIO()
        conn = await backup.asyncpg_conn()
        try:
            await backup.write_backup(conn, out, make_spool)
            await asyncio.sleep(0.5)
            self.assertFalse(tasks[0].done())
        finally:
            await conn.close()
        await asyncio.wait_for(tasks[0], 20)
        await backup.restore_backup(out.getvalue())
        self.assertEqual(await self.sql("SELECT count(*) FROM users"), [(2,)])

    async def test_an_instance_without_accounts_is_skipped(self):
        await self.service.tick()
        self.assertEqual(self.service.status(), {"retention_days": 7, "count": 0, "last": None, "error": None})

    async def test_an_unreachable_database_is_reported_without_the_password(self):
        with patch.object(backup.settings, "database_url", "postgresql+asyncpg://u:geh/eim@127.0.0.1:1/x"), \
                self.assertLogs("uvicorn.error", "ERROR") as log:
            await self.service.tick()
        self.assertNotRegex("".join(log.output) + str(self.service.status()), re.compile("geh|eim"))
        self.assertIsNotNone(self.service.status()["error"])
