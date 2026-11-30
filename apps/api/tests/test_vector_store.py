import asyncio
import json
import os
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import insert, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, ProgrammingError

from law_rag_api.law_chunks import chunk_law
from law_rag_api.law_documents import parse_law_json
from law_rag_api.source_models import LawSnapshot, LawSource, LawVersion
from law_rag_api.vector_store import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_SPEC,
    VectorStoreError,
    open_vector_store,
    validate_vector,
)


def vector(axis=0):
    result = [0.0] * EMBEDDING_DIMENSIONS
    result[axis] = 1.0
    return result


@pytest.fixture
def seeded(engine):
    raw = (Path(__file__).parent / "fixtures/official_law_excerpt.json").read_bytes()
    payload = json.loads(raw)
    payload["법령"]["별표"] = {"별표단위": {"별표내용": "구조 검사: 미지원 첨부"}}
    raw = json.dumps(payload, ensure_ascii=False).encode()
    doc = parse_law_json(raw, collected_at=datetime(2026, 11, 30, tzinfo=UTC))
    master_id = str(uuid4().int)[:15]
    with engine.begin() as connection:
        # engine fixture requires the isolated local law_rag_test database.
        connection.execute(text("TRUNCATE retrieval.chunks"))
        connection.execute(
            pg_insert(LawSource).values(source_id=doc.law_id).on_conflict_do_nothing()
        )
        version_id = connection.execute(
            insert(LawVersion)
            .values(
                source_id=doc.law_id,
                master_id=master_id,
                version_key=doc.version_key,
                title=doc.title,
                source_url=f"https://www.law.go.kr/법령?lsiSeq={master_id}",
                promulgated_on=doc.promulgated_on,
                effective_from=doc.effective_from,
            )
            .returning(LawVersion.version_id)
        ).scalar_one()
        snapshot_id = connection.execute(
            insert(LawSnapshot)
            .values(
                version_id=version_id,
                source_format="JSON",
                raw_source=raw,
                raw_sha256=sha256(raw).digest(),
                collected_at=doc.collected_at,
            )
            .returning(LawSnapshot.snapshot_id)
        ).scalar_one()
    result = chunk_law(doc, version_id=version_id, snapshot_id=snapshot_id, master_id=master_id)
    return result.documents, SecretStr(os.environ["TEST_DATABASE_URL"])


def test_real_pgvector_4096_roundtrip_preserves_ids_and_metadata(seeded, engine):
    documents, url = seeded

    async def scenario():
        async with open_vector_store(url) as store:
            ids = await store.put(documents, [vector(i) for i in range(len(documents))])
            returned = {doc.id: doc for doc in await store.get(ids)}
            assert set(returned) == set(ids)
            for original in documents:
                assert returned[original.id].page_content == original.page_content
                assert returned[original.id].metadata == original.metadata | {
                    "embedding_spec": EMBEDDING_SPEC
                }
            nearest = await store.search(vector(1), k=1)
            assert nearest[0].id == documents[1].id
            assert await store.get([]) == []

    asyncio.run(scenario())
    with engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT vector_dims(embedding) FROM retrieval.chunks LIMIT 1"))
            == 4096
        )
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM pg_indexes WHERE schemaname='retrieval' "
                    "AND (indexdef LIKE '%hnsw%' OR indexdef LIKE '%ivfflat%')"
                )
            )
            == 0
        )
        assert (
            connection.scalar(
                text("SELECT search_state FROM legal.law_versions ORDER BY version_id LIMIT 1")
            )
            == "not_indexed"
        )


def test_invalid_vector_batch_fails_before_any_writes(seeded, engine):
    documents, url = seeded

    async def scenario():
        async with open_vector_store(url) as store:
            with pytest.raises(VectorStoreError, match="invalid_embedding"):
                await store.put(documents[:2], [vector(), [1.0]])
            with pytest.raises(VectorStoreError, match="invalid_vector_batch"):
                await store.put(documents[:2], [vector()])
            with pytest.raises(VectorStoreError, match="duplicate_chunk_id"):
                await store.put([documents[0], documents[0]], [vector(), vector()])
            with pytest.raises(VectorStoreError, match="invalid_search_limit"):
                await store.search(vector(), k=True)

    asyncio.run(scenario())
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM retrieval.chunks")) == 0


def test_incompatible_model_spec_is_rejected(seeded):
    documents, url = seeded
    bad = deepcopy(documents[0])
    bad.metadata["embedding_spec"] = "different-model|2048"

    async def scenario():
        async with open_vector_store(url) as store:
            with pytest.raises(VectorStoreError, match="invalid_chunk_metadata"):
                await store.put([bad], [vector()])

    asyncio.run(scenario())


