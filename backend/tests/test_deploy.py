"""Deployment config: database selection, the Postgres dialect bridge, CORS and the image allowlist."""

from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import db
from app.analysis import Services
from app.main import cors_origins, create_app
from db import postgres
from tests.test_retrieval import HashEncoder

BACKEND = Path(__file__).resolve().parents[1]
NEON = "postgresql://risknode:s3cret-password@ep-test-123.eu-central-1.aws.neon.tech/neondb?sslmode=require"


# --- database selection --------------------------------------------------------------------------

def test_database_url_wins_when_no_path_is_given(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", NEON)
    opened = []
    monkeypatch.setattr(postgres, "connect", lambda url: opened.append(url) or "pg")
    assert db.connect() == "pg" and opened == [NEON]


@pytest.mark.sqlite_only
def test_an_explicit_path_is_always_sqlite(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", NEON)
    monkeypatch.setattr(postgres, "connect", lambda url: pytest.fail("explicit paths must not reach Postgres"))
    conn = db.connect(tmp_path / "x.db")
    assert isinstance(conn, sqlite3.Connection)
    conn.close()


@pytest.mark.sqlite_only
@pytest.mark.parametrize("value", ["", "   "])
def test_unset_database_url_falls_back_to_the_sqlite_file(monkeypatch, tmp_path, value):
    monkeypatch.setenv("DATABASE_URL", value)
    monkeypatch.setenv("RISKNODE_DB_PATH", str(tmp_path / "local.db"))
    conn = db.connect()
    assert isinstance(conn, sqlite3.Connection)
    conn.close()
    assert (tmp_path / "local.db").exists()


@pytest.mark.parametrize("value", ["mysql://u:s3cret-password@host/db", "s3cret-password", "postgresql:///nohost"])
def test_a_malformed_database_url_fails_without_echoing_it(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)
    with pytest.raises(ValueError) as error:
        db.connect()
    assert "s3cret" not in str(error.value) and "nohost" not in str(error.value)


def test_default_services_defer_to_database_url():
    source = (BACKEND / "app" / "main.py").read_text()
    assert "db_path=None" in source.split("def default_services", 1)[1]


# --- Postgres dialect bridge ---------------------------------------------------------------------

def test_postgres_schema_widens_timestamps_and_adds_rowid():
    schema = postgres.pg_schema()
    assert not re.search(r"\bREAL\b", schema) and "DOUBLE PRECISION" in schema
    for table in postgres.ROWID_TABLES:
        body = schema.split(f"CREATE TABLE IF NOT EXISTS {table} (", 1)[1]
        assert body.lstrip().startswith("rowid BIGINT GENERATED ALWAYS AS IDENTITY,")
    assert '"end"' in schema and not re.search(r"^\s+end\s", schema, re.M)


def test_rowid_tie_breaks_only_on_tables_that_have_one():
    tables = set()
    for path in BACKEND.glob("[a-z]*/**/*.py"):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        lines = path.read_text().splitlines()
        for i, line in enumerate(lines):
            if re.search(r"\browid\b", line) and "ORDER BY" in " ".join(lines[max(0, i - 1) : i + 1]):
                tables |= set(re.findall(r"FROM (\w+)", " ".join(lines[max(0, i - 1) : i + 1])))
    assert tables and tables <= set(postgres.ROWID_TABLES), tables


def test_placeholders_and_percent_signs_translate():
    assert postgres.pg_sql("SELECT * FROM t WHERE a = ? AND b LIKE '5%' AND c IN (?, ?)") == \
        "SELECT * FROM t WHERE a = %s AND b LIKE '5%%' AND c IN (%s, %s)"


def test_bools_bind_as_integers():
    assert postgres.pg_params((True, False, 1, 2.5, "x", None)) == (1, 0, 1, 2.5, "x", None)
    assert all(type(p) is int for p in postgres.pg_params((True, False)))


def test_rows_read_like_sqlite_rows():
    row = postgres.Row({"id": 0, "status": 1}, ("m1", "open"))
    assert row["status"] == "open" and row[0] == "m1" and list(row) == ["m1", "open"]
    assert dict(row) == {"id": "m1", "status": "open"} and len(row) == 2 and row.keys() == ["id", "status"]


def test_postgres_rejects_a_schema_that_is_not_an_identifier():
    with pytest.raises(ValueError):
        postgres.connect(NEON, schema="public; DROP TABLE matters")


# --- CORS ----------------------------------------------------------------------------------------

def test_cors_defaults_to_the_local_frontend():
    assert cors_origins(None) == ["http://localhost:3000"] == cors_origins("")


def test_cors_takes_a_comma_separated_list_of_exact_origins():
    assert cors_origins(" https://risknode.pages.dev/ , http://localhost:3000") == \
        ["https://risknode.pages.dev", "http://localhost:3000"]


@pytest.mark.parametrize("value", ["*", "https://*.pages.dev", "risknode.pages.dev", "https://risknode.pages.dev/app",
                                   "ftp://risknode.pages.dev", "https://risknode.pages.dev?x=1"])
def test_cors_refuses_wildcards_and_non_origins(value):
    with pytest.raises(ValueError):
        cors_origins(value)


@pytest.fixture
def cors_client(tmp_path, monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://risknode.pages.dev")
    services = Services(db_path=tmp_path / "cors.db", qdrant=QdrantClient(":memory:"), encoder=HashEncoder(),
                        lm_factory=lambda data_class, region: None)
    return TestClient(create_app(services))


def preflight(client, origin, method="POST", headers="content-type"):
    return client.options("/matters", headers={"Origin": origin, "Access-Control-Request-Method": method,
                                               "Access-Control-Request-Headers": headers})


def test_cors_allows_the_configured_frontend(cors_client):
    response = preflight(cors_client, "https://risknode.pages.dev")
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://risknode.pages.dev"
    assert "access-control-allow-credentials" not in response.headers
    simple = cors_client.get("/matters", headers={"Origin": "https://risknode.pages.dev"})
    assert simple.headers["access-control-allow-origin"] == "https://risknode.pages.dev"


def test_cors_ignores_other_origins(cors_client):
    assert preflight(cors_client, "https://evil.example").status_code == 400
    response = cors_client.get("/matters", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_cors_never_lets_a_browser_send_the_admin_token(cors_client):
    assert preflight(cors_client, "https://risknode.pages.dev", headers="authorization").status_code == 400


# --- container image -----------------------------------------------------------------------------

def copied_sources() -> list[str]:
    sources = []
    for line in (BACKEND / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY ") and "--from=" not in line:
            sources += line.split()[1:-1]
    return sources


def test_image_never_ships_sealed_splits_tests_or_local_data():
    sources = copied_sources()
    assert not any(s.startswith(("datasets/frozen", "tests", "var", ".venv", ".env", ".")) for s in sources), sources
    for ignore in (".dockerignore", ".gcloudignore"):
        lines = (BACKEND / ignore).read_text().splitlines()
        assert {"datasets/frozen/", "var/", ".venv/", "tests/", "**/.env"} <= set(lines), ignore


def test_deepeval_stays_out_of_production():
    """DeepEval is eval-only: its own requirements file and virtualenv, never the image."""
    for name in ("requirements.txt", "constraints.txt", "requirements-dev.txt"):
        assert "deepeval" not in (BACKEND / name).read_text().lower(), name
    assert re.search(r"^deepeval==\d", (BACKEND / "requirements-eval.txt").read_text(), re.M)
    assert not any("deepeval" in s for s in copied_sources())
    for ignore in (".dockerignore", ".gcloudignore"):
        lines = (BACKEND / ignore).read_text().splitlines()
        assert {".venv-eval/", "evals/deepeval_rag/"} <= set(lines), ignore


def dockerfile_env() -> dict[str, str]:
    runtime = (BACKEND / "Dockerfile").read_text().rsplit("FROM ", 1)[1]
    return dict(re.findall(r"^\s*(?:ENV\s+)?([A-Z_]+)=(\S+?)\s*\\?$", runtime, re.M))


def test_runtime_caches_live_in_tmp_and_models_stay_baked():
    env = dockerfile_env()
    assert env["DSPY_CACHEDIR"] == "/tmp/dspy_cache" and int(env["DSPY_CACHE_LIMIT"]) <= 256 * 2**20
    assert env["FASTEMBED_CACHE_PATH"] == "/tmp/fastembed_cache" and env["FASTEMBED_MODELS"] == "/opt/fastembed"
    assert "COPY --from=build /opt/fastembed /opt/fastembed" in (BACKEND / "Dockerfile").read_text()


def test_deploy_script_gives_cloud_run_enough_memory():
    memory = re.search(r"--memory (\d+)Gi", (BACKEND / "deploy.sh").read_text())
    assert memory and int(memory.group(1)) >= 1


def test_baked_models_are_mirrored_as_symlinks(tmp_path, monkeypatch):
    from ingestion.embed import link_baked_models

    baked = tmp_path / "opt"
    (baked / "blobs").mkdir(parents=True)
    (baked / "blobs" / "abc").write_text("weights")
    (baked / "models--m" / "snapshots" / "rev").mkdir(parents=True)
    (baked / "models--m" / "snapshots" / "rev" / "model.onnx").symlink_to("../../../blobs/abc")
    subprocess.run(["chmod", "-R", "a-w", str(baked)], check=True)  # root-owned in the image
    cache = tmp_path / "tmp" / "fastembed_cache"
    monkeypatch.setenv("FASTEMBED_MODELS", str(baked))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(cache))
    try:
        link_baked_models()
        link_baked_models()  # idempotent: a second start finds the links in place
        linked = cache / "models--m" / "snapshots" / "rev" / "model.onnx"
        assert linked.is_symlink() and linked.read_text() == "weights"
        assert (cache / "blobs").is_dir() and not (cache / "blobs").is_symlink()
        (cache / "models--m" / ".lock").write_text("")  # the cache's directories are writable
    finally:
        subprocess.run(["chmod", "-R", "u+w", str(baked)], check=True)  # so tmp_path can be removed


def test_model_mirror_is_a_no_op_without_baked_models(tmp_path, monkeypatch):
    from ingestion.embed import link_baked_models

    monkeypatch.delenv("FASTEMBED_MODELS", raising=False)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "cache"))
    link_baked_models()
    assert not (tmp_path / "cache").exists()


def test_image_copies_every_module_the_api_imports():
    probe = ("import sys, app.main, app.llm, db.postgres, ingestion.embed, retrieval.encoder, spikes._common; "
             "print('\\n'.join(m.__file__ for m in list(sys.modules.values()) if getattr(m, '__file__', None)))")
    files = subprocess.run([sys.executable, "-c", probe], cwd=BACKEND, capture_output=True, text=True, check=True)
    ours = sorted({Path(f).resolve().relative_to(BACKEND).as_posix() for f in files.stdout.splitlines()
                   if Path(f).resolve().is_relative_to(BACKEND)
                   and not any(p.startswith(".venv") for p in Path(f).parts)})
    patterns = [s[:-1] + "**" if s.endswith("/") else s for s in copied_sources()]
    missing = [f for f in ours if not any(Path(f).match(p) or f.startswith(p.removesuffix("**")) for p in patterns)]
    assert ours and not missing, missing
