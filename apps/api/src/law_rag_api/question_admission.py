"""A global question gate, independent of IP addresses and provider call pacing."""

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .database import create_async_database_engine, schema_is_missing
from .request_limits import ADMISSION_TIMEOUT_SECONDS, QUESTION_LEASE_SECONDS

# No more than two bounded executions; a crashed worker lease outlives cleanup.
MAX_CONCURRENT_QUESTIONS = 2
QUESTION_START_INTERVAL_SECONDS = 3
LEASE_SECONDS = QUESTION_LEASE_SECONDS
CLEANUP_SECONDS = 10


class QuestionAdmissionError(Exception):
    def __init__(self, code: str, retry_after: int | None = None) -> None:
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


async def acquire_question(engine: AsyncEngine, request_id: UUID, *, rpm: int = 40) -> None:
    if type(rpm) is not int or not 1 <= rpm <= 40:
        raise QuestionAdmissionError("invalid_provider_rpm")
    try:
        async with asyncio.timeout(5), engine.begin() as connection:
            await connection.exec_driver_sql("SET LOCAL statement_timeout = '4s'")
            await connection.execute(
                text("""
                INSERT INTO retrieval.question_admission(singleton,next_allowed_at)
                VALUES(true,clock_timestamp()) ON CONFLICT DO NOTHING
            """)
            )
            allowed_at = (
                await connection.execute(
                    text("""
                SELECT next_allowed_at FROM retrieval.question_admission
                WHERE singleton FOR UPDATE
            """)
                )
            ).scalar_one()
            now = (await connection.execute(text("SELECT clock_timestamp()"))).scalar_one()
            await connection.execute(
                text("""
                DELETE FROM retrieval.question_leases WHERE expires_at<=:now
            """),
                {"now": now},
            )
            leases = (
                await connection.execute(
                    text("""
                SELECT request_id,expires_at FROM retrieval.question_leases
            """)
                )
            ).all()
            if any(row.request_id == request_id for row in leases):
                raise QuestionAdmissionError("rate_limited", LEASE_SECONDS)
            delay = (allowed_at - now).total_seconds()
            if len(leases) >= MAX_CONCURRENT_QUESTIONS:
                delay = max(delay, min((row.expires_at - now).total_seconds() for row in leases))
            if delay > 0:
                raise QuestionAdmissionError("rate_limited", max(1, math.ceil(delay)))
            await connection.execute(
                text("""
                INSERT INTO retrieval.question_leases(request_id,expires_at)
                VALUES(:id,clock_timestamp()+make_interval(secs=>:ttl))
            """),
                {"id": request_id, "ttl": LEASE_SECONDS},
            )
            await connection.execute(
                text("""
                UPDATE retrieval.question_admission
                SET next_allowed_at=clock_timestamp()+make_interval(secs=>:spacing)
                WHERE singleton
            """),
                {"spacing": max(QUESTION_START_INTERVAL_SECONDS, 120 / rpm)},
            )
    except SQLAlchemyError as error:
        code = "corpus_not_ready" if schema_is_missing(error) else "admission_unavailable"
        raise QuestionAdmissionError(code) from None
    except TimeoutError:
        raise QuestionAdmissionError("admission_unavailable") from None


async def release_question(engine: AsyncEngine, request_id: UUID) -> None:
    try:
        async with asyncio.timeout(5), engine.begin() as connection:
            await connection.exec_driver_sql("SET LOCAL statement_timeout = '4s'")
            await connection.execute(
                text("""
                DELETE FROM retrieval.question_leases WHERE request_id=:id
            """),
                {"id": request_id},
            )
    except (SQLAlchemyError, TimeoutError):
        # Keep the original outcome; the bounded lease recovers failed cleanup.
        pass


@asynccontextmanager
async def question_slot(
    database_url: SecretStr, request_id: UUID, *, rpm: int = 40
) -> AsyncIterator[None]:
    try:
        engine = create_async_database_engine(database_url)
    except (SQLAlchemyError, ValueError):
        raise QuestionAdmissionError("admission_unavailable") from None
    acquired = False
    try:
        await acquire_question(engine, request_id, rpm=rpm)
        acquired = True
        # Includes adapter setup; the inner workflow reserves verification/cleanup time.
        async with asyncio.timeout(ADMISSION_TIMEOUT_SECONDS):
            yield
    finally:

        async def cleanup() -> None:
            try:
                async with asyncio.timeout(CLEANUP_SECONDS):
                    try:
                        if acquired:
                            await release_question(engine, request_id)
                    finally:
                        await engine.dispose()
            except TimeoutError:
                # A failed cleanup retains the bounded lease for expiry recovery.
                pass

        # The client can close immediately after the terminal event, or cancel
        # again during DB cleanup. Finish the bounded cleanup before propagating it.
        task = asyncio.create_task(cleanup())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        task.result()
        if cancelled:
            raise asyncio.CancelledError
