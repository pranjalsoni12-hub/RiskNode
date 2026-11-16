"""Neon Postgres behind the slice of the sqlite3 connection API the app uses.

The app's SQL is written once: `?` placeholders, `ON CONFLICT ... excluded`, `with conn:` as the
transaction, rows read by column name. This module bridges the differences:

- placeholders become `%s` (and a literal `%` becomes `%%`); Python bools are bound as 0/1, since
  the flag columns are INTEGER and Postgres will not cast a boolean into one;
- REAL columns become DOUBLE PRECISION (Postgres REAL is 4 bytes and would round epoch seconds to
  minutes);
- the two tables that break `created_at` ties with SQLite's implicit `rowid` get an identity column
  of that name, so the same ORDER BY works on both.

Connections come from one pool per process, in autocommit mode: a statement outside `with conn:`
commits on its own, as it would in SQLite with nothing pending, and `with conn:` is a real
transaction. Server-side prepared statements stay off, so Neon's pooled (PgBouncer) endpoint
works as well as the direct one.
"""

from __future__ import annotations

import atexit
import os
import re
import threading
from collections.abc import Iterable, Sequence

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from db import _MIGRATIONS, SCHEMA

ROWID_TABLES = ("job_queue", "hil_events")
_SETUP_LOCK = 0x5249534B  # pg_advisory_xact_lock key: one instance creates the schema at a time


def pg_ddl(ddl: str) -> str:
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", ddl)


def pg_schema() -> str:
    schema = pg_ddl(SCHEMA)
    for table in ROWID_TABLES:
        head = f"CREATE TABLE IF NOT EXISTS {table} ("
        if head not in schema:
            raise RuntimeError(f"schema has no {table} table to give a rowid")
        schema = schema.replace(head, f"{head}\n    rowid BIGINT GENERATED ALWAYS AS IDENTITY,", 1)
    return schema


def pg_sql(query: str) -> str:
    return query.replace("%", "%%").replace("?", "%s")


def pg_params(params: Sequence) -> tuple:
    return tuple(int(p) if isinstance(p, bool) else p for p in params)


class Row:
    """sqlite3.Row lookalike: index by position or column name; dict(row) works."""

    __slots__ = ("_index", "_values")

    def __init__(self, index: dict[str, int], values: Sequence):
        self._index, self._values = index, values

    def keys(self) -> list[str]:
        return list(self._index)

    def __getitem__(self, key):
        return self._values[self._index[key] if isinstance(key, str) else key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"Row({dict(zip(self._index, self._values))!r})"


def _row_factory(cursor):
    index = {c.name: i for i, c in enumerate(cursor.description or ())}
    return lambda values: Row(index, values)


class Connection:
    """What `db.connect()` returns when DATABASE_URL is set. `close()` hands it back to the pool."""

    def __init__(self, pool: ConnectionPool, raw: psycopg.Connection):
        self._pool, self._raw, self._transactions = pool, raw, []

    def execute(self, query: str, params: Sequence = ()):
        return self._raw.execute(pg_sql(query), pg_params(params))

    def executemany(self, query: str, seq_of_params: Iterable[Sequence]):
        cursor = self._raw.cursor()
        cursor.executemany(pg_sql(query), [pg_params(p) for p in seq_of_params])
        return cursor

    def commit(self) -> None:
        """Nothing is ever pending: statements outside `with conn:` have already committed."""

    def __enter__(self) -> Connection:
        transaction = self._raw.transaction()
        transaction.__enter__()
        self._transactions.append(transaction)
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._transactions.pop().__exit__(exc_type, exc, tb)

    def close(self) -> None:
        if self._raw is not None:
            raw, self._raw = self._raw, None
            self._pool.putconn(raw)


_pools: dict[tuple[str, str | None], ConnectionPool] = {}
_pools_lock = threading.Lock()


def _setup(pool: ConnectionPool, schema: str | None) -> None:
    """Create the tables and add migrated columns, once per process, serialised across instances."""
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SETUP_LOCK,))
        if schema is not None:
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
        conn.execute(pg_schema())
        for table, column, ddl in _MIGRATIONS:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {pg_ddl(ddl)}")


def _pool(url: str, schema: str | None) -> ConnectionPool:
    with _pools_lock:
        pool = _pools.get((url, schema))
        if pool is None:
            kwargs = {"autocommit": True, "prepare_threshold": None, "row_factory": _row_factory,
                      "connect_timeout": 15, "application_name": "risknode"}
            if schema is not None:  # tests: an isolated schema per database
                kwargs["options"] = f"-c search_path={schema}"
            pool = ConnectionPool(
                url, kwargs=kwargs, min_size=1, max_size=int(os.environ.get("DATABASE_POOL_SIZE", "5")),
                # Neon suspends idle computes and drops their connections; check before handing one out.
                check=ConnectionPool.check_connection, max_idle=240, timeout=30, name="risknode", open=True,
            )
            try:
                _setup(pool, schema)
            except BaseException:
                pool.close()
                raise
            _pools[(url, schema)] = pool
        return pool


def connect(url: str, *, schema: str | None = None) -> Connection:
    if schema is not None and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise ValueError("schema must be a lowercase identifier")
    pool = _pool(url, schema)
    return Connection(pool, pool.getconn())


def close_pools() -> None:
    with _pools_lock:
        while _pools:
            _pools.popitem()[1].close()


atexit.register(close_pools)
