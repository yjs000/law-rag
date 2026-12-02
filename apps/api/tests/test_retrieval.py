import asyncio
import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import event, text

from law_rag_api.contracts import QuestionRequest
from law_rag_api.nvidia_embeddings import EmbeddingBatch, EmbeddingError
from law_rag_api.publication import publish_snapshot, snapshot_documents
from law_rag_api.retrieval import RetrievalError, retrieve_published
from law_rag_api.search_policy import SearchConditions, plan_search
from law_rag_api.vector_store import open_vector_store

NOW = datetime(2026, 11, 30, 14, tzinfo=UTC)


@pytest.fixture
def corpus(engine):
    # Each case needs a clean "latest observed version" set, not only new UUIDs.
    with engine.begin() as connection:
        config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        command.upgrade(config, "head")
    return engine


def plan(**kwargs):
    result = plan_search(
        QuestionRequest(question="태양광 법률 정의를 확인해 주세요.", **kwargs), now=NOW
    )
    assert isinstance(result, SearchConditions)
    return replace(result, source_ids=("000299",))


def vector(axis=0):
    return [float(i == axis) for i in range(4096)]


class Model:
    def __init__(self, action=None, axis=1, connection_count=None):
        self.calls = []
        self.action, self.axis = action, axis
        self.connection_count = connection_count

    async def run_batch(self, texts, **kwargs):
        self.calls.append((texts, kwargs))
        assert kwargs["kind"] == "query" and kwargs["attempt_limit"] == 1
        if self.connection_count is not None:
            assert self.connection_count() == 0
        if self.action == "hang":
            await asyncio.Event().wait()
        if isinstance(self.action, Exception):
            raise self.action
        return EmbeddingBatch([vector(self.axis)], 1)


def query(conditions, model, **kwargs):
    return retrieve_published(
        conditions,
        database_url=SecretStr(os.environ["TEST_DATABASE_URL"]),
        embedder=model,
        **kwargs,
    )


def prepare(engine, sid):
    snapshot = snapshot_documents(engine, sid)

    async def store():
        async with open_vector_store(SecretStr(os.environ["TEST_DATABASE_URL"])) as writer:
            await writer.put(
                snapshot.documents, [vector(i) for i in range(len(snapshot.documents))]
            )

    asyncio.run(store())
    publish_snapshot(engine, sid)
    return snapshot


def test_missing_or_unpublished_corpus_is_not_empty_search_and_spends_no_model_call(
    corpus, collect
):
    model = Model()
    missing = asyncio.run(query(plan(), model))
    assert missing.status == "not_ready" and missing.model_calls == 0
    sid = collect()
    snapshot = snapshot_documents(corpus, sid)

    async def stage():
        async with open_vector_store(SecretStr(os.environ["TEST_DATABASE_URL"])) as writer:
            await writer.put(snapshot.documents, [vector() for _ in snapshot.documents])

    asyncio.run(stage())
    staged = asyncio.run(query(plan(), model))
    assert staged.status == "not_ready" and not model.calls


def test_published_scope_dates_metadata_ranks_and_distances_are_enforced(corpus, collect):
    sid = collect()
    snapshot = prepare(corpus, sid)

    def outside(payload):
        payload["법령"]["기본정보"]["법령ID"] = "999999"

    prepare(corpus, collect(transform=outside))
    model = Model(axis=1)
    result = asyncio.run(query(plan(), model, k=2))
    assert result.status == "ok" and len(result.hits) == 2
    assert result.hits[0].document.id == snapshot.documents[1].id
    assert [hit.rank for hit in result.hits] == [1, 2]
    assert [hit.cosine_distance for hit in result.hits] == sorted(
        hit.cosine_distance for hit in result.hits
    )
    assert all(
        hit.source.source_id == "000299" and hit.source.snapshot_id == sid for hit in result.hits
    )
    assert all("lsInfoP.do?lsiSeq=" in hit.source.source_url for hit in result.hits)
    assert result.model_calls == len(model.calls) == 1 and result.elapsed_ms >= 0


