"""Short PostgreSQL transactions for collection state and validated source snapshots."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import Connection, Engine, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from .ingestion import CollectionFailure, CollectionScope, RecordError, RunReport, WorkItem
from .ingestion_models import IngestionItem, IngestionRun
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
                    status="failed", finished_at=now, error_stage=error.stage, error_code=error.code
                )
            )
            if result.rowcount != 1:
                raise RecordError("run_state_conflict")
            return RunReport(run_id=run_id, status="failed", total=None, succeeded=0, failed=0)

    def finish(self, run_id: UUID, now: datetime) -> RunReport:
        with self.transaction() as connection:
            run = connection.execute(
                select(IngestionRun)
                .where(
                    IngestionRun.run_id == run_id,
                )
                .with_for_update()
            ).one()
            counts = dict(
                connection.execute(
                    select(
                        IngestionItem.status,
                        func.count(),
                    )
                    .where(IngestionItem.run_id == run_id)
                    .group_by(IngestionItem.status)
                ).all()
            )
            succeeded, failed = counts.get("succeeded", 0), counts.get("failed", 0)
            if succeeded + failed != run.expected_count:
                raise RecordError("unfinished_items")
            status = "succeeded" if failed == 0 else "failed" if succeeded == 0 else "partial"
            if run.status == "running":
                connection.execute(
                    update(IngestionRun)
                    .where(
                        IngestionRun.run_id == run_id,
                    )
                    .values(status=status, finished_at=now)
                )
            elif run.status != status:
                raise RecordError("run_state_conflict")
            return RunReport(
                run_id=run_id,
                status=status,
                total=run.expected_count,
                succeeded=succeeded,
                failed=failed,
            )
