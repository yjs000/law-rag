import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import replace
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.exc import ProgrammingError
from test_reference_storage import NOW, agency, rule
from test_retrieval import corpus as corpus
from test_retrieval import vector

from law_rag_api.administrative_rules import parse_administrative_rule
from law_rag_api.embedding_jobs import embed_and_store
from law_rag_api.nvidia_embeddings import EmbeddingBatch
from law_rag_api.publication import PublicationError
from law_rag_api.reference_publication import (
    publish_reference_snapshot,
    reference_snapshot_documents,
)
from law_rag_api.reference_storage import store_reference_document
from law_rag_api.vector_store import VectorStoreError, open_vector_store


def stage(engine, sid, *, subset=None, max_chars=1600, overlap=160):
    snapshot = reference_snapshot_documents(engine, sid, max_chars=max_chars, overlap=overlap)
    documents = snapshot.documents if subset is None else snapshot.documents[subset]

    async def put():
        async with open_vector_store(
            SecretStr(os.environ["TEST_DATABASE_URL"]), corpus="reference"
        ) as store:
            await store.put(documents, [vector() for _ in documents])

    asyncio.run(put())
    return snapshot


def visible(engine, version_id):
    with engine.connect() as c:
        return c.execute(
            text(
                "SELECT langchain_id,snapshot_id FROM retrieval.published_reference_chunks "
                "WHERE version_id=:id"
            ),
            {"id": version_id},
        ).all()


def test_partial_reference_is_hidden_until_all_canonical_chunks_are_verified(corpus):
    sid = store_reference_document(corpus, rule()).snapshot_id
    snapshot = stage(corpus, sid, subset=slice(0, 1))
    with pytest.raises(PublicationError, match="incomplete_index_snapshot"):
        publish_reference_snapshot(corpus, sid)
    assert not visible(corpus, snapshot.version_id)
    stage(corpus, sid, subset=slice(1, None))
    published = publish_reference_snapshot(corpus, sid)
    assert published.chunk_count == len(snapshot.documents) == 2
    assert {str(r.langchain_id) for r in visible(corpus, snapshot.version_id)} == {
        d.id for d in snapshot.documents
    }
    with corpus.connect() as c:
        limits = c.scalar(text("SELECT unprocessed FROM retrieval.published_references"))
        assert limits["source_paths"] and limits["skipped_ranges"]


def test_failed_refresh_preserves_old_complete_rows_then_switches_all_at_once(corpus):
    old_sid = store_reference_document(corpus, rule()).snapshot_id
    old = stage(corpus, old_sid)
    publish_reference_snapshot(corpus, old_sid)
    new_sid = store_reference_document(
        corpus, replace(rule(changed=True), collected_at=NOW + timedelta(seconds=1))
    ).snapshot_id
    new = stage(corpus, new_sid, subset=slice(0, 1))
    assert new.version_id == old.version_id
    with pytest.raises(PublicationError, match="incomplete_index_snapshot"):
        publish_reference_snapshot(corpus, new_sid)
    assert {r.snapshot_id for r in visible(corpus, old.version_id)} == {old_sid}
    stage(corpus, new_sid, subset=slice(1, None))
    publish_reference_snapshot(corpus, new_sid)
    assert {r.snapshot_id for r in visible(corpus, old.version_id)} == {new_sid}
    with corpus.connect() as c:
        assert c.scalar(
            text("SELECT count(*) FROM retrieval.reference_chunks WHERE snapshot_id=:id"),
            {"id": old_sid},
        ) == len(old.documents)
    with pytest.raises(PublicationError, match="stale_reference_snapshot"):
        publish_reference_snapshot(corpus, old_sid)


def test_changed_official_version_preserves_old_manifest_and_vectors(corpus):
    old_sid = store_reference_document(corpus, rule()).snapshot_id
    old = stage(corpus, old_sid)
    publish_reference_snapshot(corpus, old_sid)
    original = rule()
    payload = json.loads(original.raw_source)
    payload["AdmRulService"]["행정규칙기본정보"]["행정규칙일련번호"] = "2100000274035"
    newer = parse_administrative_rule(
        json.dumps(payload).encode(),
        expected_rule_id="33702",
        expected_version_id="2100000274035",
        collected_at=NOW + timedelta(seconds=1),
    )
    sid = store_reference_document(corpus, newer).snapshot_id
    new = stage(corpus, sid)
    publish_reference_snapshot(corpus, sid)
    assert new.version_id != old.version_id
    assert len(visible(corpus, new.version_id)) == len(visible(corpus, old.version_id)) == 2


def test_manifest_pins_split_configuration_and_unchanged_raw_refetch_needs_no_new_vectors(corpus):
    document = rule()
    sid = store_reference_document(corpus, document).snapshot_id
    old = stage(corpus, sid)
    first = publish_reference_snapshot(corpus, sid)
    small = stage(corpus, sid, max_chars=32, overlap=4)
    publish_reference_snapshot(corpus, sid, max_chars=32, overlap=4)
    ids = {str(r.langchain_id) for r in visible(corpus, old.version_id)}
    assert ids == {d.id for d in small.documents} and not ids & {d.id for d in old.documents}
    assert (
        store_reference_document(
            corpus, replace(document, collected_at=NOW + timedelta(days=1))
        ).snapshot_id
        == sid
    )
    fresh = publish_reference_snapshot(corpus, sid, max_chars=32, overlap=4)
    assert fresh.source_checked_at > first.source_checked_at


