"""Automatic daily database backup into DATA_DIR/backups.

Same file format as the manual download on the admin page, so every file here
can be restored there. A failed run never raises into the app: it is logged,
shown on the admin page and tried again an hour later.

The files hold every stored key and token: folder 700, files 600, and no route
serves them."""
import asyncio
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import BinaryIO, Callable

from core.backup import asyncpg_conn, verify_backup, write_backup
from core.config import settings

BACKUP_AT = time(3, 30)  # container time (TZ)
CHECK_SECONDS = 10 * 60
RETRY_SECONDS = 60 * 60
TIMEOUT_SECONDS = 2 * 60 * 60
# The embedded PostgreSQL usually shares this disk and stops when it is full.
MIN_FREE_BYTES = 512 * 1024 * 1024
_FREE_CHECK_EVERY = 16 * 1024 * 1024

_NAME = re.compile(r"scrob-daily-([0-9]{8}-[0-9]{6})\.bak")
_STAMP = "%Y%m%d-%H%M%S"

log = logging.getLogger("uvicorn.error")


def _taken_at(name: str) -> datetime | None:
    """Time in the name of one of our backups, None for any other file."""
    match = _NAME.fullmatch(name)
    if not match:
        return None
    try:
        return datetime.strptime(match[1], _STAMP)
    except ValueError:
        return None


def _list_backups(folder: Path) -> list[Path]:
    """Our finished backups, oldest first."""
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if _taken_at(p.name) and p.is_file())


def _is_future(path: Path, now: datetime) -> bool:
    """Dated after today: the clock was ahead once, or TZ moved west. Such a
    file must not count as the newest, or every look would find a backup due."""
    return _taken_at(path.name).date() > now.date()


def _newest(backups: list[Path], now: datetime) -> Path | None:
    return next((p for p in reversed(backups) if not _is_future(p, now)), None)


def is_due(now: datetime, newest: datetime | None) -> bool:
    """At most one backup per calendar day, planned for BACKUP_AT. When more
    than today's is missing, it does not wait for that time."""
    if newest and newest.date() == now.date():
        return False
    yesterday = now.date() - timedelta(days=1)
    return now.time() >= BACKUP_AT or newest is None or newest.date() != yesterday


async def dump_database(output: BinaryIO, make_spool: Callable[[], BinaryIO]) -> bool:
    """Write the backup; False if there is nothing to back up yet."""
    try:
        conn = await asyncpg_conn()
    except TimeoutError as exc:
        raise TimeoutError("the database did not answer") from exc
    try:
        if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM users)"):
            return False
        await write_backup(conn, output, make_spool)
        return True
    finally:
        await conn.close(timeout=5)  # terminates a connection that hangs


class _DiskGuard:
    """File wrapper that stops writing before the disk is full."""

    def __init__(self, file: BinaryIO, check: Callable[[], None]):
        self._file, self._check, self._unchecked = file, check, 0

    def write(self, data) -> int:
        self._unchecked += len(data)
        if self._unchecked >= _FREE_CHECK_EVERY:
            self._check()
            self._unchecked = 0
        return self._file.write(data)

    def __getattr__(self, name):
        return getattr(self._file, name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._file.close()


class DailyBackup:
    def __init__(
        self, folder: Path, keep: int, *,
        dump=dump_database,
        now: Callable[[], datetime] = datetime.now,
        free_bytes: Callable[[Path], int] = lambda folder: shutil.disk_usage(folder).free,
    ):
        self.folder, self.keep = folder, keep
        self._dump, self._now, self._free_bytes = dump, now, free_bytes
        self._error: dict | None = None

    async def tick(self) -> int:
        """Back up if today's backup is due; returns the seconds to wait until
        the next look."""
        try:
            now = self._now()
            newest = _newest(_list_backups(self.folder), now)
            if not is_due(now, _taken_at(newest.name) if newest else None):
                return CHECK_SECONDS
            path = await asyncio.wait_for(self._write(now), TIMEOUT_SECONDS)
            size = path.stat().st_size if path else 0
        except Exception as exc:
            detail = str(exc)
            if not detail and isinstance(exc, TimeoutError):
                detail = "the backup took too long"  # wait_for gives no text
            message = f"{type(exc).__name__}: {detail}"
            self._error = {"message": message, "at": self._now().astimezone().isoformat()}
            log.error("DAILY BACKUP FAILED: %s", message)
            return RETRY_SECONDS
        self._error = None
        if path is None:
            log.info("Daily backup: no accounts yet, nothing to back up")
            return RETRY_SECONDS
        log.info("Daily backup: %s (%s bytes)", path.name, size)
        self._remove_old(path)
        return CHECK_SECONDS

    async def _write(self, now: datetime) -> Path | None:
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.folder, 0o700)
        except OSError as exc:  # e.g. a mounted network share
            log.warning("Daily backup: cannot restrict access to the backup folder: %s", exc)
        for leftover in self.folder.glob("scrob-daily-*.bak.partial"):
            leftover.unlink()  # from a run that was killed
        self._check_free_space()

        path = self.folder / f"scrob-daily-{now.strftime(_STAMP)}.bak"
        partial = path.with_name(path.name + ".partial")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as file:
                if not await self._dump(_DiskGuard(file, self._check_free_space), self._make_spool):
                    return None
                file.flush()
                await asyncio.to_thread(os.fsync, file.fileno())
            await asyncio.to_thread(verify_backup, partial)
            partial.rename(path)
            return path
        finally:
            partial.unlink(missing_ok=True)

    def _make_spool(self) -> _DiskGuard:
        # In the backup folder: /tmp may be small, and this data is as secret.
        return _DiskGuard(tempfile.TemporaryFile(dir=self.folder), self._check_free_space)

    def _check_free_space(self) -> None:
        free = self._free_bytes(self.folder)
        if free < MIN_FREE_BYTES:
            raise OSError(f"only {free // 1024 ** 2} MB of free space, at least {MIN_FREE_BYTES // 1024 ** 2} MB needed")

    def _remove_old(self, newest: Path) -> None:
        """Counted, not by age: after days without a backup the old ones stay.
        Files dated in the future go first, their date says nothing."""
        try:
            now = _taken_at(newest.name)
            others = [p for p in _list_backups(self.folder) if p != newest]
            others.sort(key=lambda p: not _is_future(p, now))  # stable: else oldest first
            for path in others[:max(0, len(others) - (self.keep - 1))]:
                path.unlink()
                log.info("Daily backup: removed old %s", path.name)
        except OSError as exc:
            log.warning("Daily backup: cannot remove an old backup: %s", exc)

    def status(self) -> dict:
        error = self._error
        try:
            backups = _list_backups(self.folder)
            newest = _newest(backups, self._now())
            last = {
                "at": _taken_at(newest.name).astimezone().isoformat(),
                "size_bytes": newest.stat().st_size,
            } if newest else None
        except OSError as exc:
            backups, last = [], None
            error = error or {"message": f"{type(exc).__name__}: {exc}", "at": self._now().astimezone().isoformat()}
        return {"retention_days": self.keep, "count": len(backups), "last": last, "error": error}


daily_backup = DailyBackup(settings.data_dir / "backups", settings.backup_retention_days)
