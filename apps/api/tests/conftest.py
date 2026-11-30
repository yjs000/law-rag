import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from law_rag_api.database import create_database_engine


def migration_config(connection):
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
        command.downgrade(migration_config(connection), "base")
        command.upgrade(migration_config(connection), "head")
    yield database
    database.dispose()


@pytest.fixture
def connection(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        yield connection
        transaction.rollback()


@pytest.fixture
def collect(engine):
    from corpus_fixtures import collect_snapshot_factory

    return collect_snapshot_factory(engine)
