from alembic import context
from sqlalchemy import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateSchema

from law_rag_api import (
    ingestion_models,  # noqa: F401
    reference_models,  # noqa: F401
)
from law_rag_api.database import create_database_engine
from law_rag_api.settings import Settings
from law_rag_api.source_models import SourceBase

config = context.config


def include_name(name, type_, parent_names):
    # Never autogenerate changes to another application's or the vector store's tables.
    if type_ == "schema":
        return name == "legal"
    if type_ == "table":
        return parent_names.get("schema_name") == "legal" and name != "alembic_version"
    return True


def run_on_connection(connection: Connection) -> None:
    connection.execute(CreateSchema("legal", if_not_exists=True))
    context.configure(
        connection=connection,
        target_metadata=SourceBase.metadata,
        version_table_schema="legal",
        include_schemas=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    provided = config.attributes.get("connection")
    if provided is not None:
        run_on_connection(provided)
        return
    settings = Settings()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is required for migrations")
    if (
        settings.environment == "production"
        and context.get_x_argument(as_dictionary=True).get("allow_production") != "true"
    ):
        raise RuntimeError("Production migrations require -x allow_production=true")
    engine = create_database_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            run_on_connection(connection)
    except SQLAlchemyError:
        raise RuntimeError("Migration failed; verify database access and revision") from None
    finally:
        engine.dispose()


if context.is_offline_mode():
    context.configure(
        dialect_name="postgresql",
        target_metadata=SourceBase.metadata,
        literal_binds=True,
        version_table_schema="legal",
        include_schemas=True,
    )
    with context.begin_transaction():
        context.execute("CREATE SCHEMA IF NOT EXISTS legal")
        context.run_migrations()
else:
    run_online()
