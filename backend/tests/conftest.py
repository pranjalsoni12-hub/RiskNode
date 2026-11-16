"""Shared test setup.

Tests never touch the deployed database: DATABASE_URL is cleared for every test, so a shell
export cannot point the suite at Neon. To run the suite against Postgres on purpose, set
RISKNODE_TEST_DATABASE_URL: every database a test opens by path then becomes a throwaway schema
there, dropped when the test ends.
"""

from __future__ import annotations

import os
import uuid

import pytest

PG_URL = os.environ.get("RISKNODE_TEST_DATABASE_URL", "").strip()


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_only: inspects the SQLite file itself")


def pytest_collection_modifyitems(config, items):
    if PG_URL:
        skip = pytest.mark.skip(reason="inspects the SQLite file itself")
        for item in items:
            if "sqlite_only" in item.keywords:
                item.add_marker(skip)


@pytest.fixture(autouse=True)
def _database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    if not PG_URL:
        yield
        return

    import psycopg
    from psycopg import sql

    import db
    from db import postgres

    schemas: dict[str, str] = {}

    def schema_for(path):
        schema = schemas.setdefault(str(path), f"risknode_test_{uuid.uuid4().hex[:12]}")
        return postgres.connect(PG_URL, schema=schema)

    monkeypatch.setattr(db, "_sqlite", schema_for)
    try:
        yield
    finally:
        postgres.close_pools()
        if schemas:
            with psycopg.connect(PG_URL, autocommit=True) as conn:
                for schema in schemas.values():
                    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
