from pydantic import SecretStr
from sqlalchemy import Connection, create_engine, event, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool


def schema_is_missing(error: SQLAlchemyError) -> bool:
    return getattr(getattr(error, "orig", None), "sqlstate", None) in {"42P01", "3F000"}


def postgresql_url(database_url: SecretStr) -> URL:
    url = make_url(database_url.get_secret_value())
    if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("only PostgreSQL database URLs are supported")
    sslmode = url.query.get("sslmode", "require")
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        sslmode = "require"
    return url.set(drivername="postgresql+psycopg").update_query_dict({"sslmode": sslmode})


def create_database_engine(database_url: SecretStr) -> Engine:
    return create_engine(
        postgresql_url(database_url),
        connect_args={"connect_timeout": 5, "prepare_threshold": None},
        poolclass=NullPool,
        hide_parameters=True,
    )


def create_async_database_engine(database_url: SecretStr) -> AsyncEngine:
    engine = create_async_engine(
        postgresql_url(database_url),
        connect_args={"connect_timeout": 5, "prepare_threshold": None},
        poolclass=NullPool,
        hide_parameters=True,
    )

    @event.listens_for(engine.sync_engine, "begin")
    def local_settings(connection: Connection) -> None:
        # Transaction Pooler does not preserve a backend session between transactions.
        connection.exec_driver_sql("SET LOCAL search_path = pg_catalog, public, extensions")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")

    return engine


def check_database(database_url: SecretStr | None) -> bool:
    if database_url is None:
        return False
    engine: Engine | None = None
    try:
        engine = create_database_engine(database_url)
        with engine.connect().execution_options(postgresql_readonly=True) as connection:
            return bool(connection.scalar(text("SELECT 1")) == 1)
    except (SQLAlchemyError, ValueError):
        # Never expose connection strings or provider error text in logs/responses.
        return False
    finally:
        if engine is not None:
            engine.dispose()
