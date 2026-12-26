import asyncio
import gzip
import io
import json
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Callable

import asyncpg
from sqlalchemy.engine import make_url

from core.config import settings

# Every binary COPY stream starts with this signature and ends with a field
# count of -1 (PostgreSQL docs, COPY, "Binary Format").
_COPY_SIGNATURE = b"PGCOPY\n\xff\r\n\x00"
_COPY_TRAILER = b"\xff\xff"
_CHUNK = 1024 * 1024
_USE_SAME_VERSION = "Restore it into the Scrob version that made it, then update."
# SQLSTATE classes: data exception, integrity constraint violation.
_DATA_DOES_NOT_FIT = ("22", "23")


def _topological_sort(tables: list[str], edges: list[tuple[str, str]]) -> list[str]:
    deps: dict[str, set[str]] = {t: set() for t in tables}
    for child, parent in edges:
        if child in deps and parent in deps:
            deps[child].add(parent)
    result: list[str] = []
    seen: set[str] = set()

    def visit(t: str) -> None:
        if t in seen:
            return
        seen.add(t)
        for p in deps.get(t, set()):
            visit(p)
        result.append(t)

    for t in tables:
        visit(t)
    return result


def connect_options(db_url: str) -> dict:
    """Keyword arguments for asyncpg.connect, read from the URL the way the
    app's own engine reads it. Handing asyncpg the URL as a string fails on
    passwords with / or #, with a part of the password in the error message."""
    url = make_url(db_url)
    options = {**url.translate_connect_args(username="user"), **url.query}
    for name in ("prepared_statement_cache_size", "prepared_statement_name_func"):
        options.pop(name, None)  # SQLAlchemy's own options, unknown to asyncpg
    return options


async def asyncpg_conn() -> asyncpg.Connection:
    return await asyncpg.connect(**connect_options(settings.db_url))


# ── File format ──────────────────────────────────────────────────────────────
# gzip of: header length (>I), JSON header, then for every table: name length
# (>H), name, data length (>Q), binary COPY data.

def _append_table(gz: gzip.GzipFile, table: str, data: BinaryIO) -> None:
    size = data.seek(0, io.SEEK_END)
    data.seek(0)
    name = table.encode()
    gz.write(struct.pack(">H", len(name)))
    gz.write(name)
    gz.write(struct.pack(">Q", size))
    while chunk := data.read(_CHUNK):
        gz.write(chunk)


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("the file ends too early")
    return data


def _read_header(stream: BinaryIO) -> dict:
    header = json.loads(_read_exact(stream, struct.unpack(">I", _read_exact(stream, 4))[0]))
    if not isinstance(header, dict) or not isinstance(header.get("tables"), list) \
            or not isinstance(header.get("columns", {}), dict):
        raise ValueError("the header is damaged")
    return header


def _read_table_start(stream: BinaryIO) -> tuple[str, int] | None:
    """(table, data length) of the next table, None at the end of the file."""
    first = stream.read(1)
    if not first:
        return None
    name_length = struct.unpack(">H", first + _read_exact(stream, 1))[0]
    name = _read_exact(stream, name_length).decode()
    return name, struct.unpack(">Q", _read_exact(stream, 8))[0]


# Advisory lock: backups share it, a restore holds it alone. TRUNCATE ignores
# snapshots, so a backup started during a restore would find empty tables.
_LOCK_KEY = 0x7363726F62  # "scrob"


async def write_backup(
    conn: asyncpg.Connection, output: BinaryIO, make_spool: Callable[[], BinaryIO] = io.BytesIO,
) -> None:
    """Write all tables to `output`, in the format restore_backup reads. Each
    table passes through a make_spool() file, as its length precedes its data.
    Waits for a running restore. A restore waits until `conn` is closed."""
    # Before the transaction: the first query in it fixes the snapshot.
    await conn.execute(f"SELECT pg_advisory_lock_shared({_LOCK_KEY})")
    # One snapshot for all tables: a row added between two of them could
    # otherwise refer to a parent row that is missing from the backup.
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        rows = await conn.fetch(
            """
            SELECT c.relname AS name, array_agg(a.attname::text ORDER BY a.attnum) AS columns
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid
            WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname != 'alembic_version'
              AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = ''
            GROUP BY c.relname ORDER BY c.relname
            """
        )
        columns = {r["name"]: r["columns"] for r in rows}
        header = json.dumps({"version": 1, "tables": list(columns), "columns": columns}).encode()
        gz = gzip.GzipFile(fileobj=output, mode="wb")
        gz.write(struct.pack(">I", len(header)))
        gz.write(header)
        for table, names in columns.items():
            with make_spool() as spool:
                await conn.copy_from_table(table, output=spool, columns=names, format="binary")
                # Compressing a big table takes seconds; keep the event loop free.
                await asyncio.to_thread(_append_table, gz, table, spool)
        await asyncio.to_thread(gz.close)


