from datetime import UTC, date, datetime

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError, ProgrammingError

from law_rag_api.ingestion_models import IngestionItem, IngestionRun
from law_rag_api.source_models import LawSource, LawVersion

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def new_run(connection):
    return connection.execute(
        insert(IngestionRun)
        .values(
            query="태양광",
            history=False,
            started_at=NOW,
            expected_count=1,
        )
        .returning(IngestionRun.run_id)
    ).scalar_one()


def new_item(connection, run_id):
    return connection.execute(
        insert(IngestionItem)
        .values(
            run_id=run_id,
            source_id="1",
            master_id="2",
            effective_on=date(2026, 1, 1),
            promulgated_on=date(2025, 12, 31),
        )
        .returning(IngestionItem.item_id)
    ).scalar_one()


def test_failed_target_preserves_identity_and_retry_selection(connection) -> None:
    run_id = new_run(connection)
    item_id = new_item(connection, run_id)
    connection.execute(
        update(IngestionItem)
        .where(IngestionItem.item_id == item_id)
        .values(
            status="failed",
            finished_at=NOW,
            attempted_format="XML",
            fallback_reason="json_schema:missing_law",
            error_stage="xml_schema",
            error_code="missing_law",
        )
    )
    item = connection.execute(select(IngestionItem).where(IngestionItem.status == "failed")).one()
    assert item.master_id == "2" and item.effective_on == date(2026, 1, 1)
    assert item.fallback_reason == "json_schema:missing_law"
    assert item.snapshot_id is None


def test_finished_failure_cannot_be_erased_by_retry(connection) -> None:
    run_id = new_run(connection)
    item_id = new_item(connection, run_id)
    connection.execute(
        update(IngestionItem)
        .where(IngestionItem.item_id == item_id)
        .values(
            status="failed",
            finished_at=NOW,
            error_stage="json_transport",
            error_code="timeout",
        )
    )
    with pytest.raises(ProgrammingError, match="immutable"), connection.begin_nested():
        connection.execute(
            update(IngestionItem)
            .where(IngestionItem.item_id == item_id)
            .values(
                status="pending",
                finished_at=None,
                error_stage=None,
                error_code=None,
            )
        )
    assert connection.execute(select(IngestionItem.error_code)).scalar_one() == "timeout"


def test_success_cannot_be_recorded_without_snapshot(connection) -> None:
    run_id = new_run(connection)
    item_id = new_item(connection, run_id)
    with pytest.raises(IntegrityError):
        connection.execute(
            update(IngestionItem)
            .where(IngestionItem.item_id == item_id)
            .values(
                status="succeeded",
                attempted_format="JSON",
                finished_at=NOW,
            )
        )


def test_ingested_version_is_not_automatically_searchable(connection) -> None:
    connection.execute(insert(LawSource).values(source_id="1"))
    version_id = connection.execute(
        insert(LawVersion)
        .values(
            source_id="1",
            master_id="2",
            version_key="example",
            title="검사 예시",
            source_url="https://www.law.go.kr/",
            promulgated_on=date(2025, 1, 1),
            effective_from=date(2026, 1, 1),
        )
        .returning(LawVersion.version_id)
    ).scalar_one()
    assert connection.execute(select(LawVersion.search_state)).scalar_one() == "not_indexed"
    with pytest.raises(IntegrityError):
        connection.execute(
            update(LawVersion)
            .where(LawVersion.version_id == version_id)
            .values(
                search_state="ingestion_succeeded",
            )
        )


def test_terminal_run_requires_finish_time(connection) -> None:
    run_id = new_run(connection)
    with pytest.raises(IntegrityError):
        connection.execute(
            update(IngestionRun)
            .where(IngestionRun.run_id == run_id)
            .values(
                status="succeeded",
            )
        )
