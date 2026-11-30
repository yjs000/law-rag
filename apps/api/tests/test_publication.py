import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from law_rag_api.ingestion import CollectionScope, run_collection
from law_rag_api.ingestion_records import PostgreSQLCollectionRecords
from law_rag_api.law_documents import LawListEntry, LoadedLaw, parse_law_json
from law_rag_api.publication import PublicationError, publish_snapshot, snapshot_documents
from law_rag_api.vector_store import open_vector_store

NOW = datetime(2026, 11, 30, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures/official_law_excerpt.json"


@pytest.fixture
def collect(engine):
    master = str(uuid4().int)[:15]
    tick = 0

    def now():
        nonlocal tick
        tick += 1
        return NOW + timedelta(seconds=tick)

    def run(*, changed=False, history=False, master_id=None, effective=None, clock=None):
        payload = json.loads(FIXTURE.read_bytes())
        if changed:
            payload["법령"]["조문"]["조문단위"][0]["조문내용"] += "\n구조 검사용 변경"
        if effective:
            payload["법령"]["기본정보"]["시행일자"] = effective
            payload["법령"]["법령키"] = "example-" + effective
        doc = parse_law_json(json.dumps(payload).encode(), collected_at=NOW)
        reference = LawListEntry(
            doc.law_id, master_id or master, doc.title, doc.effective_from, doc.promulgated_on
        )

        class Source:
            def discover(self, scope):
                return (reference,)

            def load(self, reference, collected_at):
                return LoadedLaw(replace(doc, collected_at=collected_at), None)

        report = run_collection(
            CollectionScope("구조 검사", history=history),
            Source(),
            PostgreSQLCollectionRecords(engine),
            now=clock or now,
        )
        assert report.status == "succeeded"
        with engine.connect() as connection:
            return connection.scalar(
                text("""
                SELECT snapshot_id FROM legal.ingestion_items WHERE run_id=:id
            """),
                {"id": report.run_id},
            )

    return run


def store_chunks(engine, snapshot_id, *, subset=None, max_chars=1600, overlap=160):
    snapshot = snapshot_documents(engine, snapshot_id, max_chars=max_chars, overlap=overlap)
    documents = snapshot.documents if subset is None else snapshot.documents[subset]

    async def scenario():
        async with open_vector_store(SecretStr(os.environ["TEST_DATABASE_URL"])) as store:
            await store.put(documents, [[1.0] + [0.0] * 4095 for _ in documents])

    asyncio.run(scenario())
    return snapshot


def visible(engine, version_id):
    with engine.connect() as connection:
        return connection.execute(
            text("""
            SELECT langchain_id,snapshot_id FROM retrieval.published_chunks WHERE version_id=:id
        """),
            {"id": version_id},
        ).all()


def test_partial_snapshot_is_hidden_until_every_expected_chunk_is_verified(engine, collect):
    sid = collect()
    snapshot = store_chunks(engine, sid, subset=slice(0, 2))
    with pytest.raises(PublicationError, match="incomplete_index_snapshot"):
        publish_snapshot(engine, sid)
    assert visible(engine, snapshot.version_id) == []
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT search_state FROM legal.law_versions WHERE version_id=:id"),
                {"id": snapshot.version_id},
            )
            == "not_indexed"
        )
    store_chunks(engine, sid, subset=slice(2, None))
    publication = publish_snapshot(engine, sid)
    assert publication.chunk_count == len(snapshot.documents) == 3
    assert publication.current_checked_at is not None
    assert {str(row.langchain_id) for row in visible(engine, snapshot.version_id)} == {
        doc.id for doc in snapshot.documents
    }


def test_failed_refresh_keeps_old_complete_snapshot_then_switches_all_at_once(engine, collect):
    old_sid = collect()
    old = store_chunks(engine, old_sid)
    publish_snapshot(engine, old_sid)
    new_sid = collect(changed=True)
    new = store_chunks(engine, new_sid, subset=slice(0, 1))
    assert new.version_id == old.version_id
    with pytest.raises(PublicationError, match="incomplete_index_snapshot"):
        publish_snapshot(engine, new_sid)
    assert {r.snapshot_id for r in visible(engine, old.version_id)} == {old_sid}
    store_chunks(engine, new_sid, subset=slice(1, None))
    publish_snapshot(engine, new_sid)
    assert {r.snapshot_id for r in visible(engine, old.version_id)} == {new_sid}
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM retrieval.chunks WHERE snapshot_id=:id"), {"id": old_sid}
            )
            == 3
        )
    with pytest.raises(PublicationError, match="stale_source_snapshot"):
        publish_snapshot(engine, old_sid)


