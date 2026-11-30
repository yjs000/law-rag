from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Connection, event, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql.dml import Update

from law_rag_api.ingestion import CollectionFailure, CollectionScope, run_collection
from law_rag_api.ingestion_models import IngestionItem
from law_rag_api.ingestion_records import PostgreSQLCollectionRecords
from law_rag_api.law_documents import LawListEntry, LoadedLaw, parse_law_json
from law_rag_api.source_models import LawVersion

NOW = datetime(2026, 11, 30, tzinfo=UTC)
DOCUMENT = parse_law_json(
    (Path(__file__).parent / "fixtures/official_law_excerpt.json").read_bytes(),
    collected_at=NOW,
)
REFERENCE = LawListEntry(
    DOCUMENT.law_id, "222222", DOCUMENT.title, DOCUMENT.effective_from, DOCUMENT.promulgated_on
)


class Source:
    def __init__(self, fail_second=False):
        self.fail_second = fail_second
        self.loaded = 0

    def discover(self, scope):
        return (
            (REFERENCE, replace(REFERENCE, master_id="333333"))
            if self.fail_second
            else (REFERENCE,)
        )

    def load(self, reference, collected_at):
        self.loaded += 1
        if reference.master_id == "333333":
            raise CollectionFailure("json_transport", "timeout", attempted_format="JSON")
        return LoadedLaw(DOCUMENT, None)


def test_scoped_collection_persists_only_validated_sources(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    report = run_collection(CollectionScope("검사 예시"), Source(), records, now=lambda: NOW)
    assert report.status == "succeeded" and report.total == report.succeeded == 1
    with engine.connect() as connection:
        item = connection.execute(
            select(IngestionItem).where(IngestionItem.run_id == report.run_id)
        ).one()
        assert item.status == "succeeded" and item.snapshot_id is not None
        assert (
            connection.execute(
                select(LawVersion.search_state).where(
                    LawVersion.source_id == REFERENCE.law_id,
                    LawVersion.master_id == REFERENCE.master_id,
                )
            ).scalar_one()
            == "not_indexed"
        )


def test_partial_failure_never_becomes_total_success(engine) -> None:
    report = run_collection(
        CollectionScope("부분 실패 예시"),
        Source(True),
        PostgreSQLCollectionRecords(engine),
        now=lambda: NOW,
    )
    assert (report.status, report.total, report.succeeded, report.failed) == ("partial", 2, 1, 1)
    with engine.connect() as connection:
        failed = connection.execute(
            select(IngestionItem).where(
                IngestionItem.run_id == report.run_id,
                IngestionItem.status == "failed",
            )
        ).one()
        assert failed.error_code == "timeout" and failed.snapshot_id is None


def test_repeated_collection_reuses_snapshot_without_overwriting_history(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    first = run_collection(CollectionScope("반복 검사"), Source(), records, now=lambda: NOW)
    second = run_collection(CollectionScope("반복 검사"), Source(), records, now=lambda: NOW)
    assert first.run_id != second.run_id
    with engine.connect() as connection:
        snapshots = (
            connection.execute(
                select(IngestionItem.snapshot_id).where(
                    IngestionItem.run_id.in_([first.run_id, second.run_id]),
                )
            )
            .scalars()
            .all()
        )
        assert len(snapshots) == 2 and snapshots[0] == snapshots[1]


def test_budget_keeps_unattempted_target_visible(engine) -> None:
    source = Source(True)
    report = run_collection(
        CollectionScope("예산 검사", max_items=1),
        source,
        PostgreSQLCollectionRecords(engine),
        now=lambda: NOW,
    )
    assert report.status == "partial" and source.loaded == 1
    with engine.connect() as connection:
        assert (
            connection.execute(
                select(IngestionItem.error_code).where(
                    IngestionItem.run_id == report.run_id,
                    IngestionItem.status == "failed",
                )
            ).scalar_one()
            == "budget_exceeded"
        )


def test_storage_failure_rolls_back_source_and_success_together(engine, monkeypatch) -> None:
    original = Connection.execute

    def broken(self, statement, *args, **kwargs):
        if (
            isinstance(statement, Update)
            and statement.table.name == "ingestion_items"
            and statement.compile().params.get("status") == "succeeded"
        ):
            raise SQLAlchemyError("private-value")
        return original(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute", broken)

    class NewVersionSource(Source):
        def discover(self, scope):
            return (replace(REFERENCE, master_id="444444"),)

    report = run_collection(
        CollectionScope("저장 실패 검사"),
        NewVersionSource(),
        PostgreSQLCollectionRecords(engine),
        now=lambda: NOW,
    )
    assert report.status == "failed" and report.succeeded == 0
    with engine.connect() as connection:
        item = connection.execute(
            select(IngestionItem).where(IngestionItem.run_id == report.run_id)
        ).one()
        assert item.error_code == "storage_failed" and item.snapshot_id is None
        assert (
            connection.execute(
                select(func.count())
                .select_from(LawVersion)
                .where(
                    LawVersion.master_id == "444444",
                )
            ).scalar_one()
            == 0
        )


def test_no_database_transaction_spans_external_requests(engine) -> None:
    active = [0]

    def checkout(*args):
        active[0] += 1

    def checkin(*args):
        active[0] -= 1

    class ObservedSource(Source):
        def discover(self, scope):
            assert active[0] == 0
            return super().discover(scope)

        def load(self, reference, collected_at):
            assert active[0] == 0
            return super().load(reference, collected_at)

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    try:
        report = run_collection(
            CollectionScope("연결 경계 검사"),
            ObservedSource(),
            PostgreSQLCollectionRecords(engine),
            now=lambda: NOW,
        )
        assert report.status == "succeeded" and active[0] == 0
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


def test_source_byte_budget_does_not_store_a_partial_document(engine) -> None:
    report = run_collection(
        CollectionScope("원문 예산 검사", max_source_bytes=1),
        Source(),
        PostgreSQLCollectionRecords(engine),
        now=lambda: NOW,
    )
    assert report.status == "failed" and report.succeeded == 0
    with engine.connect() as connection:
        item = connection.execute(
            select(IngestionItem).where(IngestionItem.run_id == report.run_id)
        ).one()
        assert item.error_code == "source_budget_exceeded" and item.snapshot_id is None
