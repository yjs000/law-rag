"""Scoped collection orchestration; HTTP, SQL, and clocks are supplied explicitly."""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from .law_documents import LawListEntry, LoadedLaw


@dataclass(frozen=True)
class CollectionScope:
    query: str
    history: bool = False
    page_size: int = 100
    max_pages: int = 20
    max_items: int = 100
    max_seconds: float = 300
    max_source_bytes: int = 64 * 1024 * 1024

    def __post_init__(self) -> None:
        if (
            not self.query.strip()
            or len(self.query) > 200
            or any(
                type(value) is not int
                for value in (self.page_size, self.max_pages, self.max_items, self.max_source_bytes)
            )
            or not 1 <= self.page_size <= 100
            or not 1 <= self.max_pages <= 100
            or not 1 <= self.max_items <= 1000
            or not 1 <= self.max_source_bytes <= 256 * 1024 * 1024
            or not math.isfinite(self.max_seconds)
            or not 0 < self.max_seconds <= 3600
        ):
            raise ValueError("invalid collection scope")


@dataclass(frozen=True)
class WorkItem:
    item_id: UUID
    reference: LawListEntry


@dataclass(frozen=True)
class RunReport:
    run_id: UUID
    status: str
    total: int | None
    succeeded: int
    failed: int


class CollectionFailure(Exception):
    def __init__(
        self,
        stage: str,
        code: str,
        *,
        attempted_format: str | None = None,
        fallback_reason: str | None = None,
        retry_not_before: datetime | None = None,
    ) -> None:
        self.stage, self.code = stage, code
        self.retry_not_before = retry_not_before
        self.attempted_format, self.fallback_reason = attempted_format, fallback_reason
        super().__init__(f"{stage}:{code}")


class RecordError(Exception):
    pass


class CollectionInterrupted(Exception):
    def __init__(self, run_id: UUID, code: str) -> None:
        self.run_id, self.code = run_id, code
        super().__init__(code)


class CollectionSource(Protocol):
    def discover(self, scope: CollectionScope) -> tuple[LawListEntry, ...]: ...

    def load(self, reference: LawListEntry, collected_at: datetime) -> LoadedLaw: ...


class CollectionRecords(Protocol):
    def start(self, scope: CollectionScope, now: datetime) -> UUID: ...

    def targets(self, run_id: UUID, entries: tuple[LawListEntry, ...]) -> tuple[WorkItem, ...]: ...

    def claim(self, item_id: UUID, now: datetime) -> bool: ...

    def succeed(self, item: WorkItem, loaded: LoadedLaw, now: datetime) -> None: ...

    def fail(self, item_id: UUID, error: CollectionFailure, now: datetime) -> None: ...

    def fail_listing(self, run_id: UUID, error: CollectionFailure, now: datetime) -> RunReport: ...

    def finish(self, run_id: UUID, now: datetime) -> RunReport: ...

    def interrupt(self, run_id: UUID, code: str, now: datetime) -> None: ...


def utc_now() -> datetime:
    return datetime.now(UTC)


def run_collection(
    scope: CollectionScope,
    source: CollectionSource,
    records: CollectionRecords,
    *,
    now: Callable[[], datetime] = utc_now,
    clock: Callable[[], float] = time.monotonic,
) -> RunReport:
    started = clock()
    run_id = records.start(scope, now())
    return execute_collection(
        scope, source, records, run_id, None, now=now, clock=clock, started=started
    )


def execute_collection(
    scope: CollectionScope,
    source: CollectionSource,
    records: CollectionRecords,
    run_id: UUID,
    items: tuple[WorkItem, ...] | None,
    *,
    now: Callable[[], datetime],
    clock: Callable[[], float],
    started: float,
) -> RunReport:
    try:
        if items is None:
            try:
                entries = source.discover(scope)
            except CollectionFailure as error:
                return records.fail_listing(run_id, error, now())
            items = records.targets(run_id, entries)
        attempted = 0
        source_bytes = 0
        for item in items:
            if (
                attempted >= scope.max_items
                or clock() - started >= scope.max_seconds
                or source_bytes >= scope.max_source_bytes
            ):
                records.fail(item.item_id, CollectionFailure("budget", "budget_exceeded"), now())
                continue
            if not records.claim(item.item_id, now()):
                continue
            attempted += 1
            try:
                loaded = source.load(item.reference, now())
            except CollectionFailure as error:
                records.fail(item.item_id, error, now())
                continue
            source_bytes += len(loaded.document.raw_source)
            if source_bytes > scope.max_source_bytes:
                records.fail(
                    item.item_id,
                    CollectionFailure(
                        "budget",
                        "source_budget_exceeded",
                        attempted_format=loaded.document.source_format,
                        fallback_reason=loaded.fallback_reason,
                    ),
                    now(),
                )
                continue
            try:
                records.succeed(item, loaded, now())
            except RecordError as error:
                records.fail(
                    item.item_id,
                    CollectionFailure(
                        "storage",
                        str(error),
                        attempted_format=(
                            loaded.document.source_format
                            if loaded.document.source_format in {"JSON", "XML"}
                            else None
                        ),
                        fallback_reason=loaded.fallback_reason,
                    ),
                    now(),
                )
        return records.finish(run_id, now())
    except RecordError as error:
        raise CollectionInterrupted(run_id, str(error)) from None
    except KeyboardInterrupt:
        try:
            records.interrupt(run_id, "cancelled", now())
        except RecordError:
            pass
        raise CollectionInterrupted(run_id, "cancelled") from None
    except Exception:
        try:
            records.interrupt(run_id, "internal_error", now())
        except RecordError:
            pass
        raise CollectionInterrupted(run_id, "internal_error") from None
