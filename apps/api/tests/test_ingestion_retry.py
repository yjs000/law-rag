from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError

from law_rag_api.ingestion import (
    CollectionFailure,
    CollectionInterrupted,
    CollectionScope,
    RecordError,
    RunReport,
    run_collection,
)
from law_rag_api.ingestion_models import IngestionItem, IngestionRun
from law_rag_api.ingestion_records import PostgreSQLCollectionRecords
from law_rag_api.ingestion_retry import RetryPlan, retry_collection
from law_rag_api.law_documents import LawListEntry, LoadedLaw, parse_law_json

NOW = datetime(2026, 11, 30, tzinfo=UTC)
DOCUMENT = parse_law_json(
    (Path(__file__).parent / "fixtures/official_law_excerpt.json").read_bytes(), collected_at=NOW
)
REFERENCE = LawListEntry(
    DOCUMENT.law_id, "777771", DOCUMENT.title, DOCUMENT.effective_from, DOCUMENT.promulgated_on
)


class Source:
    def __init__(self, fail=False, partial=False, cooldown=None):
        self.fail, self.partial, self.cooldown = fail, partial, cooldown
        self.loaded, self.discovered = [], 0

    def discover(self, scope):
        self.discovered += 1
        return (REFERENCE, replace(REFERENCE, master_id="777772")) if self.partial else (REFERENCE,)

    def load(self, reference, collected_at):
        self.loaded.append(reference.master_id)
        if self.fail or (self.partial and reference.master_id == "777772"):
            raise CollectionFailure("json_transport", "timeout", retry_not_before=self.cooldown)
        return LoadedLaw(DOCUMENT, None)


def retry(records, parent_id, source, at=NOW):
    return retry_collection(
        parent_id,
        CollectionScope("must not replace original query"),
        source,
        records,
        now=lambda: at,
        pause=lambda seconds: None,
    )


def test_only_failed_targets_retry_and_old_failure_stays(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("원래 범위"), Source(partial=True), records, now=lambda: NOW
    )
    source = Source()
    child = retry(records, parent.run_id, source)
    assert child.status == "succeeded" and child.total == 1
    assert source.loaded == ["777772"] and source.discovered == 0
    with engine.connect() as connection:
        old = connection.execute(
            select(IngestionItem).where(
                IngestionItem.run_id == parent.run_id,
                IngestionItem.status == "failed",
            )
        ).one()
        assert old.error_code == "timeout"
        record = connection.execute(
            select(IngestionRun).where(IngestionRun.run_id == child.run_id)
        ).one()
        assert record.retry_of_run_id == parent.run_id and record.retry_depth == 1
        assert record.query == "원래 범위"


def test_duplicate_retry_returns_existing_child_without_new_api_calls(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("중복 재시도"), Source(fail=True), records, now=lambda: NOW
    )
    first = retry(records, parent.run_id, Source())
    source = Source()
    second = retry(records, parent.run_id, source)
    assert first == second
    assert source.loaded == [] and source.discovered == 0


def test_concurrent_retry_preparation_creates_exactly_one_child(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("동시 재시도"), Source(fail=True), records, now=lambda: NOW
    )
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(
            workers.map(
                lambda _: records.prepare_retry(parent.run_id, CollectionScope("제한"), NOW),
                range(2),
            )
        )
    assert sum(isinstance(result, RetryPlan) for result in results) == 1
    assert sum(isinstance(result, RunReport) for result in results) == 1
    with engine.connect() as connection:
        assert (
            connection.execute(
                select(func.count())
                .select_from(IngestionRun)
                .where(
                    IngestionRun.retry_of_run_id == parent.run_id,
                )
            ).scalar_one()
            == 1
        )


def test_retry_depth_is_bounded(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("횟수 제한"), Source(fail=True), records, now=lambda: NOW
    )
    for _ in range(3):
        parent = retry(records, parent.run_id, Source(fail=True))
    with pytest.raises(RecordError, match="retry_limit_exceeded"):
        retry(records, parent.run_id, Source())


def test_rate_limit_time_is_preserved_and_not_retried_early(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("요청 제한"),
        Source(fail=True, cooldown=NOW + timedelta(seconds=90)),
        records,
        now=lambda: NOW,
    )
    with pytest.raises(RecordError, match="retry_not_due"):
        retry(records, parent.run_id, Source())
    report = retry(records, parent.run_id, Source(), at=NOW + timedelta(seconds=100))
    assert report.status == "succeeded"


def test_active_job_is_not_stolen_and_expired_worker_cannot_publish(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    run_id = records.start(CollectionScope("중단 복구"), NOW)
    item = records.targets(run_id, (REFERENCE,))[0]
    assert records.claim(item.item_id, NOW)
    with pytest.raises(RecordError, match="run_still_active"):
        retry(records, run_id, Source())
    recovered = retry(records, run_id, Source(), at=NOW + timedelta(seconds=400))
    assert recovered.status == "succeeded"
    with pytest.raises(RecordError, match="item_state_conflict"):
        records.succeed(item, LoadedLaw(DOCUMENT, None), NOW + timedelta(seconds=401))


def test_listing_failure_retries_original_scope(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)

    class BrokenListing(Source):
        def discover(self, scope):
            raise CollectionFailure("listing", "timeout")

    parent = run_collection(CollectionScope("목록 복구"), BrokenListing(), records, now=lambda: NOW)
    source = Source()
    child = retry(records, parent.run_id, source)
    assert child.status == "succeeded" and source.discovered == 1


def test_insufficient_retry_time_does_not_create_a_child(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("시간 경계"), Source(fail=True), records, now=lambda: NOW
    )
    with pytest.raises(RecordError, match="retry_time_budget_too_small"):
        records.prepare_retry(parent.run_id, CollectionScope("제한", max_seconds=1), NOW)
    with engine.connect() as connection:
        assert (
            connection.execute(
                select(func.count())
                .select_from(IngestionRun)
                .where(
                    IngestionRun.retry_of_run_id == parent.run_id,
                )
            ).scalar_one()
            == 0
        )


def test_cancelled_worker_closes_ledger_before_explicit_retry(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)

    class CancelSource(Source):
        def load(self, reference, collected_at):
            raise KeyboardInterrupt()

    with pytest.raises(CollectionInterrupted) as error:
        run_collection(CollectionScope("취소 복구"), CancelSource(), records, now=lambda: NOW)
    assert error.value.code == "cancelled"
    with engine.connect() as connection:
        previous = connection.execute(
            select(IngestionRun).where(IngestionRun.run_id == error.value.run_id)
        ).one()
        assert previous.status == "failed" and previous.error_code == "cancelled"
    assert retry(records, error.value.run_id, Source()).status == "succeeded"


def test_database_also_rejects_excessive_retry_depth(engine) -> None:
    records = PostgreSQLCollectionRecords(engine)
    parent = run_collection(
        CollectionScope("DB 횟수 제한"), Source(fail=True), records, now=lambda: NOW
    )
    with engine.begin() as connection:
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(
                insert(IngestionRun).values(
                    query="검사",
                    history=False,
                    started_at=NOW,
                    retry_of_run_id=parent.run_id,
                    retry_depth=4,
                )
            )
