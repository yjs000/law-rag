import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import text
from test_reference_publication import stage
from test_reference_storage import NOW, agency, rule
from test_retrieval import NOW as LAW_NOW
from test_retrieval import Model, prepare_references, prepare_scope, query
from test_retrieval import corpus as corpus

from law_rag_api.answer_gate import decide_answer
from law_rag_api.answering import AnswerDraft
from law_rag_api.citations import verify_evidence
from law_rag_api.contracts import QuestionRequest
from law_rag_api.evidence_pack import pack_evidence
from law_rag_api.reference_publication import publish_reference_snapshot
from law_rag_api.reference_retrieval import REFERENCE_SOURCE_KEYS
from law_rag_api.reference_storage import store_reference_document
from law_rag_api.search_policy import SearchConditions, plan_search
from law_rag_api.source_lookup import lookup_source


def conditions(*, now=NOW, keys=REFERENCE_SOURCE_KEYS, laws=()):
    value = plan_search(QuestionRequest(question="태양광 지원과 설치의 일반 기준"), now=now)
    assert isinstance(value, SearchConditions)
    return replace(value, source_ids=laws, reference_source_keys=keys)


def database_url():
    return SecretStr(os.environ["TEST_DATABASE_URL"])


def publish(engine, document):
    stored = store_reference_document(engine, document)
    stage(engine, stored.snapshot_id)
    publish_reference_snapshot(engine, stored.snapshot_id)
    return stored


def test_one_query_embedding_combines_both_exact_searches_and_never_returns_closed_notice(
    corpus, collect
):
    from law_rag_api.search_policy import SOLAR_SOURCE_IDS

    prepare_scope(corpus, collect, include_references=True)
    model = Model()
    plan = conditions(now=LAW_NOW, laws=SOLAR_SOURCE_IDS)
    result = asyncio.run(query(plan, model, k=30))
    assert result.status == "ok" and result.model_calls == len(model.calls) == 1
    assert {hit.source.source_kind for hit in result.hits} == {
        "national_law",
        "administrative_rule",
        "agency_guidance",
    }
    assert all(hit.source.observed_state != "closed" for hit in result.hits)
    distances = [hit.cosine_distance for hit in result.hits]
    assert distances == sorted(distances)
    assert [hit.rank for hit in result.hits] == list(range(1, len(result.hits) + 1))
    pack = pack_evidence(result, plan, max_items=30, max_chars=40000)
    checked = asyncio.run(
        verify_evidence(
            plan,
            pack,
            {item.evidence.evidence_id for item in pack.items},
            database_url=database_url(),
        )
    )
    assert checked.code == "valid" and len(checked.evidence) == len(pack.items)


@pytest.mark.parametrize("kind", ["administrative_rule", "agency_guidance"])
def test_reference_raw_verification_answer_authority_and_source_get_share_exact_version(
    corpus, kind
):
    prepare_references(corpus, NOW)
    plan = conditions()
    model = Model()
    result = asyncio.run(query(plan, model, k=30))
    hit = next(hit for hit in result.hits if hit.source.source_kind == kind)
    pack = pack_evidence(replace(result, hits=(replace(hit, rank=1),)), plan)
    identifier = pack.items[0].evidence.evidence_id
    checked = asyncio.run(verify_evidence(plan, pack, {identifier}, database_url=database_url()))
    assert checked.code == "valid"
    claim_kind = "legal" if kind == "administrative_rule" else "guidance"
    draft = AnswerDraft(
        status="answered",
        claims=(
            {
                "text": (
                    f"{pack.items[0].evidence.item_reference_day} 당시의 합성 안내"
                    if claim_kind == "guidance"
                    else "출처 범위 안의 합성 설명"
                ),
                "evidence_ids": (identifier,),
                "kind": claim_kind,
            },
        ),
        questions=(),
        reason=None,
        explanation=None,
    )
    decision = decide_answer(uuid4(), plan, pack, draft, checked)
    assert decision.answer.status == "answered"
    if kind == "agency_guidance":
        invalid = draft.model_copy(
            update={"claims": (draft.claims[0].model_copy(update={"kind": "legal"}),)}
        )
        assert decide_answer(uuid4(), plan, pack, invalid, checked).answer is None
    detail = asyncio.run(
        lookup_source(identifier, plan.as_of, database_url=database_url(), now=NOW)
    )
    assert detail.item.evidence == pack.items[0].evidence
    assert detail.item.snapshot_id == pack.items[0].snapshot_id
    assert "rank" not in detail.model_dump()["item"]
    assert len(model.calls) == 1  # Citation and source lookup spend zero model calls.