def test_publication_pins_exact_chunk_configuration_not_every_row_of_snapshot(engine, collect):
    sid = collect()
    normal = store_chunks(engine, sid)
    publish_snapshot(engine, sid)
    different = store_chunks(engine, sid, max_chars=80, overlap=10)
    publish_snapshot(engine, sid, max_chars=80, overlap=10)
    ids = {str(row.langchain_id) for row in visible(engine, normal.version_id)}
    assert ids == {doc.id for doc in different.documents}
    assert not ids & {doc.id for doc in normal.documents}


def test_old_legal_version_is_preserved_when_new_version_is_published(engine, collect):
    old_sid = collect(history=True, effective="20260101")
    old = store_chunks(engine, old_sid)
    first = publish_snapshot(engine, old_sid)
    assert first.current_checked_at is None
    new_sid = collect(master_id=str(uuid4().int)[:15], effective="20260918")
    new = store_chunks(engine, new_sid)
    publish_snapshot(engine, new_sid)
    assert new.version_id != old.version_id
    assert len(visible(engine, old.version_id)) == len(visible(engine, new.version_id)) == 3


def test_refetch_of_identical_raw_source_updates_verification_without_reembedding(engine, collect):
    sid = collect()
    snapshot = store_chunks(engine, sid)
    first = publish_snapshot(engine, sid)
    assert collect() == sid
    second = publish_snapshot(engine, sid)
    assert second.source_checked_at > first.source_checked_at
    assert len(visible(engine, snapshot.version_id)) == 3


def test_ambiguous_source_time_does_not_choose_a_snapshot_by_random_uuid(engine, collect):
    old_sid = collect(clock=lambda: NOW)
    store_chunks(engine, old_sid)
    publish_snapshot(engine, old_sid)
    new_sid = collect(changed=True, clock=lambda: NOW)
    store_chunks(engine, new_sid)
    with pytest.raises(PublicationError, match="ambiguous_source_snapshot"):
        publish_snapshot(engine, new_sid)


def test_failure_between_manifest_and_ready_rolls_back_both(engine, collect):
    sid = collect()
    snapshot = store_chunks(engine, sid)

    def fail(connection, cursor, statement, parameters, context, many):
        if "UPDATE legal.law_versions SET search_state='ready'" in statement:
            raise SQLAlchemyError("synthetic failure")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(PublicationError, match="snapshot_publication_failed"):
            publish_snapshot(engine, sid)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert visible(engine, snapshot.version_id) == []
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM retrieval.published_snapshots WHERE version_id=:id"),
                {"id": snapshot.version_id},
            )
            == 0
        )
    publish_snapshot(engine, sid)
    assert len(visible(engine, snapshot.version_id)) == 3


def test_reader_sees_old_snapshot_during_transaction_and_new_after_commit(engine, collect):
    old_sid = collect()
    old = store_chunks(engine, old_sid)
    publish_snapshot(engine, old_sid)
    new_sid = collect(changed=True)
    store_chunks(engine, new_sid)
    staged, release = Event(), Event()

    def pause(connection, cursor, statement, parameters, context, many):
        if "INSERT INTO retrieval.published_snapshots" in statement:
            staged.set()
            assert release.wait(5)

    event.listen(engine, "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(publish_snapshot, engine, new_sid)
            try:
                assert staged.wait(5)
                assert {row.snapshot_id for row in visible(engine, old.version_id)} == {old_sid}
            finally:
                release.set()
            task.result(timeout=5)
    finally:
        event.remove(engine, "after_cursor_execute", pause)
    assert {row.snapshot_id for row in visible(engine, old.version_id)} == {new_sid}


def test_incomplete_manifest_is_fail_closed_even_if_pointer_was_modified(engine, collect):
    sid = collect()
    snapshot = store_chunks(engine, sid)
    publish_snapshot(engine, sid)
    with engine.begin() as connection:
        connection.execute(
            text("""
            UPDATE retrieval.published_snapshots SET chunk_ids=array_append(chunk_ids,:missing),
                chunk_count=chunk_count+1 WHERE version_id=:id
        """),
            {"missing": uuid4(), "id": snapshot.version_id},
        )
    assert visible(engine, snapshot.version_id) == []


def test_anonymous_cannot_read_publication_or_query_view(connection):
    connection.execute(text("SET LOCAL ROLE anon"))
    for table in ("published_snapshots", "published_chunks"):
        with pytest.raises(ProgrammingError), connection.begin_nested():
            connection.execute(text(f"SELECT * FROM retrieval.{table}"))
    connection.execute(text("RESET ROLE"))


def test_unknown_snapshot_and_mismatched_metadata_cannot_be_published(engine, collect):
    with pytest.raises(PublicationError, match="snapshot_not_found"):
        publish_snapshot(engine, uuid4())
    sid = collect()
    snapshot = snapshot_documents(engine, sid)
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE legal.law_versions SET title='잘못된 metadata' WHERE version_id=:id"),
            {"id": snapshot.version_id},
        )
    with pytest.raises(PublicationError, match="snapshot_metadata_mismatch"):
        publish_snapshot(engine, sid)
    assert visible(engine, snapshot.version_id) == []