def test_future_unknown_article_dates_and_supplementary_are_filtered_before_top_k(corpus, collect):
    def change(payload):
        articles = payload["법령"]["조문"]["조문단위"]
        articles[0]["조문시행일자"] = "20261201"
        del articles[1]["조문시행일자"]
        payload["법령"]["부칙"] = {"부칙단위": {"부칙내용": "구조 검사 예시 부칙"}}

    snapshot = prepare(corpus, collect(transform=change))
    result = asyncio.run(query(plan(), Model(axis=0), k=1))
    assert result.status == "ok" and len(result.hits) == 1
    assert result.hits[0].document.id == snapshot.documents[2].id


def test_no_eligible_article_is_normal_empty_result(corpus, collect):
    def change(payload):
        for article in payload["법령"]["조문"]["조문단위"]:
            article.pop("조문시행일자", None)

    prepare(corpus, collect(transform=change))
    result = asyncio.run(query(plan(), Model()))
    assert result.status == "empty" and result.reason == "no_matching_chunks"
    assert result.model_calls == 1


def test_current_date_requires_that_days_official_verification(corpus, collect):
    prepare(corpus, collect())
    tomorrow = plan_search(
        QuestionRequest(question="현재 태양광 법률"), now=NOW + timedelta(days=1)
    )
    model = Model()
    result = asyncio.run(query(replace(tomorrow, source_ids=("000299",)), model))
    assert result.status == "not_ready" and result.reason == "date_unverified"
    assert not model.calls


def test_identical_raw_refetch_proves_new_day_without_reembedding_or_republication(corpus, collect):
    sid = collect()
    prepare(corpus, sid)
    fresh_time = NOW + timedelta(days=1)
    assert collect(clock=lambda: fresh_time) == sid
    conditions = plan_search(QuestionRequest(question="현재 태양광 법률"), now=fresh_time)
    result = asyncio.run(query(replace(conditions, source_ids=("000299",)), Model()))
    assert result.status == "ok"
    assert result.hits[0].source.source_checked_at == fresh_time
    assert result.hits[0].source.verified_current_on == date(2026, 12, 1)


def test_historical_unknown_end_is_not_replaced_by_current_but_known_range_can_match(
    corpus, collect
):
    snapshot = prepare(corpus, collect())
    conditions = plan(event_date="2026-11-29")
    model = Model()
    missing = asyncio.run(query(conditions, model))
    assert missing.status == "empty" and missing.reason == "unsupported_date" and not model.calls
    with corpus.begin() as connection:
        connection.execute(
            text("UPDATE legal.law_versions SET effective_until=:end WHERE version_id=:id"),
            {"end": date(2026, 11, 30), "id": snapshot.version_id},
        )
    result = asyncio.run(query(conditions, model))
    assert result.status == "ok" and result.hits[0].source.effective_until == date(2026, 11, 30)


def test_known_new_source_pending_does_not_fall_back_to_older_publication(corpus, collect):
    prepare(corpus, collect())
    new_sid = collect(changed=True)
    model = Model()
    pending = asyncio.run(query(plan(), model))
    assert pending.status == "not_ready" and pending.reason == "latest_source_unprepared"
    assert not model.calls
    prepare(corpus, new_sid)
    ready = asyncio.run(query(plan(), model))
    assert ready.status == "ok" and all(hit.source.snapshot_id == new_sid for hit in ready.hits)


def test_provider_failure_is_sanitized_and_never_an_empty_result(corpus, collect):
    prepare(corpus, collect())
    model = Model(action=EmbeddingError("embedding_rate_limited", attempts=1, retry_not_before=NOW))
    with pytest.raises(RetrievalError, match="query_provider_rate_limited") as error:
        asyncio.run(query(plan(), model))
    assert error.value.model_calls == 1 and error.value.retry_not_before == NOW
    assert error.value.__cause__ is None