def verify_backup(path: Path) -> None:
    """Read a backup file to its end (gzip checksum included) and check that
    every table named in its header is there and complete. ValueError if not."""
    try:
        with gzip.open(path, "rb") as stream:
            expected = _read_header(stream)["tables"]
            found = []
            while start := _read_table_start(stream):
                name, left = start
                head = tail = b""
                while left:
                    chunk = _read_exact(stream, min(left, _CHUNK))
                    head = head or chunk[:len(_COPY_SIGNATURE)]
                    tail = (tail + chunk)[-len(_COPY_TRAILER):]
                    left -= len(chunk)
                if head != _COPY_SIGNATURE or tail != _COPY_TRAILER:
                    raise ValueError(f"table {name} is incomplete")
                found.append(name)
            if not found or found != expected:
                raise ValueError("tables are missing")
    except (OSError, EOFError, ValueError, zlib.error) as exc:
        raise ValueError(f"The backup file cannot be read back: {exc}") from exc


async def restore_backup(content: bytes) -> None:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(content), mode="rb") as gz:
            raw = io.BytesIO(gz.read())
        header = _read_header(raw)
        table_data: dict[str, bytes] = {}
        while start := _read_table_start(raw):
            table_data[start[0]] = _read_exact(raw, start[1])
        if set(table_data) != set(header["tables"]):
            raise ValueError("the tables do not match the header")  # would be lost silently
    except Exception:
        raise ValueError("Invalid backup file.")
    # Missing in older files: those need a database with the very same columns.
    backup_columns: dict[str, list[str]] = header.get("columns", {})

    conn = await asyncpg_conn()
    try:
        # Validate table names against the real schema before any SQL interpolation.
        # Backup headers are untrusted input; names containing '"' could break the
        # TRUNCATE f-string. Only names returned by pg_tables are safe identifiers.
        schema_rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
        valid_tables = {r["tablename"] for r in schema_rows}
        for table in header["tables"]:
            if table not in valid_tables:
                raise ValueError(f"This backup does not fit this Scrob version: there is no table {table}. {_USE_SAME_VERSION}")
        tables = header["tables"]

        # Naming the columns lets a backup from before an update fill a table that
        # has gained columns since. The other way round there is no place for the data.
        column_rows = await conn.fetch(
            "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
        )
        valid_columns = {(r["table_name"], r["column_name"]) for r in column_rows}
        for table in tables:
            for column in backup_columns.get(table, []):
                if (table, column) not in valid_columns:
                    raise ValueError(
                        f"This backup does not fit this Scrob version: there is no column {table}.{column}. {_USE_SAME_VERSION}"
                    )

        fk_rows = await conn.fetch(
            """
            SELECT c.relname AS child, p.relname AS parent
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_class p ON p.oid = con.confrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE con.contype = 'f' AND n.nspname = 'public'
            """
        )
        edges = [(r["child"], r["parent"]) for r in fk_rows]
        ordered = _topological_sort(tables, edges)

        try:
            async with conn.transaction():
                await conn.execute(f"SELECT pg_advisory_xact_lock({_LOCK_KEY})")
                table_list = ", ".join(f'"{t}"' for t in ordered)
                await conn.execute(f"TRUNCATE TABLE {table_list} RESTART IDENTITY CASCADE")
                for table in ordered:
                    await conn.copy_to_table(
                        table, source=io.BytesIO(table_data[table]), columns=backup_columns.get(table), format="binary",
                    )
        except asyncpg.PostgresError as exc:
            # args[0] only: str(exc) also has the DETAIL, which can quote a whole row.
            if (exc.sqlstate or "")[:2] in _DATA_DOES_NOT_FIT:
                message = f"The database refused this backup, nothing was changed: {exc.args[0]}. {_USE_SAME_VERSION}"
            else:  # deadlock, disk full, shutdown ...
                message = (f"The database stopped the restore, nothing was changed: {exc.args[0]}. "
                           "The backup is not the cause; fix the problem, then try again.")
            raise ValueError(message) from exc

        seq_rows = await conn.fetch(
            """
            SELECT s.relname AS seq, a.attname AS col, c.relname AS tbl
            FROM pg_class s
            JOIN pg_depend d ON d.objid = s.oid
            JOIN pg_class c ON c.oid = d.refobjid
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = d.refobjsubid
            JOIN pg_namespace n ON n.oid = s.relnamespace
            WHERE s.relkind = 'S' AND n.nspname = 'public'
            """
        )
        for row in seq_rows:
            await conn.execute(
                f'SELECT setval($1, COALESCE((SELECT MAX("{row["col"]}") FROM "{row["tbl"]}"), 1), true)',
                row["seq"],
            )
    finally:
        await conn.close()
