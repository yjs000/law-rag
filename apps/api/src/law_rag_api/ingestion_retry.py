"""Explicit bounded retries, linked to immutable previous executions."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from .ingestion import (
    CollectionInterrupted,
    CollectionRecords,
    CollectionScope,
    CollectionSource,
    RecordError,
    RunReport,
    WorkItem,
    execute_collection,
    utc_now,
)


@dataclass(frozen=True)
class RetryPlan:
    run_id: UUID
    scope: CollectionScope
    items: tuple[WorkItem, ...] | None
    wait_seconds: float


class RetryRecords(CollectionRecords, Protocol):
    def prepare_retry(
        self,
        parent_id: UUID,
        limits: CollectionScope,
        now: datetime,
    ) -> RetryPlan | RunReport: ...


def retry_collection(
    parent_id: UUID,
    limits: CollectionScope,
    source: CollectionSource,
    records: RetryRecords,
    *,
    now: Callable[[], datetime] = utc_now,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> RunReport:
    started = clock()
    plan = records.prepare_retry(parent_id, limits, now())
    if isinstance(plan, RunReport):
        return plan
    try:
        pause(plan.wait_seconds)
    except KeyboardInterrupt:
        try:
            records.interrupt(plan.run_id, "cancelled", now())
        except RecordError:
            pass
        raise CollectionInterrupted(plan.run_id, "cancelled") from None
    return execute_collection(
        plan.scope, source, records, plan.run_id, plan.items, now=now, clock=clock, started=started
    )