def test_equal_observation_times_do_not_choose_arbitrary_snapshot(corpus):
    sid = store_reference_document(corpus, rule()).snapshot_id
    stage(corpus, sid)
    publish_reference_snapshot(corpus, sid)
    other = store_reference_document(corpus, rule(changed=True)).snapshot_id
    stage(corpus, other)
    with pytest.raises(PublicationError, match="ambiguous_reference_snapshot"):
        publish_reference_snapshot(corpus, other)


def test_closed_and_noncurrent_material_is_index_data_not_legal_approval(corpus):
    for document in [agency("notice"), rule(current=False)]:
        sid = store_reference_document(corpus, document).snapshot_id
        snapshot = stage(corpus, sid)
        publish_reference_snapshot(corpus, sid)
        if document.source_kind == "agency_notice":
            assert all(
                d.metadata["article_number"] is None
                and d.metadata["observed_state"] == "closed"
                and d.metadata["effective_from"] is None
                for d in snapshot.documents
            )
        else:
            assert all(
                d.metadata["reported_current"] is False and d.metadata["effective_until"] is None
                for d in snapshot.documents
            )
    with corpus.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM retrieval.published_snapshots")) == 0


def test_persisted_reference_batches_are_reused_by_a_new_store_without_model_calls(corpus):
    sid = store_reference_document(corpus, agency()).snapshot_id
    snapshot = reference_snapshot_documents(corpus, sid)

    class Model:
        calls = 0

        async def run_batch(self, texts, **kwargs):
            assert kwargs.get("kind", "passage") == "passage"
            self.calls += 1
            return EmbeddingBatch([vector() for _ in texts], 1)

    model = Model()

    async def run():
        async with open_vector_store(
            SecretStr(os.environ["TEST_DATABASE_URL"]), corpus="reference"
        ) as store:
            return await embed_and_store(snapshot.documents, model, store)

    first = asyncio.run(run())
    again = asyncio.run(run())
    assert first.model_calls == model.calls == 1 and again.model_calls == 0
    assert first.stored == again.stored == len(snapshot.documents)
    publish_reference_snapshot(corpus, sid)


def test_reference_chunks_cannot_be_written_through_default_national_store(corpus):
    sid = store_reference_document(corpus, rule()).snapshot_id
    snapshot = reference_snapshot_documents(corpus, sid)

    async def run():
        async with open_vector_store(SecretStr(os.environ["TEST_DATABASE_URL"])) as store:
            with pytest.raises(VectorStoreError, match="invalid_chunk_metadata"):
                await store.put(snapshot.documents, [vector() for _ in snapshot.documents])

    asyncio.run(run())


def test_published_reference_vectors_are_immutable_and_browser_roles_are_denied(corpus):
    sid = store_reference_document(corpus, rule()).snapshot_id
    stage(corpus, sid)
    publish_reference_snapshot(corpus, sid)
    with corpus.begin() as c:
        with pytest.raises(ProgrammingError, match="immutable chunk conflict"), c.begin_nested():
            c.execute(text("UPDATE retrieval.reference_chunks SET content='synthetic change'"))
        for role in ["anon", "authenticated"]:
            c.execute(text(f"SET LOCAL ROLE {role}"))
            for table in ["reference_chunks", "published_references", "published_reference_chunks"]:
                with pytest.raises(ProgrammingError), c.begin_nested():
                    c.execute(text(f"SELECT * FROM retrieval.{table}"))
            c.execute(text("RESET ROLE"))


def test_unknown_reference_snapshot_is_not_a_success(corpus):
    with pytest.raises(PublicationError, match="reference_snapshot_not_found"):
        reference_snapshot_documents(corpus, uuid4())


def test_new_observation_waits_for_publication_source_lock(corpus):
    sid = store_reference_document(corpus, rule()).snapshot_id
    snapshot = stage(corpus, sid)
    publishing, release, writer_waiting = Event(), Event(), Event()

    def hold(_conn, _cursor, statement, _parameters, _context, _many):
        if "INSERT INTO retrieval.published_references" in statement:
            publishing.set()
            assert release.wait(3)
        if "SELECT legal.reference_sources.source_key" in statement and publishing.is_set():
            writer_waiting.set()

    event.listen(corpus, "before_cursor_execute", hold)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            publisher = pool.submit(publish_reference_snapshot, corpus, sid)
            try:
                assert publishing.wait(3)
                writer = pool.submit(
                    store_reference_document,
                    corpus,
                    replace(rule(changed=True), collected_at=NOW + timedelta(seconds=1)),
                )
                assert writer_waiting.wait(3)
                with pytest.raises(FutureTimeout):
                    writer.result(timeout=0.15)
            finally:
                release.set()
            assert publisher.result(timeout=3).snapshot_id == sid
            assert writer.result(timeout=3).snapshot_id != sid
    finally:
        release.set()
        event.remove(corpus, "before_cursor_execute", hold)
    assert {r.snapshot_id for r in visible(corpus, snapshot.version_id)} == {sid}