def test_future_faq_item_is_filtered_before_top_k_while_old_dated_item_remains(corpus):
    from law_rag_api.agency_documents import parse_knrec_page

    original = agency()
    future = parse_knrec_page(
        original.raw_source.replace(b"2026-02-25", b"2099-02-25"),
        kind="housing_faq",
        collected_at=NOW,
    )
    publish(corpus, future)
    plan = conditions(keys=(future.source_key,))
    result = asyncio.run(query(plan, Model(axis=0), k=1))
    assert result.status == "ok" and len(result.hits) == 1
    pack = pack_evidence(result, plan)
    assert pack.items[0].evidence.item_reference_day.isoformat() == "2024-08-22"
    assert pack.items[0].evidence.effective_from is None
    assert pack.items[0].verified_current_on is None


@pytest.mark.parametrize("change", ["missing", "unprepared", "ambiguous", "stale", "noncurrent"])
def test_unapproved_reference_selection_stops_before_embedding(corpus, change):
    original = rule()
    if change == "noncurrent":
        original = rule(current=False)
    if change != "missing":
        publish(corpus, original)
    if change in {"unprepared", "ambiguous"}:
        newer = replace(
            rule(changed=True),
            collected_at=NOW + timedelta(seconds=0 if change == "ambiguous" else 1),
        )
        store_reference_document(corpus, newer)
    plan = conditions(
        keys=(original.source_key,), now=NOW + timedelta(days=1) if change == "stale" else NOW
    )
    model = Model()
    result = asyncio.run(query(plan, model))
    assert result.status in {"not_ready", "empty"} and not model.calls
    assert result.model_calls == 0


def test_raw_path_and_manifest_tampering_never_pass_citation_gate(corpus):
    prepare_references(corpus, NOW)
    plan = conditions()
    result = asyncio.run(query(plan, Model(), k=30))
    hit = next(h for h in result.hits if h.source.source_kind == "administrative_rule")
    pack = pack_evidence(replace(result, hits=(replace(hit, rank=1),)), plan)
    item = pack.items[0]
    wrong = item.model_copy(
        update={"locations": (item.locations[0].model_copy(update={"source_path": ("forged",)}),)}
    )
    check = asyncio.run(
        verify_evidence(
            plan,
            pack.model_copy(update={"items": (wrong,)}),
            {item.evidence.evidence_id},
            database_url=database_url(),
        )
    )
    assert check.code == "invalid_provenance"
    with corpus.begin() as connection:
        connection.execute(
            text(
                "UPDATE retrieval.published_references SET manifest_sha256=:hash "
                "WHERE snapshot_id=:id"
            ),
            {"hash": "f" * 64, "id": item.snapshot_id},
        )
    check = asyncio.run(
        verify_evidence(plan, pack, {item.evidence.evidence_id}, database_url=database_url())
    )
    assert check.code == "invalid_provenance"


def test_reference_scope_cannot_be_extended_by_user_or_model(corpus):
    from law_rag_api.retrieval import RetrievalError

    with pytest.raises(RetrievalError, match="invalid_retrieval_conditions"):
        asyncio.run(query(conditions(keys=("agency_notice:knrec:9999",)), Model()))


def test_dated_agency_information_cannot_publish_an_unverified_quantity_or_current_eligibility(
    corpus,
):
    prepare_references(corpus, NOW)
    plan = conditions()
    result = asyncio.run(query(plan, Model(), k=30))
    hit = next(h for h in result.hits if h.source.source_kind == "agency_guidance")
    pack = pack_evidence(replace(result, hits=(replace(hit, rank=1),)), plan)
    item = pack.items[0]
    checked = asyncio.run(
        verify_evidence(plan, pack, {item.evidence.evidence_id}, database_url=database_url())
    )
    day = item.evidence.item_reference_day.isoformat()
    for sentence, expected in (
        ("날짜 없이 현재에도 적용되는 안내입니다.", "unverified_agency_eligibility"),
        ("2000-01-01 당시의 안내입니다.", "conflicting_guidance_date"),
        (f"{day} 안내에 따라 보조금 999만원을 지급합니다.", "unsupported_quantity"),
        (f"{day} 안내에 따라 당신은 지원 대상입니다.", "unverified_agency_eligibility"),
    ):
        draft = AnswerDraft(
            status="answered",
            claims=(
                {
                    "kind": "guidance",
                    "text": sentence,
                    "evidence_ids": (item.evidence.evidence_id,),
                },
            ),
            questions=(),
            reason=None,
            explanation=None,
        )
        decision = decide_answer(uuid4(), plan, pack, draft, checked)
        assert decision.code == expected and decision.answer is None

    neutral = AnswerDraft(
        status="answered",
        claims=(
            {
                "kind": "guidance",
                "text": "당시의 일반 안내입니다.",
                "evidence_ids": (item.evidence.evidence_id,),
            },
        ),
        questions=(),
        reason=None,
        explanation=None,
    )
    accepted = decide_answer(uuid4(), plan, pack, neutral, checked)
    assert accepted.code == "accepted"
    assert accepted.answer.claims[0].text.startswith(day + " 당시 공식 안내: ")
    assert accepted.answer.evidence == (item.evidence,)

    undated = item.model_copy(
        update={
            "evidence": item.evidence.model_copy(
                update={"item_reference_day": None, "published_on": None}
            )
        }
    )
    rejected = decide_answer(
        uuid4(),
        plan,
        pack,
        neutral,
        checked.model_copy(update={"evidence": (undated,)}),
    )
    assert rejected.code == "missing_guidance_date" and rejected.answer is None


