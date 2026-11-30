import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from langchain_core.documents import Document

from law_rag_api.embedding_jobs import embed_and_store
from law_rag_api.nvidia_embeddings import EmbeddingBatch, EmbeddingError
from law_rag_api.vector_store import EMBEDDING_SPEC, VectorStoreError


def documents(count=3):
    return [
        Document(
            id=str(uuid4()), page_content=f"공개 구조 검사 문장 {i}", metadata={"fixture": True}
        )
        for i in range(count)
    ]


class Embedder:
    def __init__(self, fail=0, attempts=1, cooldown=None):
        self.calls = []
        self.fail = fail
        self.attempts = attempts
        self.cooldown = cooldown

    async def run_batch(self, texts, **kwargs):
        self.calls.append((texts, kwargs))
        if self.fail:
            self.fail -= 1
            raise EmbeddingError(
                "embedding_unavailable", attempts=self.attempts, retry_not_before=self.cooldown
            )
        return EmbeddingBatch([[1.0] + [0.0] * 4095 for _ in texts], 1)


class Writer:
    def __init__(self, fail=False):
        self.rows = {}
        self.fail = fail
        self.calls = []

    async def put(self, documents, vectors):
        self.calls.append([doc.id for doc in documents])
        for doc in documents:
            stored = deepcopy(doc)
            stored.metadata["embedding_spec"] = EMBEDDING_SPEC
            self.rows[doc.id] = stored
            if self.fail:
                self.fail = False
                raise VectorStoreError("vector_write_failed")
        return [doc.id for doc in documents]

    async def get(self, ids):
        return [self.rows[key] for key in ids if key in self.rows]


def test_successful_batches_are_at_most_eight_and_repeated_report_makes_no_calls():
    docs, model, store = documents(10), Embedder(), Writer()

    async def scenario():
        result = await embed_and_store(docs, model, store)
        assert result.stored == 10 and result.model_calls == 2
        assert [len(texts) for texts, _ in model.calls] == [8, 2]
        repeated = await embed_and_store(docs, model, store, previous=result)
        assert repeated.stored == 10 and repeated.model_calls == 0
        assert len(model.calls) == len(store.calls) == 2
        assert all(item.vector is None for item in result.items)

    asyncio.run(scenario())


def test_only_failed_text_is_reembedded_and_successes_are_preserved():
    docs, model, store = documents(9), Embedder(fail=1), Writer()

    async def scenario():
        first = await embed_and_store(docs, model, store)
        assert first.stored == 1
        second = await embed_and_store(docs, model, store, previous=first)
        assert second.stored == 9 and second.model_calls == 1
        assert model.calls[-1][0] == [doc.page_content for doc in docs[:8]]
        assert second.items[-1] == first.items[-1]

    asyncio.run(scenario())


def test_new_process_without_checkpoint_reuses_stored_prefix_and_only_embeds_missing():
    docs, first_model, store = documents(10), Embedder(), Writer()

    async def scenario():
        first = await embed_and_store(docs, first_model, store, max_calls=1)
        assert first.stored == 8
        new_model = Embedder()
        restarted = await embed_and_store(docs, new_model, store)
        assert restarted.stored == 10 and restarted.model_calls == 1
        assert new_model.calls[0][0] == [doc.page_content for doc in docs[8:]]
        assert len(store.rows) == 10

    asyncio.run(scenario())


def test_same_id_with_changed_input_is_rejected_before_new_model_or_storage_calls():
    docs, model, store = documents(), Embedder(), Writer()

    async def scenario():
        await embed_and_store(docs, model, store)
        changed = deepcopy(docs)
        changed[1].page_content += "changed"
        with pytest.raises(EmbeddingError, match="indexed_chunk_conflict"):
            await embed_and_store(changed, model, store)
        assert len(model.calls) == len(store.calls) == 1
        assert store.rows[docs[1].id].page_content == docs[1].page_content

    asyncio.run(scenario())


def test_previous_success_missing_from_db_is_not_trusted():
    docs, model, store = documents(), Embedder(), Writer()

    async def scenario():
        first = await embed_and_store(docs, model, store)
        del store.rows[docs[0].id]
        with pytest.raises(EmbeddingError, match="indexed_chunk_missing"):
            await embed_and_store(docs, model, store, previous=first)
        assert len(model.calls) == 1

    asyncio.run(scenario())