def test_database_rejects_mismatched_snapshot_version_without_publication(seeded, engine):
    documents, url = seeded
    bad = deepcopy(documents[1])
    bad.metadata["version_id"] = str(uuid4())

    async def scenario():
        async with open_vector_store(url) as store:
            with pytest.raises(VectorStoreError, match="vector_write_failed") as error:
                await store.put([documents[0], bad], [vector(), vector(1)])
            assert error.value.__cause__ is None
            assert str(error.value) == "vector_write_failed"
            # SDK per-row commits leave an explicitly staged prefix; never claim batch atomicity.
            assert len(await store.get([documents[0].id])) == 1
            assert await store.get([bad.id]) == []

    asyncio.run(scenario())
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM legal.law_versions WHERE search_state='ready'")
            )
            == 0
        )


def test_embedding_job_retries_real_partial_write_without_reembedding(seeded):
    from law_rag_api.embedding_jobs import embed_and_store
    from law_rag_api.nvidia_embeddings import EmbeddingBatch

    documents, url = seeded

    class Model:
        calls = 0

        async def run_batch(self, texts, **kwargs):
            self.calls += 1
            return EmbeddingBatch([vector(i) for i in range(len(texts))], 1)

    async def scenario():
        async with open_vector_store(url) as store:

            class InterruptedWriter:
                async def put(self, docs, vectors):
                    await store.put(docs[:1], vectors[:1])
                    raise VectorStoreError("vector_write_failed")

                async def get(self, ids):
                    return await store.get(ids)

            model = Model()
            first = await embed_and_store(documents, model, InterruptedWriter())
            assert [item.status for item in first.items] == ["stored", "embedded", "embedded"]
            retry = await embed_and_store(documents, model, store, previous=first, max_calls=0)
            assert retry.stored == 3 and retry.model_calls == 0 and model.calls == 1
            assert len(await store.get([doc.id for doc in documents])) == 3

    asyncio.run(scenario())


def test_fresh_job_reuses_real_stored_chunks_without_a_model_call(seeded):
    from law_rag_api.embedding_jobs import embed_and_store

    documents, url = seeded

    class NoModelCalls:
        async def run_batch(self, *args, **kwargs):
            raise AssertionError("stored chunks must be reused")

    async def scenario():
        async with open_vector_store(url) as store:
            await store.put(documents, [vector(i) for i in range(len(documents))])
            report = await embed_and_store(documents, NoModelCalls(), store)
            assert report.stored == 3 and report.model_calls == 0

    asyncio.run(scenario())


def test_chunk_conflicts_and_deletion_never_destroy_existing_vectors(seeded, engine):
    documents, url = seeded

    async def scenario():
        async with open_vector_store(url) as store:
            await store.put([documents[0]], [vector()])
            assert await store.put([documents[0]], [vector()]) == [documents[0].id]
            changed = deepcopy(documents[0])
            changed.page_content += " changed"
            for candidate, embedding in [(changed, vector()), (documents[0], vector(1))]:
                with pytest.raises(VectorStoreError, match="vector_write_failed"):
                    await store.put([candidate], [embedding])
            returned = await store.get([documents[0].id])
            assert returned[0].page_content == documents[0].page_content

    asyncio.run(scenario())
    with engine.connect() as connection:
        with pytest.raises(ProgrammingError, match="cannot be deleted"), connection.begin_nested():
            connection.execute(text("DELETE FROM retrieval.chunks"))
        assert connection.scalar(text("SELECT count(*) FROM retrieval.chunks")) == 1


