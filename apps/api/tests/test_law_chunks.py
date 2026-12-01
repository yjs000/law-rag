import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from langchain_core.documents import Document

from law_rag_api.law_chunks import ChunkingError, chunk_law
from law_rag_api.law_documents import parse_law_json
from law_rag_api.law_loading import parse_law_xml
from law_rag_api.law_normalization import normalize_law, source_text

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 30, tzinfo=UTC)
VERSION = UUID("f1030c28-5ac6-4323-bb67-8d43e5ec582e")
SNAPSHOT = UUID("7f7251c6-70c5-427a-90b8-524484c3dab7")


def make_document(text=None):
    payload = json.loads((FIXTURES / "official_law_excerpt.json").read_bytes())
    if text is not None:
        payload["법령"]["조문"]["조문단위"][0]["조문내용"] = text
    payload["법령"]["부칙"] = {"부칙단위": [{"부칙내용": "  부칙 원문 "}, {"부칙내용": ""}]}
    return parse_law_json(json.dumps(payload, ensure_ascii=False).encode(), collected_at=NOW)


def chunks(doc, **kwargs):
    return chunk_law(doc, version_id=VERSION, snapshot_id=SNAPSHOT, master_id="123", **kwargs)


@pytest.mark.parametrize("format", ["JSON", "XML"])
def test_documents_are_bounded_and_every_fragment_reconstructs_exactly(format):
    parse = parse_law_json if format == "JSON" else parse_law_xml
    doc = parse(
        (FIXTURES / f"official_law_excerpt.{format.lower()}").read_bytes(), collected_at=NOW
    )
    result = chunks(doc, max_chars=80, overlap=10)
    units = {unit.source_path: unit for unit in normalize_law(doc).units}
    coverage = {path: set() for path in units}
    for chunk in result.documents:
        assert isinstance(chunk, Document)
        assert 0 < len(chunk.page_content) <= 80
        metadata = chunk.metadata
        assert metadata["snapshot_id"] == str(SNAPSHOT)
        assert metadata["source_version"] == doc.version_key
        assert metadata["source_format"] == format
        path = tuple(metadata["unit_path"])
        start, end = metadata["unit_start"], metadata["unit_end"]
        assert chunk.page_content == units[path].text[start:end]
        coverage[path].update(range(start, end))
        for location in metadata["locations"]:
            original = source_text(doc, tuple(location["source_path"]))
            assert (
                chunk.page_content[location["chunk_start"] : location["chunk_end"]]
                == original[location["source_start"] : location["source_end"]]
            )
        # The exact metadata shape survives JSON storage; no dataclass/date/UUID objects leak.
        decoded = json.loads(json.dumps(metadata))
        assert decoded["locations"] == metadata["locations"]
        assert "OC=" not in decoded["source_url"]
    for skipped in result.skipped:
        coverage[skipped.unit_path].update(range(skipped.start, skipped.end))
    for path, unit in units.items():
        assert coverage[path] == set(range(len(unit.text)))


def test_ids_are_deterministic_and_change_with_snapshot_version_or_policy():
    doc = make_document()
    first = chunks(doc)
    assert [d.id for d in first.documents] == [d.id for d in chunks(doc).documents]
    changed = chunk_law(doc, version_id=VERSION, snapshot_id=uuid4(), master_id="123")
    assert not {d.id for d in first.documents} & {d.id for d in changed.documents}
    changed = chunk_law(doc, version_id=uuid4(), snapshot_id=SNAPSHOT, master_id="123")
    assert not {d.id for d in first.documents} & {d.id for d in changed.documents}
    assert first.documents[0].id != chunks(doc, max_chars=1000).documents[0].id
    assert first.documents[0].id != chunks(make_document("바뀐 내용")).documents[0].id
    assert len({d.id for d in first.documents}) == len(first.documents)


def test_long_unicode_text_and_repeated_lines_have_no_gaps_or_trimming():
    doc = make_document("  한글🙂e\u0301\r\n\t" * 500)
    result = chunks(doc, max_chars=160, overlap=16)
    first_path = normalize_law(doc).units[0].source_path
    pieces = [d for d in result.documents if tuple(d.metadata["unit_path"]) == first_path]
    assert len(pieces) > 10
    assert pieces[0].page_content.startswith("  ")
    assert len({d.id for d in pieces}) == len(pieces)
    position = 0
    rebuilt = ""
    for piece in pieces:
        start, end = piece.metadata["unit_start"], piece.metadata["unit_end"]
        assert start <= position
        rebuilt += piece.page_content[position - start :]
        position = end
    assert rebuilt == normalize_law(doc).units[0].text


