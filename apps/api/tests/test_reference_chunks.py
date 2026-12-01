from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from test_reference_storage import agency, rule

from law_rag_api.agency_documents import parse_knrec_page, project_html_fragment
from law_rag_api.law_chunks import ChunkingError
from law_rag_api.reference_chunks import chunk_reference, reference_version_id


def test_rule_chunks_keep_exact_json_fields_unicode_and_actual_article_labels():
    document = rule()
    sid = uuid4()
    result = chunk_reference(document, snapshot_id=sid, max_chars=32, overlap=4)
    assert result.skipped[0].section_index == 0
    assert result.skipped[0].reason == "non_article_or_unsupported_image"
    assert result.documents
    for doc in result.documents:
        metadata = doc.metadata
        location = metadata["location"]
        section = document.sections[metadata["section_index"]]
        assert doc.page_content == section.text[location["source_start"] : location["source_end"]]
        assert location["source_path"] == list(section.source_path)
        assert metadata["article_number"] == section.article_number
        assert (
            metadata["source_kind"] == "administrative_rule" and metadata["effective_until"] is None
        )
        assert metadata["reference_day"] is None and metadata["snapshot_id"] == str(sid)
        assert UUID(metadata["version_id"]) == reference_version_id(
            document.source_key, document.version_id
        )


def test_agency_text_positions_and_dates_never_become_invented_law_articles():
    document = agency()
    result = chunk_reference(document, snapshot_id=uuid4(), max_chars=32, overlap=4)
    raw = document.raw_source.decode()
    for doc in result.documents:
        metadata = doc.metadata
        location = metadata["location"]
        section = document.sections[metadata["section_index"]]
        projected, unsupported = project_html_fragment(
            raw[location["html_start"] : location["html_end"]]
        )
        assert not unsupported and projected == section.text
        assert projected[location["source_start"] : location["source_end"]] == doc.page_content
        assert metadata["article_number"] is None and metadata["effective_from"] is None
        assert metadata["reference_day"] == str(section.reference_day)
        assert metadata["source_kind"] == "agency_guidance"
        assert "current_eligibility_and_amounts" in metadata["unreviewed"]


def test_closed_notice_and_attachment_unread_survive_chunk_metadata():
    document = agency("notice")
    result = chunk_reference(document, snapshot_id=uuid4())
    assert result.documents and not result.skipped
    metadata = result.documents[0].metadata
    assert metadata["source_kind"] == "agency_notice" and metadata["article_number"] is None
    assert metadata["observed_state"] == "closed" and "attachments_unread" in metadata["unreviewed"]
    assert metadata["published_on"] == "2026-03-17" and metadata["reference_day"] is None


def test_ids_are_stable_for_same_snapshot_and_change_with_source_raw_or_split():
    document = rule()
    sid = uuid4()
    first = chunk_reference(document, snapshot_id=sid)
    assert [d.id for d in first.documents] == [
        d.id for d in chunk_reference(document, snapshot_id=sid).documents
    ]
    for changed in [
        chunk_reference(rule(changed=True), snapshot_id=sid),
        chunk_reference(document, snapshot_id=uuid4()),
        chunk_reference(document, snapshot_id=sid, max_chars=32, overlap=4),
    ]:
        assert not {d.id for d in first.documents} & {d.id for d in changed.documents}
    assert reference_version_id("administrative_rule:1", "2") != reference_version_id(
        "agency_notice:1", "2"
    )


@pytest.mark.parametrize(
    "fragment",
    [
        '<img src="https://external.invalid/a">',
        "<table><tr><td>합성 표</td></tr></table>",
        '<iframe src="https://external.invalid/"></iframe>',
    ],
)
def test_unsupported_media_or_table_section_is_retained_as_skip_not_embedded(fragment):
    original = agency()
    raw = original.raw_source.replace(
        "합성 답변 &amp; 😀".encode(), ("합성 답변 " + fragment).encode()
    )
    document = parse_knrec_page(raw, kind="housing_faq", collected_at=original.collected_at)
    result = chunk_reference(document, snapshot_id=uuid4())
    assert any(
        s.section_index == 0 and s.reason == "table_or_media_unprocessed" for s in result.skipped
    )
    assert all(d.metadata["section_index"] != 0 for d in result.documents)
    assert fragment.encode() in document.raw_source


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chars": 31},
        {"max_chars": True},
        {"overlap": 800},
        {"overlap": -1},
        {"max_chunks": 0},
        {"snapshot_id": "not-uuid"},
    ],
)
def test_invalid_split_context_cannot_make_partial_chunks(kwargs):
    with pytest.raises(ChunkingError, match="invalid_reference_chunk_configuration"):
        chunk_reference(rule(), **({"snapshot_id": uuid4()} | kwargs))


def test_tampered_contract_is_rejected_instead_of_indexed():
    original = agency()
    bad = replace(
        original, sections=(replace(original.sections[0], text="invented"), *original.sections[1:])
    )
    with pytest.raises(ChunkingError, match="reference_document_mismatch"):
        chunk_reference(bad, snapshot_id=uuid4())


def test_chunk_work_budget_includes_empty_windows():
    original = agency()
    raw = original.raw_source.replace("합성 답변 &amp; 😀".encode(), ("a" + " " * 1000).encode())
    document = parse_knrec_page(raw, kind="housing_faq", collected_at=original.collected_at)
    with pytest.raises(ChunkingError, match="reference_chunk_budget_exceeded"):
        chunk_reference(document, snapshot_id=uuid4(), max_chars=32, overlap=4, max_chunks=2)