def test_storage_prefix_is_verified_and_retry_reuses_vectors_without_api_calls():
    docs, model, store = documents(), Embedder(), Writer(fail=True)

    async def scenario():
        first = await embed_and_store(docs, model, store)
        assert [item.status for item in first.items] == ["stored", "embedded", "embedded"]
        assert first.items[1].vector is not None
        second = await embed_and_store(docs, model, store, previous=first, max_calls=0)
        assert second.stored == 3 and second.model_calls == 0
        assert len(model.calls) == 1
        assert store.calls[-1] == [doc.id for doc in docs[1:]]

    asyncio.run(scenario())


def test_unverified_readback_is_not_a_success():
    class Mismatched(Writer):
        async def get(self, ids):
            rows = await super().get(ids)
            for row in rows:
                row.page_content = "different text"
            return rows

    docs, model, store = documents(), Embedder(), Mismatched(fail=True)
    result = asyncio.run(embed_and_store(docs, model, store))
    assert result.stored == 0
    assert all(item.status == "embedded" for item in result.items)


def test_manual_retries_respect_total_three_attempts_per_item():
    docs, model, store = documents(1), Embedder(fail=4, attempts=2), Writer()

    async def scenario():
        first = await embed_and_store(docs, model, store)
        assert first.items[0].attempts == 2
        model.attempts = 1
        second = await embed_and_store(docs, model, store, previous=first)
        assert model.calls[-1][1]["attempt_limit"] == 1
        assert second.items[0].attempts == 3
        third = await embed_and_store(docs, model, store, previous=second)
        assert third.model_calls == 0 and len(model.calls) == 2

    asyncio.run(scenario())


def test_cooldown_prevents_an_early_retry_without_a_model_call():
    docs, model, store = (
        documents(),
        Embedder(fail=1, cooldown=datetime.now(UTC) + timedelta(minutes=1)),
        Writer(),
    )

    async def scenario():
        first = await embed_and_store(docs, model, store)
        second = await embed_and_store(docs, model, store, previous=first)
        assert second.model_calls == 0 and len(model.calls) == 1
        assert second.items == first.items

    asyncio.run(scenario())


def test_global_call_budget_limits_sdk_attempts_and_preserves_unstarted_items():
    docs, model, store = documents(10), Embedder(), Writer()
    result = asyncio.run(embed_and_store(docs, model, store, max_calls=1))
    assert result.model_calls == 1 and result.stored == 8
    assert model.calls[0][1]["attempt_limit"] == 1
    assert result.items[-1].error_code == "embedding_call_budget_exceeded"
    assert result.items[-1].attempts == 0


def test_remaining_job_time_is_passed_to_sdk_and_no_unbounded_followup_occurs():
    class TimedOut(Embedder):
        async def run_batch(self, texts, **kwargs):
            self.calls.append((texts, kwargs))
            assert 0 < kwargs["total_seconds"] <= 0.01
            raise EmbeddingError("embedding_budget_exceeded", attempts=1)

    docs, model, store = documents(), TimedOut(), Writer()
    result = asyncio.run(embed_and_store(docs, model, store, max_seconds=0.01))
    assert result.stored == 0
    assert all(item.error_code == "embedding_budget_exceeded" for item in result.items)


def test_checkpoint_rejects_changed_text_metadata_and_model_before_any_calls():
    docs, model, store = documents(), Embedder(), Writer()
    first = asyncio.run(embed_and_store(docs, model, store))
    changed = deepcopy(docs)
    changed[0].page_content += "changed"
    with pytest.raises(EmbeddingError, match="embedding_checkpoint_mismatch"):
        asyncio.run(embed_and_store(changed, model, store, previous=first))
    changed = deepcopy(docs)
    changed[0].metadata["different_snapshot"] = True
    with pytest.raises(EmbeddingError, match="embedding_checkpoint_mismatch"):
        asyncio.run(embed_and_store(changed, model, store, previous=first))
    with pytest.raises(EmbeddingError, match="invalid_embedding_job"):
        asyncio.run(
            embed_and_store(docs, model, store, previous=replace(first, embedding_spec="other"))
        )
    assert len(model.calls) == 1


def test_cancel_propagates_instead_of_returning_a_completed_report():
    class Cancelled(Embedder):
        async def run_batch(self, texts, **kwargs):
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(embed_and_store(documents(), Cancelled(), Writer()))


@pytest.mark.parametrize(
    "options",
    [{"max_calls": -1}, {"max_calls": True}, {"max_seconds": 0}, {"max_seconds": float("inf")}],
)
def test_invalid_job_limits_are_rejected(options):
    with pytest.raises(EmbeddingError, match="invalid_embedding_job"):
        asyncio.run(embed_and_store(documents(), Embedder(), Writer(), **options))
