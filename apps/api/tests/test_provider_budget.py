import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.exc import ProgrammingError

from law_rag_api.database import create_async_database_engine
from law_rag_api.provider_budget import (
    ProviderBudget,
    ProviderBudgetError,
    open_provider_budget,
)


@pytest.fixture
def budget_url(engine):
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM retrieval.provider_budget"))
    return SecretStr(os.environ["TEST_DATABASE_URL"])


def test_pacing_is_shared_across_independent_workers(budget_url):
    async def scenario():
        async with open_provider_budget(budget_url) as first:
            async with open_provider_budget(budget_url) as second:
                results = await asyncio.gather(first._try_acquire(), second._try_acquire())
                assert sum(delay == 0 for delay in results) == 1
                assert 1 < max(results) <= 1.5

    asyncio.run(scenario())


def test_wait_rechecks_after_transaction_has_closed(budget_url, monkeypatch):
    async def scenario():
        database = create_async_database_engine(budget_url)
        active = 0

        @event.listens_for(database.sync_engine, "checkout")
        def checkout(*_):
            nonlocal active
            active += 1

        @event.listens_for(database.sync_engine, "checkin")
        def checkin(*_):
            nonlocal active
            active -= 1

        budget = ProviderBudget(database)
        await budget.acquire(1)
        waits = []

        async def wake_immediately(delay):
            assert active == 0
            waits.append(delay)
            async with database.begin() as connection:
                await connection.execute(
                    text("""
                    UPDATE retrieval.provider_budget SET next_allowed_at=clock_timestamp()
                """)
                )

        monkeypatch.setattr("law_rag_api.provider_budget.asyncio.sleep", wake_immediately)
        try:
            await budget.acquire(1)
            assert len(waits) == 1
            assert active == 0
        finally:
            await database.dispose()

    asyncio.run(scenario())


def test_retry_after_cooldown_is_shared_and_never_shortened(budget_url):
    async def scenario():
        async with open_provider_budget(budget_url) as budget:
            await budget.defer(datetime.now(UTC) + timedelta(seconds=60))
            await budget.defer(datetime.now(UTC) - timedelta(seconds=1))
            assert 58 < await budget._try_acquire() <= 61
            with pytest.raises(ProviderBudgetError, match="provider_wait_exceeded"):
                await budget.acquire(0.02)

    asyncio.run(scenario())


def test_expired_cooldown_allows_one_call(budget_url):
    async def scenario():
        async with open_provider_budget(budget_url) as budget:
            await budget.defer(datetime.now(UTC) - timedelta(seconds=1))
            assert await budget._try_acquire() == 0
            assert 0 < await budget._try_acquire() <= 1.5

    asyncio.run(scenario())


def test_cancel_while_waiting_does_not_consume_another_slot(budget_url):
    async def scenario():
        async with open_provider_budget(budget_url) as budget:
            await budget.defer(datetime.now(UTC) + timedelta(seconds=60))
            task = asyncio.create_task(budget.acquire(10))
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert 58 < await budget._try_acquire() <= 61

    asyncio.run(scenario())


def test_private_budget_table_is_not_readable_by_anonymous(connection):
    connection.execute(text("SET LOCAL ROLE anon"))
    with pytest.raises(ProgrammingError), connection.begin_nested():
        connection.execute(text("SELECT * FROM retrieval.provider_budget"))
    connection.execute(text("RESET ROLE"))


@pytest.mark.parametrize("seconds", [0, -1, True, float("inf"), float("nan"), 121])
def test_invalid_wait_does_not_connect(seconds):
    async def scenario():
        database = create_async_database_engine(SecretStr("postgresql://localhost/law_rag_test"))
        try:
            with pytest.raises(ProviderBudgetError, match="invalid_provider_wait"):
                await ProviderBudget(database).acquire(seconds)
        finally:
            await database.dispose()

    asyncio.run(scenario())


def test_cooldown_requires_timezone_before_connecting():
    async def scenario():
        database = create_async_database_engine(SecretStr("postgresql://localhost/law_rag_test"))
        try:
            with pytest.raises(ProviderBudgetError, match="invalid_provider_cooldown"):
                await ProviderBudget(database).defer(datetime(2026, 11, 30))
        finally:
            await database.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("rpm,spacing", [(40, 1.5), (20, 3), (1, 60)])
def test_configured_account_limit_changes_shared_spacing(budget_url, rpm, spacing):
    async def scenario():
        async with open_provider_budget(budget_url, rpm=rpm) as budget:
            assert await budget._try_acquire() == 0
            assert spacing - 0.5 < await budget._try_acquire() <= spacing

    asyncio.run(scenario())


@pytest.mark.parametrize("rpm", [True, 0, 41, 2.5])
def test_invalid_provider_limit_is_rejected_without_connecting(rpm):
    with pytest.raises(ProviderBudgetError, match="invalid_provider_rpm"):
        ProviderBudget(None, rpm=rpm)
