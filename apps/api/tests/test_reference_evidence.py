from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_reference_storage import NOW, agency, rule

from law_rag_api.agency_documents import parse_knrec_page
from law_rag_api.contracts import Answered, Claim, Evidence
from law_rag_api.evidence_pack import EvidencePackError, PackedEvidence
from law_rag_api.reference_chunks import chunk_reference, reference_version_id
from law_rag_api.reference_evidence import (
    reference_evidence_from_chunk,
    verify_reference_provenance,
)
from law_rag_api.source_lookup import SourceDetail


def packed(document, *, index=0, max_chars=1600, overlap=160):
    chunks = chunk_reference(document, snapshot_id=uuid4(), max_chars=max_chars, overlap=overlap)
    item = reference_evidence_from_chunk(
        chunks.documents[index],
        manifest_sha256="a" * 64,
        source_checked_at=NOW,
        verified_current_on=NOW.date() if document.source_kind == "administrative_rule" else None,
    )
    return item, chunks.documents[index]


@pytest.mark.parametrize("kind", ["rule", "faq", "notice"])
def test_reference_types_round_trip_and_return_exact_raw_spans_without_fake_articles(kind):
    document = rule() if kind == "rule" else agency(kind)
    item, _ = packed(document)
    assert verify_reference_provenance(document, item)
    assert PackedEvidence.model_validate_json(item.model_dump_json()) == item
    detail = SourceDetail(as_of=NOW.date(), item=item)
    assert (
        SourceDetail.model_validate_json(detail.model_dump_json()).model_dump()
        == detail.model_dump()
    )
    assert (
        "rank" not in detail.model_dump()["item"]
        and "cosine_distance" not in detail.model_dump()["item"]
    )
    assert item.evidence.quote not in repr(item) and item.evidence.quote not in repr(detail)
    if kind == "rule":
        assert item.evidence.location.article == "제1조" and item.evidence.location.label is None
        assert item.locations[0].kind == "field" and item.source_format == "JSON"
    else:
        assert item.evidence.location.article is None and item.evidence.location.label
        assert item.evidence.effective_from is None and item.evidence.effective_until is None
        assert item.locations[0].kind == "html_projection" and item.locations[0].source_path == ()
        assert item.locations[0].hierarchy == () and item.verified_current_on is None


def test_agency_information_cannot_be_used_as_legal_claim_or_closed_current_answer():
    item, _ = packed(agency())
    args = {
        "request_id": uuid4(),
        "as_of": NOW.date(),
        "status": "answered",
        "evidence": (item.evidence,),
    }
    with pytest.raises(ValidationError, match="authority"):
        Answered(
            **args,
            claims=(Claim(text="합성 법률 주장", evidence_ids=(item.evidence.evidence_id,)),),
        )
    answer = Answered(
        **args,
        claims=(
            Claim(
                kind="guidance",
                text="날짜가 명시된 일반 안내",
                evidence_ids=(item.evidence.evidence_id,),
            ),
        ),
    )
    assert answer.evidence[0].item_reference_day == date(2026, 2, 25)
    closed, _ = packed(agency("notice"))
    with pytest.raises(ValidationError, match="closed"):
        Answered(
            request_id=uuid4(),
            as_of=NOW.date(),
            status="answered",
            claims=(
                Claim(
                    kind="guidance",
                    text="현재 자격을 승인할 수 없는 자료",
                    evidence_ids=(closed.evidence.evidence_id,),
                ),
            ),
            evidence=(closed.evidence,),
        )


def test_future_item_or_publication_date_cannot_cover_answer_date():
    item, _ = packed(agency())
    future = item.evidence.model_copy(update={"item_reference_day": NOW.date() + timedelta(days=1)})
    with pytest.raises(ValidationError, match="date"):
        Answered(
            request_id=uuid4(),
            as_of=NOW.date(),
            status="answered",
            claims=(Claim(kind="guidance", text="예정 자료", evidence_ids=(future.evidence_id,)),),
            evidence=(future,),
        )


@pytest.mark.parametrize(
    "mutate",
    [
        {"source_url": "https://private.invalid/?token=private"},
        {"source_url": "https://www.knrec.or.kr.evil.invalid/biz/pds/notice/view.do?no=6323"},
        {"source_url": "https://www.knrec.or.kr/biz/pds/notice/view.do?no=6324"},
        {"source_url": "https://www.knrec.or.kr/biz/pds/notice/view.do?no=6323&key=private"},
        {"source_id": "agency_notice:knrec:6324"},
        {"effective_from": "2026-01-01"},
    ],
)
def test_official_scope_and_noninvented_validity_are_enforced(mutate):
    item, _ = packed(agency("notice"))
    values = item.evidence.model_dump() | mutate
    with pytest.raises(ValidationError) as error:
        Evidence.model_validate(values)
    assert "private.invalid" not in str(error.value) and "?token=private" not in str(error.value)