def test_empty_and_whitespace_are_explicitly_skipped_not_sent_for_embedding():
    doc = make_document(" " * 200 + "마지막 내용")
    result = chunks(doc, max_chars=40, overlap=0)
    assert len(result.skipped) >= 6
    assert all(chunk.page_content.strip() for chunk in result.documents)
    assert all(item.reason == "empty_or_whitespace" for item in result.skipped)
    assert result.documents[-1].metadata["unit_kind"] == "supplementary"
    assert result.documents[-1].metadata["unit_effective_from"] is None


def test_unprocessed_attachments_are_carried_into_each_document():
    payload = json.loads(make_document().raw_source)
    payload["법령"]["별표"] = {"별표단위": {"별표내용": "미지원"}}
    doc = parse_law_json(json.dumps(payload).encode(), collected_at=NOW)
    result = chunks(doc)
    assert result.unprocessed[0].reason == "attachment_not_supported"
    assert all(
        d.metadata["unprocessed"][0]["reason"] == "attachment_not_supported"
        for d in result.documents
    )
    assert "미지원" not in "".join(d.page_content for d in result.documents)
    assert all(json.loads(json.dumps(d.metadata)) == d.metadata for d in result.documents)


def test_chunk_budget_failure_does_not_return_partial_documents():
    with pytest.raises(ChunkingError, match="chunk_budget_exceeded"):
        chunks(make_document("긴 원문" * 1000), max_chars=80, overlap=8, max_chunks=2)


@pytest.mark.parametrize(
    "options",
    [
        {"max_chars": 0},
        {"max_chars": True},
        {"max_chars": 4001},
        {"overlap": -1},
        {"overlap": 800},
        {"overlap": True},
        {"max_chunks": 0},
        {"max_chunks": True},
    ],
)
def test_invalid_limits_fail_before_work(options):
    with pytest.raises(ChunkingError, match="invalid_chunk_configuration"):
        chunks(make_document(), **options)


def test_master_id_cannot_add_api_credentials_to_public_links():
    with pytest.raises(ChunkingError, match="invalid_chunk_configuration"):
        chunk_law(
            make_document(), version_id=VERSION, snapshot_id=SNAPSHOT, master_id="1&OC=secret"
        )


def test_whole_unit_with_unsupported_image_is_excluded_without_losing_provenance():
    doc = make_document("긴 문장" * 500 + '<img src="https://example.invalid/table.png">')
    result = chunks(doc, max_chars=80, overlap=10)
    unit = normalize_law(doc).units[0]
    assert result.skipped[0].reason == "inline_image_not_supported"
    assert result.skipped[0].unit_path == unit.source_path
    assert result.skipped[0].end == len(unit.text)
    assert all(d.metadata["unit_path"] != list(unit.source_path) for d in result.documents)
    assert all(
        any(item["reason"] == "inline_image_not_supported" for item in d.metadata["unprocessed"])
        for d in result.documents
    )
    assert all(d.metadata["chunk_schema"] == "law-units-v3" for d in result.documents)


def test_schema_revision_never_reuses_old_chunk_ids(monkeypatch):
    from law_rag_api import law_chunks

    doc = make_document()
    with monkeypatch.context() as old:
        old.setattr(law_chunks, "CHUNK_SCHEMA", "law-units-v2")
        previous = chunks(doc)
    current = chunks(doc)
    assert not {d.id for d in previous.documents} & {d.id for d in current.documents}
    assert [d.page_content for d in previous.documents] == [
        d.page_content for d in current.documents
    ]
    assert all(d.metadata["chunk_schema"] == "law-units-v3" for d in current.documents)


def test_headings_never_become_chunks_and_keep_excluded_field_paths():
    payload = json.loads((FIXTURES / "official_law_excerpt.json").read_bytes())
    payload["법령"]["조문"]["조문단위"].insert(
        0,
        {
            "조문번호": "1",
            "조문여부": "전문",
            "조문내용": "제1장 총칙",
        },
    )
    doc = parse_law_json(json.dumps(payload, ensure_ascii=False).encode(), collected_at=NOW)
    result = chunks(doc)
    assert all("제1장 총칙" not in d.page_content for d in result.documents)
    assert all(d.metadata["unit_path"] != ["법령", "조문", "조문단위", 0] for d in result.documents)
    assert all(
        any(
            s["source_path"] == ["법령", "조문", "조문단위", 0]
            and s["reason"] == "non_operative_context"
            for s in d.metadata["unprocessed"]
        )
        for d in result.documents
    )
