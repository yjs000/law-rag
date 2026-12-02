"""The date of retained published data, without checking an external latest version."""

import asyncio
from datetime import date

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .database import create_async_database_engine
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .retrieval import RetrievalError
from .search_policy import SOLAR_SOURCE_IDS


async def collected_reference_day(database_url: SecretStr, *, today: date) -> date | None:
    engine = create_async_database_engine(database_url)
    try:
        async with asyncio.timeout(5), engine.connect() as connection:
            day = await connection.scalar(
                text("""
                SELECT max(reference_date) FROM (
                    SELECT (i.finished_at AT TIME ZONE 'Asia/Seoul')::date AS reference_date
                    FROM retrieval.published_snapshots p
                    JOIN legal.law_versions v USING(version_id)
                    JOIN legal.ingestion_items i ON i.snapshot_id=p.snapshot_id
                    JOIN legal.ingestion_runs r ON r.run_id=i.run_id
                    WHERE i.status='succeeded' AND NOT r.history AND v.search_state='ready'
                        AND v.source_id=ANY(CAST(:laws AS text[]))
                    UNION ALL
                    SELECT (o.collected_at AT TIME ZONE 'Asia/Seoul')::date
                    FROM retrieval.published_references p
                    JOIN legal.reference_observations o USING(snapshot_id)
                    WHERE p.source_key=ANY(CAST(:references AS text[]))
                ) observations WHERE reference_date<=:today
                """),
                {
                    "laws": list(SOLAR_SOURCE_IDS),
                    "references": list(REFERENCE_SOURCE_KEYS),
                    "today": today,
                },
            )
            return day if isinstance(day, date) else None
    except SQLAlchemyError:
        raise RetrievalError("source_store_unavailable") from None
    finally:
        await engine.dispose()