def test_model_io_holds_no_database_connection_and_timeout_reports_unknown_calls(
    corpus, collect, monkeypatch
):
    import law_rag_api.retrieval as module

    prepare(corpus, collect())
    original = module.create_async_database_engine
    active, disposed = 0, []

    def track(*args, **kwargs):
        engine = original(*args, **kwargs)

        @event.listens_for(engine.sync_engine, "checkout")
        def checkout(*_):
            nonlocal active
            active += 1

        @event.listens_for(engine.sync_engine, "checkin")
        def checkin(*_):
            nonlocal active
            active -= 1

        event.listen(engine.sync_engine, "engine_disposed", lambda _: disposed.append(True))
        return engine

    monkeypatch.setattr(module, "create_async_database_engine", track)
    model = Model(action="hang", connection_count=lambda: active)
    with pytest.raises(RetrievalError, match="retrieval_timeout") as error:
        asyncio.run(query(plan(), model, timeout_seconds=0.15))
    assert error.value.model_calls is None
    assert active == 0 and disposed == [True]


def test_cancellation_propagates_and_database_engine_closes(corpus, collect, monkeypatch):
    import law_rag_api.retrieval as module

    prepare(corpus, collect())
    original, disposed = module.create_async_database_engine, []

    def track(*args, **kwargs):
        engine = original(*args, **kwargs)
        event.listen(engine.sync_engine, "engine_disposed", lambda _: disposed.append(True))
        return engine

    monkeypatch.setattr(module, "create_async_database_engine", track)
    model = Model(action="hang")

    async def scenario():
        task = asyncio.create_task(query(plan(), model))
        async with asyncio.timeout(2):
            while not model.calls:
                assert not task.done()
                await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert disposed == [True]


def test_publication_change_during_model_call_is_not_a_false_empty_result(corpus, collect):
    prepare(corpus, collect())

    class UpdatingModel(Model):
        async def run_batch(self, texts, **kwargs):
            sid = await asyncio.to_thread(collect, changed=True)
            await asyncio.to_thread(prepare, corpus, sid)
            return EmbeddingBatch([vector()], 1)

    result = asyncio.run(query(plan(), UpdatingModel()))
    assert result.status == "not_ready" and result.reason == "publication_changed"
    assert result.hits == () and result.model_calls == 1


def test_other_source_ids_are_rejected_before_connecting():
    with pytest.raises(RetrievalError, match="invalid_retrieval_conditions"):
        asyncio.run(query(replace(plan(), source_ids=("999999",)), Model()))