def test_closed_notice_can_be_inspected_as_dated_information_but_cannot_answer(corpus):
    prepare_references(corpus, NOW)
    with corpus.connect() as c:
        identifier = c.scalar(
            text(
                "SELECT langchain_id FROM retrieval.published_reference_chunks "
                "WHERE langchain_metadata->>'source_kind'='agency_notice'"
            )
        )
    detail = asyncio.run(
        lookup_source(f"e:{identifier}", NOW.date(), database_url=database_url(), now=NOW)
    )
    assert detail.item.evidence.observed_state == "closed"
    assert detail.item.verified_current_on is None and detail.item.evidence.effective_from is None


def test_reference_publication_changed_during_embedding_is_rejected_without_second_model(corpus):
    original = rule()
    publish(corpus, original)
    plan = conditions(keys=(original.source_key,))

    class ChangingModel(Model):
        async def run_batch(self, *args, **kwargs):
            result = await super().run_batch(*args, **kwargs)
            await asyncio.to_thread(
                publish,
                corpus,
                replace(rule(changed=True), collected_at=NOW + timedelta(seconds=1)),
            )
            return result

    model = ChangingModel()
    result = asyncio.run(query(plan, model))
    assert result.status == "not_ready" and result.reason == "publication_changed"
    assert result.model_calls == len(model.calls) == 1


def test_single_reference_source_get_does_not_require_other_reference_publications(corpus):
    stored = publish(corpus, agency())
    with corpus.connect() as c:
        identifier = c.scalar(
            text(
                "SELECT langchain_id FROM retrieval.published_reference_chunks "
                "WHERE snapshot_id=:id LIMIT 1"
            ),
            {"id": stored.snapshot_id},
        )
    detail = asyncio.run(
        lookup_source(f"e:{identifier}", NOW.date(), database_url=database_url(), now=NOW)
    )
    assert detail.item.evidence.source_kind == "agency_guidance"


def test_quantity_gate_preserves_equivalent_units_but_rejects_uncited_amount_or_changed_unit(
    corpus,
):
    from law_rag_api.agency_documents import parse_knrec_page

    original = agency()
    amended = parse_knrec_page(
        original.raw_source.replace("합성 답변".encode(), "합성 답변 3㎾ 및 1,000만원".encode()),
        kind="housing_faq",
        collected_at=NOW,
    )
    publish(corpus, amended)
    plan = conditions(keys=(amended.source_key,))
    result = asyncio.run(query(plan, Model(), k=30))
    hit = next(h for h in result.hits if "1,000만원" in h.document.page_content)
    pack = pack_evidence(replace(result, hits=(replace(hit, rank=1),)), plan)
    item = pack.items[0]
    checked = asyncio.run(
        verify_evidence(plan, pack, {item.evidence.evidence_id}, database_url=database_url())
    )
    for quantity, accepted in (
        ("3kW 및 1000만원", True),
        ("설비는3kW", True),
        ("3kWh", False),
        ("2,000만원", False),
        ("1 억 원", False),
    ):
        draft = AnswerDraft(
            status="answered",
            claims=(
                {
                    "text": f"{item.evidence.item_reference_day.isoformat()} 합성 안내: {quantity}",
                    "kind": "guidance",
                    "evidence_ids": (item.evidence.evidence_id,),
                },
            ),
            questions=(),
            reason=None,
            explanation=None,
        )
        decision = decide_answer(uuid4(), plan, pack, draft, checked)
        assert (decision.code == "accepted") == accepted
