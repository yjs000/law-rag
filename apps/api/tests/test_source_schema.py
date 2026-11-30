import os
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError

from law_rag_api.database import create_database_engine
from law_rag_api.source_models import LawSnapshot, LawSource, LawVersion


def migration_config(connection) -> Config:
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


@pytest.fixture(scope="module")
def engine():
    value = os.environ.get("TEST_DATABASE_URL")
    if not value:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")
    url = make_url(value)
    if url.host not in {"localhost", "127.0.0.1", "::1"} or url.database != "law_rag_test":
        pytest.fail("Schema tests require the isolated local law_rag_test database")
    database = create_database_engine(SecretStr(value))
    with database.begin() as connection:
        command.upgrade(migration_config(connection), "head")
    yield database
    database.dispose()


@pytest.fixture
def connection(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        yield connection
        transaction.rollback()


def add_version(connection):
    connection.execute(insert(LawSource).values(source_id="1"))
    values = dict(
        source_id="1",
        master_id="2",
        version_key="example-v1",
        title="구조 검사용 예시",
        source_url="https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=2",
        promulgated_on=date(2025, 12, 31),
        effective_from=date(2026, 1, 1),
    )
    return connection.execute(
        insert(LawVersion).values(**values).returning(LawVersion.version_id)
    ).scalar_one(), values


def snapshot(version_id, **overrides):
    raw = b'{"example":"not a legal source"}'
    return (
        dict(
            version_id=version_id,
            source_format="JSON",
            raw_source=raw,
            raw_sha256=sha256(raw).digest(),
            collected_at=datetime(2026, 11, 30, tzinfo=UTC),
        )
        | overrides
    )


def test_snapshot_round_trip_keeps_source_and_separate_dates(connection) -> None:
    version_id, _ = add_version(connection)
    values = snapshot(version_id)
    connection.execute(insert(LawSnapshot).values(**values))
    row = connection.execute(text("SELECT raw_source, collected_at FROM legal.law_snapshots")).one()
    assert row.raw_source == values["raw_source"]
    assert row.collected_at == values["collected_at"]
    assert (
        connection.execute(text("SELECT effective_until FROM legal.law_versions")).scalar_one()
        is None
    )


@pytest.mark.parametrize(
    "override",
    [
        {"raw_sha256": b"wrong"},
        {"source_format": "HTML"},
        {"raw_source": b""},
    ],
)
def test_invalid_snapshot_does_not_replace_existing_source(connection, override) -> None:
    version_id, _ = add_version(connection)
    original = snapshot(version_id)
    connection.execute(insert(LawSnapshot).values(**original))
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(insert(LawSnapshot).values(**snapshot(version_id, **override)))
    assert (
        connection.execute(text("SELECT raw_source FROM legal.law_snapshots")).scalar_one()
        == original["raw_source"]
    )


def test_duplicate_version_is_rejected(connection) -> None:
    _, values = add_version(connection)
    with pytest.raises(IntegrityError):
        connection.execute(insert(LawVersion).values(**values))


def test_referenced_source_cannot_be_cascade_deleted(connection) -> None:
    version_id, _ = add_version(connection)
    connection.execute(insert(LawSnapshot).values(**snapshot(version_id)))
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(text("DELETE FROM legal.law_versions"))
    assert connection.execute(text("SELECT count(*) FROM legal.law_snapshots")).scalar_one() == 1


def test_anonymous_role_cannot_read_sources(connection) -> None:
    connection.execute(text("SET LOCAL ROLE anon"))
    with pytest.raises(ProgrammingError), connection.begin_nested():
        connection.execute(text("SELECT * FROM legal.law_snapshots"))
    connection.execute(text("RESET ROLE"))


def test_migration_matches_models(connection) -> None:
    command.check(migration_config(connection))


def test_upgrade_downgrade_preserves_unrelated_tables(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE IF NOT EXISTS public.migration_sentinel (id integer)")
        )
        command.downgrade(migration_config(connection), "base")
        assert (
            connection.execute(text("SELECT to_regclass('legal.law_sources')")).scalar_one() is None
        )
        assert (
            connection.execute(text("SELECT to_regclass('public.migration_sentinel')")).scalar_one()
            is not None
        )
        command.upgrade(migration_config(connection), "head")
        assert (
            connection.execute(text("SELECT to_regclass('legal.law_snapshots')")).scalar_one()
            is not None
        )


def test_snapshot_cannot_be_overwritten_even_with_a_matching_hash(connection) -> None:
    version_id, _ = add_version(connection)
    connection.execute(insert(LawSnapshot).values(**snapshot(version_id)))
    replacement = b"changed-source"
    with pytest.raises(ProgrammingError, match="append-only"), connection.begin_nested():
        connection.execute(
            text("UPDATE legal.law_snapshots SET raw_source=:raw, raw_sha256=:hash"),
            {"raw": replacement, "hash": sha256(replacement).digest()},
        )


def test_production_migration_needs_explicit_flag(engine, monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    with pytest.raises(RuntimeError, match="Production migrations require"):
        command.upgrade(config, "head")