def test_old_schema_is_not_searched_before_new_manifest_is_published(corpus, collect, monkeypatch):
    from law_rag_api import law_chunks, publication, vector_store

    sid = collect()
    with monkeypatch.context() as previous:
        for module in (law_chunks, publication, vector_store):
            previous.setattr(module, "CHUNK_SCHEMA", "law-units-v2")
        old = prepare(corpus, sid)
    model = Model()
    result = asyncio.run(query(plan(), model))
    assert result.status == "not_ready"
    assert result.model_calls == 0 and not model.calls
    current = prepare(corpus, sid)
    assert not {d.id for d in old.documents} & {d.id for d in current.documents}
    ready = asyncio.run(query(plan(), model))
    assert ready.status == "ok" and ready.model_calls == 1
    with corpus.connect() as connection:
        retained = connection.scalar(
            text(
                "SELECT count(*) FROM retrieval.chunks WHERE langchain_id=ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [d.id for d in old.documents]},
        )
    assert retained == len(old.documents)


def prepare_scope(engine, collect, *, include_references=False):
    from law_rag_api.search_policy import SOLAR_SOURCE_IDS

    for identifier in SOLAR_SOURCE_IDS:

        def identity(payload, identifier=identifier):
            payload["법령"]["기본정보"]["법령ID"] = identifier
            payload["법령"]["법령키"] = identifier + "-structural-fixture"

        prepare(engine, collect(transform=identity))

    if include_references:
        prepare_references(engine, NOW)


def prepare_references(engine, now):
    from test_reference_storage import agency, rule

    from law_rag_api.reference_publication import (
        publish_reference_snapshot,
        reference_snapshot_documents,
    )
    from law_rag_api.reference_storage import store_reference_document

    for original in (rule(), agency(), agency("notice")):
        stored = store_reference_document(engine, replace(original, collected_at=now))
        snapshot = reference_snapshot_documents(engine, stored.snapshot_id)

        async def stage_reference(snapshot=snapshot):
            async with open_vector_store(
                SecretStr(os.environ["TEST_DATABASE_URL"]), corpus="reference"
            ) as writer:
                await writer.put(snapshot.documents, [vector() for _ in snapshot.documents])

        asyncio.run(stage_reference())
        publish_reference_snapshot(engine, stored.snapshot_id)


def test_default_eight_source_search_rejects_partial_corpus_before_model_call(corpus, collect):
    from law_rag_api.search_policy import SOLAR_SOURCE_IDS

    assert set(SOLAR_SOURCE_IDS) == {
        "000299",
        "003325",
        "009474",
        "001854",
        "004692",
        "008038",
        "002118",
        "013718",
    }
    prepare(corpus, collect())
    conditions = plan_search(QuestionRequest(question="태양광 발전사업 허가"), now=NOW)
    model = Model()
    result = asyncio.run(query(conditions, model))
    assert result.status == "not_ready" and result.reason == "source_scope_incomplete"
    assert result.model_calls == 0 and not model.calls


def test_all_eight_published_sources_are_searchable_with_exact_source_identity(corpus, collect):
    from law_rag_api.search_policy import SOLAR_SOURCE_IDS

    prepare_scope(corpus, collect)
    conditions = plan_search(QuestionRequest(question="태양광 발전사업 허가"), now=NOW)
    model = Model()
    result = asyncio.run(query(conditions, model, k=30))
    assert result.status == "ok" and result.model_calls == 1
    assert {hit.source.source_id for hit in result.hits} == set(SOLAR_SOURCE_IDS)
    past = replace(conditions, as_of=date(2020, 1, 1), mode="historical")
    model = Model()
    old = asyncio.run(query(past, model))
    assert old.status == "empty" and old.reason == "unsupported_date" and not model.calls


@pytest.mark.parametrize("missing", ["002118", "013718"])
def test_missing_installation_or_safety_law_blocks_search_before_model(corpus, collect, missing):
    from law_rag_api.search_policy import SOLAR_SOURCE_IDS

    for identifier in SOLAR_SOURCE_IDS:
        if identifier == missing:
            continue

        def identity(payload, identifier=identifier):
            payload["법령"]["기본정보"]["법령ID"] = identifier
            payload["법령"]["법령키"] = identifier + "-structural-fixture"

        prepare(corpus, collect(transform=identity))
    conditions = plan_search(QuestionRequest(question="집에 태양광을 설치해도 되나요?"), now=NOW)
    model = Model()
    result = asyncio.run(query(conditions, model))
    assert result.status == "not_ready" and result.reason == "source_scope_incomplete"
    assert result.model_calls == 0 and not model.calls


def test_collected_mode_uses_retained_publication_across_days_and_ignores_unpublished_update(
    corpus, collect
):
    snapshot = prepare(corpus, collect())
    collect(changed=True, clock=lambda: NOW + timedelta(days=1))
    conditions = plan_search(
        QuestionRequest(question="태양광 정의"),
        now=NOW + timedelta(days=2),
        collected_on=NOW.date() + timedelta(days=1),
    )
    assert isinstance(conditions, SearchConditions) and conditions.mode == "collected"
    result = asyncio.run(query(replace(conditions, source_ids=("000299",)), Model()))
    assert result.status == "ok" and result.hits[0].source.snapshot_id == snapshot.snapshot_id
    assert result.hits[0].source.verified_current_on == NOW.date()
    assert result.hits[0].source.verified_current_on != conditions.as_of
