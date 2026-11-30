"""Short PostgreSQL transactions for collection state and validated source snapshots."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, Row, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from .ingestion import CollectionFailure, CollectionScope, RecordError, RunReport, WorkItem
from .ingestion_models import IngestionItem, IngestionRun
from .ingestion_retry import RetryPlan
from .law_documents import LawListEntry, LoadedLaw
from .source_models import LawSnapshot, LawSource, LawVersion


class PostgreSQLCollectionRecords:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        try:
            with self.engine.begin() as connection:
                yield connection
        except SQLAlchemyError:
            raise RecordError("storage_failed") from None

    def start(self, scope: CollectionScope, now: datetime) -> UUID:
        with self.transaction() as connection:
            return connection.execute(
                insert(IngestionRun)
                .values(
                    query=scope.query,
                    history=scope.history,
                    started_at=now,
                    expires_at=now + timedelta(seconds=scope.max_seconds + 60),
                )
                .returning(IngestionRun.run_id)
            ).scalar_one()

    def targets(self, run_id: UUID, entries: tuple[LawListEntry, ...]) -> tuple[WorkItem, ...]:
        with self.transaction() as connection:
            changed = connection.execute(
                update(IngestionRun)
                .where(
                    IngestionRun.run_id == run_id,
                    IngestionRun.status == "listing",
                )
                .values(status="running", expected_count=len(entries))
            )
            if changed.rowcount != 1:
                raise RecordError("run_state_conflict")
            items = []
            for entry in entries:
                item_id = connection.execute(
                    insert(IngestionItem)
                    .values(
                        run_id=run_id,
                        source_id=entry.law_id,
                        master_id=entry.master_id,
                        effective_on=entry.effective_on,
                        promulgated_on=entry.promulgated_on,
                    )
                    .returning(IngestionItem.item_id)
                ).scalar_one()
                items.append(WorkItem(item_id=item_id, reference=entry))
            return tuple(items)

    def claim(self, item_id: UUID, now: datetime) -> bool:
        with self.transaction() as connection:
            result = connection.execute(
                update(IngestionItem)
                .where(
                    IngestionItem.item_id == item_id,
                    IngestionItem.status == "pending",
                )
                .values(status="running", started_at=now)
            )
            return result.rowcount == 1

    def succeed(self, item: WorkItem, loaded: LoadedLaw, now: datetime) -> None:
        reference, document = item.reference, loaded.document
        if (
            reference.law_id != document.law_id
            or reference.effective_on != document.effective_from
            or reference.promulgated_on != document.promulgated_on
        ):
            raise RecordError("source_reference_mismatch")
        with self.transaction() as connection:
            record = connection.execute(
                select(IngestionItem)
                .where(
                    IngestionItem.item_id == item.item_id,
                )
                .with_for_update()
            ).one()
            if record.status != "running" or (
                record.source_id,
                record.master_id,
                record.effective_on,
            ) != (reference.law_id, reference.master_id, reference.effective_on):
                raise RecordError("item_state_conflict")
            connection.execute(
                pg_insert(LawSource)
                .values(
                    source_id=reference.law_id,
                )
                .on_conflict_do_nothing()
            )
            version_id = connection.execute(
                pg_insert(LawVersion)
                .values(
                    source_id=reference.law_id,
                    master_id=reference.master_id,
                    version_key=document.version_key,
                    title=document.title,
                    source_url=(
                        "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq="
                        + reference.master_id
                        + "&efYd="
                        + reference.effective_on.strftime("%Y%m%d")
                    ),
                    promulgated_on=document.promulgated_on,
                    effective_from=document.effective_from,
                )
                .on_conflict_do_nothing(constraint="uq_law_version_reference")
                .returning(
                    LawVersion.version_id,
                )
            ).scalar_one_or_none()
            if version_id is None:
                version = connection.execute(
                    select(LawVersion).where(
                        LawVersion.source_id == reference.law_id,
                        LawVersion.master_id == reference.master_id,
                        LawVersion.effective_from == reference.effective_on,
                    )
                ).one()
                if (version.version_key, version.title, version.promulgated_on) != (
                    document.version_key,
                    document.title,
                    document.promulgated_on,
                ):
                    raise RecordError("version_metadata_conflict")
                version_id = version.version_id
            digest = sha256(document.raw_source).digest()
            snapshot_id = connection.execute(
                pg_insert(LawSnapshot)
                .values(
                    version_id=version_id,
                    source_format=document.source_format,
                    raw_source=document.raw_source,
                    raw_sha256=digest,
                    collected_at=document.collected_at,
                )
                .on_conflict_do_nothing(constraint="uq_law_snapshot_content")
                .returning(
                    LawSnapshot.snapshot_id,
                )
            ).scalar_one_or_none()
            if snapshot_id is None:
                snapshot_id = connection.execute(
                    select(LawSnapshot.snapshot_id).where(
                        LawSnapshot.version_id == version_id,
                        LawSnapshot.source_format == document.source_format,
                        LawSnapshot.raw_sha256 == digest,
                    )
                ).scalar_one()
            connection.execute(
                update(IngestionItem)
                .where(
                    IngestionItem.item_id == item.item_id,
                )
                .values(
                    status="succeeded",
                    finished_at=now,
                    snapshot_id=snapshot_id,
                    attempted_format=document.source_format,
                    fallback_reason=loaded.fallback_reason,
                )
            )

    def fail(self, item_id: UUID, error: CollectionFailure, now: datetime) -> None:
        with self.transaction() as connection:
            result = connection.execute(
                update(IngestionItem)
                .where(
                    IngestionItem.item_id == item_id,
                    IngestionItem.status.in_(["pending", "running"]),
                )
                .values(
                    status="failed",
                    finished_at=now,
                    error_stage=error.stage,
                    error_code=error.code,
                    retry_not_before=error.retry_not_before,
                    attempted_format=error.attempted_format,
                    fallback_reason=error.fallback_reason,
                )
            )
            if result.rowcount != 1:
                raise RecordError("item_state_conflict")

    def fail_listing(self, run_id: UUID, error: CollectionFailure, now: datetime) -> RunReport:
        with self.transaction() as connection:
            result = connection.execute(
                update(IngestionRun)
                .where(
                    IngestionRun.run_id == run_id,
                    IngestionRun.status == "listing",
                )
                .values(
                    status="failed",
                    finished_at=now,
                    error_stage=error.stage,
                    error_code=error.code,
                    retry_not_before=error.retry_not_before,
                )
            )
            if result.rowcount != 1:
                raise RecordError("run_state_conflict")
            return RunReport(run_id=run_id, status="failed", total=None, succeeded=0, failed=0)

    def _report(self, connection: Connection, run: Row[Any]) -> RunReport:
        counts = dict(
            connection.execute(
                select(IngestionItem.status, func.count())
                .where(
                    IngestionItem.run_id == run.run_id,
                )
                .group_by(IngestionItem.status)
            ).all()
        )
        return RunReport(
            run.run_id,
            run.status,
            run.expected_count,
            counts.get("succeeded", 0),
            counts.get("failed", 0),
        )

    def _complete(
        self, connection: Connection, run: Row[Any], now: datetime, error_code: str | None = None
    ) -> RunReport:
        report = self._report(connection, run)
        if report.succeeded + report.failed != run.expected_count:
            raise RecordError("unfinished_items")
        status = (
            "succeeded" if report.failed == 0 else "failed" if report.succeeded == 0 else "partial"
        )
        if run.status == "running":
            connection.execute(
                update(IngestionRun)
                .where(IngestionRun.run_id == run.run_id)
                .values(
                    status=status,
                    finished_at=now,
                    error_stage="runner" if error_code else None,
                    error_code=error_code,
                )
            )
        elif run.status != status:
            raise RecordError("run_state_conflict")
        return replace(report, status=status)

    def finish(self, run_id: UUID, now: datetime) -> RunReport:
        with self.transaction() as connection:
            run = connection.execute(
                select(IngestionRun)
                .where(
                    IngestionRun.run_id == run_id,
                )
                .with_for_update()
            ).one()
            return self._complete(connection, run, now)

    def _interrupt(self, connection: Connection, run: Row[Any], code: str, now: datetime) -> None:
        if run.status not in {"listing", "running"}:
            return
        if run.status == "listing":
            connection.execute(
                update(IngestionRun)
                .where(IngestionRun.run_id == run.run_id)
                .values(
                    status="failed",
                    finished_at=now,
                    error_stage="runner",
                    error_code=code,
                )
            )
            return
        connection.execute(
            update(IngestionItem)
            .where(
                IngestionItem.run_id == run.run_id,
                IngestionItem.status.in_(["pending", "running"]),
            )
            .values(status="failed", finished_at=now, error_stage="runner", error_code=code)
        )
        self._complete(connection, run, now, error_code=code)

    def interrupt(self, run_id: UUID, code: str, now: datetime) -> None:
        with self.transaction() as connection:
            run = connection.execute(
                select(IngestionRun)
                .where(
                    IngestionRun.run_id == run_id,
                )
                .with_for_update()
            ).one()
            self._interrupt(connection, run, code, now)

    def prepare_retry(
        self, parent_id: UUID, limits: CollectionScope, now: datetime
    ) -> RetryPlan | RunReport:
        with self.transaction() as connection:
            parent = connection.execute(
                select(IngestionRun)
                .where(
                    IngestionRun.run_id == parent_id,
                )
                .with_for_update()
            ).one_or_none()
            if parent is None:
                raise RecordError("unknown_run")
            child = connection.execute(
                select(IngestionRun).where(
                    IngestionRun.retry_of_run_id == parent_id,
                )
            ).one_or_none()
            if child is not None:
                return self._report(connection, child)
            if parent.status in {"listing", "running"}:
                if parent.expires_at is None:
                    raise RecordError("run_deadline_unknown")
                if parent.expires_at > now:
                    raise RecordError("run_still_active")
                self._interrupt(connection, parent, "deadline_exceeded", now)
                parent = connection.execute(
                    select(IngestionRun).where(
                        IngestionRun.run_id == parent_id,
                    )
                ).one()
            if parent.status == "succeeded":
                return self._report(connection, parent)
            if parent.retry_depth >= 3:
                raise RecordError("retry_limit_exceeded")
            parent_report = self._report(connection, parent)
            if (
                parent.expected_count is not None
                and parent_report.succeeded + parent_report.failed != parent.expected_count
            ):
                raise RecordError("inconsistent_parent")
            scope = replace(limits, query=parent.query, history=parent.history)
            failed = connection.execute(
                select(IngestionItem).where(
                    IngestionItem.run_id == parent_id,
                    IngestionItem.status == "failed",
                )
            ).all()
            retry_times = [row.retry_not_before for row in failed if row.retry_not_before]
            if parent.retry_not_before:
                retry_times.append(parent.retry_not_before)
            delay = max(
                float(2 ** (parent.retry_depth + 1)),
                max(((stamp - now).total_seconds() for stamp in retry_times), default=0),
            )
            if delay > 30:
                raise RecordError("retry_not_due")
            if delay >= scope.max_seconds:
                raise RecordError("retry_time_budget_too_small")
            needs_listing = parent.expected_count is None
            if not needs_listing and not failed:
                raise RecordError("no_failed_targets")
            run_id = connection.execute(
                insert(IngestionRun)
                .values(
                    query=scope.query,
                    history=scope.history,
                    started_at=now,
                    expires_at=now + timedelta(seconds=scope.max_seconds + 60),
                    retry_depth=parent.retry_depth + 1,
                    retry_of_run_id=parent_id,
                    status="listing" if needs_listing else "running",
                    expected_count=None if needs_listing else len(failed),
                )
                .returning(IngestionRun.run_id)
            ).scalar_one()
            if needs_listing:
                return RetryPlan(run_id, scope, None, delay)
            items = []
            for previous in failed:
                item_id = connection.execute(
                    insert(IngestionItem)
                    .values(
                        run_id=run_id,
                        source_id=previous.source_id,
                        master_id=previous.master_id,
                        effective_on=previous.effective_on,
                        promulgated_on=previous.promulgated_on,
                    )
                    .returning(IngestionItem.item_id)
                ).scalar_one()
                reference = LawListEntry(
                    previous.source_id,
                    previous.master_id,
                    None,
                    previous.effective_on,
                    previous.promulgated_on,
                )
                items.append(WorkItem(item_id, reference))
            return RetryPlan(run_id, scope, tuple(items), delay)
