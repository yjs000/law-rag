"""Database-backed account pacing; release transactions before waiting or inference."""

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .database import create_async_database_engine
from .request_limits import EXECUTION_TIMEOUT_SECONDS


class ProviderBudgetError(Exception):
    pass


class ProviderBudget:
    def __init__(self, engine: AsyncEngine, *, rpm: int = 40) -> None:
        if type(rpm) is not int or not 1 <= rpm <= 40:
            raise ProviderBudgetError("invalid_provider_rpm")
        self._engine = engine
        self._spacing_seconds = 60 / rpm

    async def _try_acquire(self) -> float:
        try:
            async with self._engine.begin() as connection:
                await connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
                await connection.execute(
                    text("""
                    INSERT INTO retrieval.provider_budget(provider,next_allowed_at)
                    VALUES('nvidia-nim',clock_timestamp()) ON CONFLICT DO NOTHING
                """)
                )
                row = (
                    await connection.execute(
                        text("""
                    SELECT next_allowed_at FROM retrieval.provider_budget
                    WHERE provider='nvidia-nim' FOR UPDATE
                """)
                    )
                ).one()
                now: datetime = (
                    await connection.execute(text("SELECT clock_timestamp()"))
                ).scalar_one()
                allowed_at: datetime = row.next_allowed_at
                delay = (allowed_at - now).total_seconds()
                if delay > 0:
                    return delay
                await connection.execute(
                    text("""
                    UPDATE retrieval.provider_budget
                    SET next_allowed_at=clock_timestamp()+make_interval(secs=>:spacing)
                    WHERE provider='nvidia-nim'
                """),
                    {"spacing": self._spacing_seconds},
                )
                return 0
        except SQLAlchemyError:
            raise ProviderBudgetError("provider_budget_unavailable") from None

    async def acquire(self, timeout_seconds: float) -> None:
        if (
            type(timeout_seconds) not in {int, float}
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= EXECUTION_TIMEOUT_SECONDS
        ):
            raise ProviderBudgetError("invalid_provider_wait")
        try:
            async with asyncio.timeout(timeout_seconds):
                while delay := await self._try_acquire():
                    # Recheck on wake-up so concurrent workers cannot consume one slot.
                    await asyncio.sleep(delay)
        except TimeoutError:
            raise ProviderBudgetError("provider_wait_exceeded") from None

    async def defer(self, until: datetime) -> None:
        if until.tzinfo is None or until.utcoffset() is None:
            raise ProviderBudgetError("invalid_provider_cooldown")
        try:
            async with self._engine.begin() as connection:
                await connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
                await connection.execute(
                    text("""
                    INSERT INTO retrieval.provider_budget(provider,next_allowed_at)
                    VALUES('nvidia-nim',:until) ON CONFLICT(provider) DO UPDATE
                    SET next_allowed_at=greatest(
                        provider_budget.next_allowed_at,excluded.next_allowed_at
                    )
                """),
                    {"until": until},
                )
        except SQLAlchemyError:
            raise ProviderBudgetError("provider_budget_unavailable") from None


@asynccontextmanager
async def open_provider_budget(
    database_url: SecretStr, *, rpm: int = 40
) -> AsyncIterator[ProviderBudget]:
    try:
        engine = create_async_database_engine(database_url)
    except (SQLAlchemyError, ValueError):
        raise ProviderBudgetError("provider_budget_unavailable") from None
    try:
        yield ProviderBudget(engine, rpm=rpm)
    finally:
        try:
            await engine.dispose()
        except SQLAlchemyError:
            raise ProviderBudgetError("provider_budget_close_failed") from None