def test_new_snapshot_keeps_old_chunks_and_only_indexes_new_ids(seeded, engine):
    from law_rag_api.embedding_jobs import embed_and_store
    from law_rag_api.nvidia_embeddings import EmbeddingBatch

    documents, url = seeded
    version_id = documents[0].metadata["version_id"]
    with engine.begin() as connection:
        raw, at = connection.execute(
            text("""
            SELECT raw_source,collected_at FROM legal.law_snapshots WHERE snapshot_id=:id
        """),
            {"id": documents[0].metadata["snapshot_id"]},
        ).one()
        payload = json.loads(raw)
        payload["법령"]["조문"]["조문단위"][0]["조문내용"] += "\n구조 검사에서 변경한 예시"
        raw = json.dumps(payload, ensure_ascii=False).encode()
        snapshot_id = connection.execute(
            insert(LawSnapshot)
            .values(
                version_id=version_id,
                raw_source=raw,
                raw_sha256=sha256(raw).digest(),
                source_format="JSON",
                collected_at=at,
            )
            .returning(LawSnapshot.snapshot_id)
        ).scalar_one()
    from uuid import UUID

    new_documents = chunk_law(
        parse_law_json(raw, collected_at=at),
        version_id=UUID(version_id),
        snapshot_id=snapshot_id,
        master_id=documents[0].metadata["master_id"],
    ).documents

    class Model:
        async def run_batch(self, texts, **kwargs):
            return EmbeddingBatch([vector() for _ in texts], 1)

    async def scenario():
        async with open_vector_store(url) as store:
            await store.put(documents, [vector() for _ in documents])
            result = await embed_and_store(new_documents, Model(), store)
            assert result.stored == len(new_documents)
            assert not {d.id for d in documents} & {d.id for d in new_documents}
            old = await store.get([d.id for d in documents])
            assert {d.id: d.page_content for d in old} == {d.id: d.page_content for d in documents}

    asyncio.run(scenario())
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM retrieval.chunks")) == 6


def test_concurrent_conflicting_vectors_preserve_one_complete_row(seeded, engine):
    documents, url = seeded

    async def scenario():
        async with open_vector_store(url) as first, open_vector_store(url) as second:
            results = await asyncio.gather(
                first.put([documents[0]], [vector()]),
                second.put([documents[0]], [vector(1)]),
                return_exceptions=True,
            )
            assert sum(isinstance(result, VectorStoreError) for result in results) == 1
            returned = await first.get([documents[0].id])
            assert returned[0].page_content == documents[0].page_content

    asyncio.run(scenario())
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM retrieval.chunks")) == 1


def test_private_table_and_vector_dimension_constraints(connection):
    connection.execute(text("SET LOCAL ROLE anon"))
    with pytest.raises(ProgrammingError), connection.begin_nested():
        connection.execute(text("SELECT * FROM retrieval.chunks"))
    connection.execute(text("RESET ROLE"))
    with pytest.raises(DataError, match="4096"), connection.begin_nested():
        connection.execute(
            text(
                "INSERT INTO retrieval.chunks(langchain_id,content,embedding,"
                "langchain_metadata,embedding_spec,version_id,snapshot_id) "
                "VALUES(gen_random_uuid(),'example','[1,2,3]','{}','bad',"
                "gen_random_uuid(),gen_random_uuid())"
            )
        )


def test_context_closes_engine_after_normal_use_and_cancellation(seeded, monkeypatch):
    import law_rag_api.vector_store as module

    _, url = seeded
    created = []
    original = module.create_async_database_engine

    def track(*args, **kwargs):
        engine = original(*args, **kwargs)
        created.append(engine)
        return engine

    monkeypatch.setattr(module, "create_async_database_engine", track)
    disposed = []

    async def scenario():
        from sqlalchemy import event

        async with open_vector_store(url):
            event.listen(
                created[-1].sync_engine, "engine_disposed", lambda _: disposed.append(True)
            )
        with pytest.raises(asyncio.CancelledError):
            async with open_vector_store(url):
                event.listen(
                    created[-1].sync_engine, "engine_disposed", lambda _: disposed.append(True)
                )
                raise asyncio.CancelledError

    asyncio.run(scenario())
    assert disposed == [True, True]


@pytest.mark.parametrize(
    "bad",
    [[], [0.0] * 4096, [float("nan")] * 4096, [float("inf")] * 4096, [True] * 4096, [1.0] * 2048],
)
def test_wrong_dimension_nonfinite_and_zero_vectors_are_rejected(bad):
    with pytest.raises(VectorStoreError, match="invalid_embedding"):
        validate_vector(bad)


def test_no_database_creation_on_open_failure(monkeypatch):
    from unittest.mock import AsyncMock

    import law_rag_api.vector_store as module

    close = AsyncMock()
    monkeypatch.setattr(module.PGEngine, "close", close)
    monkeypatch.setattr(
        module.PGVectorStore, "create", AsyncMock(side_effect=ValueError("private error"))
    )

    async def scenario():
        with pytest.raises(VectorStoreError, match="vector_store_unavailable") as error:
            async with open_vector_store(SecretStr("postgresql://localhost/law_rag_test")):
                raise AssertionError("must not open")
        assert "private" not in str(error.value)

    asyncio.run(scenario())
    close.assert_awaited_once()
