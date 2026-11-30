from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from law_rag_api.ingestion import (
    CollectionInterrupted,
    CollectionScope,
    WorkItem,
    run_collection,
)
from law_rag_api.law_documents import LawListEntry

NOW = datetime(2026, 11, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "options",
    [
        {"query": " "},
        {"max_items": 0},
        {"max_pages": True},
        {"max_seconds": float("nan")},
        {"max_source_bytes": 0},
    ],
)
def test_invalid_scope_is_rejected_before_execution(options) -> None:
    with pytest.raises(ValueError):
        CollectionScope(**({"query": "태양광"} | options))


def test_expired_job_does_not_start_a_new_external_call() -> None:
    source, records = MagicMock(), MagicMock()
    reference = LawListEntry("1", "2", "예시", NOW.date(), NOW.date())
    item = WorkItem(uuid4(), reference)
    source.discover.return_value = (reference,)
    records.targets.return_value = (item,)
    clock = iter([0, 10])
    run_collection(
        CollectionScope("태양광", max_seconds=5),
        source,
        records,
        clock=lambda: next(clock),
        now=lambda: NOW,
    )
    source.load.assert_not_called()
    assert records.fail.call_args.args[1].code == "budget_exceeded"


def test_unexpected_provider_error_exposes_only_run_identifier() -> None:
    source, records = MagicMock(), MagicMock()
    records.start.return_value = uuid4()
    source.discover.side_effect = RuntimeError("private-value")
    with pytest.raises(CollectionInterrupted) as error:
        run_collection(CollectionScope("태양광"), source, records)
    assert error.value.run_id == records.start.return_value
    assert error.value.code == "internal_error"
    assert "private-value" not in str(error.value)