def test_administrative_url_is_pinned_to_actual_version_and_positive_id():
    item, _ = packed(rule())
    for change in [
        {"version": "999"},
        {"source_id": "administrative_rule:0"},
        {"source_url": "https://www.law.go.kr/DRF/lawService.do?OC=private&ID=33702"},
        {"effective_from": None},
    ]:
        with pytest.raises(ValidationError):
            Evidence.model_validate(item.evidence.model_dump() | change)


@pytest.mark.parametrize(
    "field",
    [
        "quote",
        "path",
        "offset",
        "label",
        "raw_hash",
        "version_id",
        "format",
        "reference_day",
        "html_bounds",
        "clock",
    ],
)
def test_mutated_guidance_cannot_pass_raw_reconstruction(field):
    document = agency()
    item, _ = packed(document)
    if field == "quote":
        item = item.model_copy(
            update={
                "evidence": item.evidence.model_copy(
                    update={"quote": "x" + item.evidence.quote[1:]}
                )
            }
        )
    if field == "path":
        item = item.model_copy(update={"unit_path": ("invented",)})
    if field == "offset":
        loc = item.locations[0]
        item = item.model_copy(
            update={
                "locations": (
                    loc.model_copy(
                        update={
                            "source_start": loc.source_start + 1,
                            "source_end": loc.source_end + 1,
                        }
                    ),
                )
            }
        )
    if field == "label":
        item = item.model_copy(
            update={
                "evidence": item.evidence.model_copy(
                    update={
                        "location": item.evidence.location.model_copy(update={"label": "invented"})
                    }
                )
            }
        )
    if field == "raw_hash":
        item = item.model_copy(update={"raw_sha256": "0" * 64})
    if field == "version_id":
        item = item.model_copy(update={"version_id": uuid4()})
    if field == "format":
        item = item.model_copy(update={"source_format": "JSON"})
    if field == "reference_day":
        item = item.model_copy(
            update={
                "evidence": item.evidence.model_copy(
                    update={"item_reference_day": date(2026, 3, 1)}
                )
            }
        )
    if field == "html_bounds":
        loc = item.locations[0]
        item = item.model_copy(
            update={"locations": (loc.model_copy(update={"html_start": loc.html_start + 1}),)}
        )
    if field == "clock":
        item = item.model_copy(update={"source_checked_at": NOW - timedelta(seconds=1)})
    assert not verify_reference_provenance(document, item)


def test_source_type_cannot_fabricate_field_hierarchy_or_current_verification():
    item, chunk = packed(agency())
    changed = deepcopy(chunk)
    changed.metadata["article_number"] = "제1조"
    with pytest.raises(EvidencePackError):
        reference_evidence_from_chunk(changed, manifest_sha256="a" * 64, source_checked_at=NOW)
    with pytest.raises(EvidencePackError):
        reference_evidence_from_chunk(
            chunk, manifest_sha256="a" * 64, source_checked_at=NOW, verified_current_on=NOW.date()
        )
    fake = item.model_copy(
        update={"locations": (item.locations[0].model_copy(update={"source_path": ("invented",)}),)}
    )
    assert not verify_reference_provenance(agency(), fake)


def test_noncurrent_rule_cannot_claim_current_verification_but_raw_is_retained():
    document = rule(current=False)
    item, chunk = packed(document)
    assert not verify_reference_provenance(document, item)
    unverified = reference_evidence_from_chunk(
        chunk, manifest_sha256="a" * 64, source_checked_at=NOW
    )
    assert verify_reference_provenance(document, unverified)
    assert not verify_reference_provenance(
        document, item.model_copy(update={"verified_current_on": NOW.date() + timedelta(days=1)})
    )


def test_unicode_partial_ranges_reconstruct_the_same_source_field():
    document = rule()
    chunks = chunk_reference(document, snapshot_id=uuid4(), max_chars=32, overlap=4)
    for chunk in chunks.documents:
        item = reference_evidence_from_chunk(
            chunk, manifest_sha256="a" * 64, source_checked_at=NOW, verified_current_on=NOW.date()
        )
        assert verify_reference_provenance(document, item)


def test_unprocessed_image_cannot_be_approved_even_when_projected_text_matches():
    original = agency()
    _, chunk = packed(original)
    raw = original.raw_source.replace(
        "합성 답변".encode(), '<img src="https://external.invalid/">합성 답변'.encode()
    )
    document = parse_knrec_page(raw, kind="housing_faq", collected_at=NOW)
    changed = deepcopy(chunk)
    changed.metadata.update(
        raw_sha256=document.raw_sha256,
        version_key=document.version_key,
        version_id=str(reference_version_id(document.source_key, document.version_key)),
    )
    changed.metadata["location"].update(
        html_start=document.sections[0].html_start, html_end=document.sections[0].html_end
    )
    item = reference_evidence_from_chunk(changed, manifest_sha256="a" * 64, source_checked_at=NOW)
    assert not verify_reference_provenance(document, item)
