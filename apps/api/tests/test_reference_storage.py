import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event, insert, text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from test_retrieval import corpus as corpus

from law_rag_api.administrative_rules import parse_administrative_rule
from law_rag_api.agency_documents import parse_knrec_page
from law_rag_api.reference_models import ReferenceSnapshot, ReferenceSource
from law_rag_api.reference_storage import ReferenceStorageError, store_reference_document
from law_rag_api.source_models import LawSource

NOW = datetime(2026, 12, 1, tzinfo=UTC)
FIXTURES = Path(__file__).parent / "fixtures"


def rule(*, changed=False, current=True):
    payload = json.loads((FIXTURES / "administrative_rule_excerpt.json").read_bytes())
    if changed:
        payload["AdmRulService"]["조문내용"][1] += "\n별도 구조 검사 버전"
    if not current:
        payload["AdmRulService"]["행정규칙기본정보"]["현행여부"] = "N"
    return parse_administrative_rule(
        json.dumps(payload, ensure_ascii=False).encode(),
        expected_rule_id="33702",
        expected_version_id="2100000274034",
        collected_at=NOW,
    )


def agency(kind="faq", *, changed=False):
    raw = (FIXTURES / f"housing_{kind}_excerpt.html").read_bytes()
    if changed:
        raw = raw.replace("합성".encode(), "변경한 합성".encode())
    return parse_knrec_page(
        raw, kind="housing_faq" if kind == "faq" else "housing_notice", collected_at=NOW
    )


def test_raw_metadata_and_observations_are_idempotent_without_rewriting_first_fetch(corpus):
    doc = rule()
    first = store_reference_document(corpus, doc)
    again = store_reference_document(corpus, doc)
    later = store_reference_document(corpus, replace(doc, collected_at=NOW + timedelta(days=1)))
    assert first.created and first.observation_created
    assert not again.created and not again.observation_created
    assert not later.created and later.observation_created
    assert first.snapshot_id == again.snapshot_id == later.snapshot_id
    with corpus.connect() as c:
        row = c.execute(text("SELECT * FROM legal.reference_snapshots")).one()
        observations = (
            c.execute(
                text("SELECT collected_at FROM legal.reference_observations ORDER BY collected_at")
            )
            .scalars()
            .all()
        )
    assert row.raw_source == doc.raw_source and bytes(row.raw_sha256).hex() == doc.raw_sha256
    assert row.first_collected_at == NOW and observations == [NOW, NOW + timedelta(days=1)]
    assert row.source_metadata["effective_from"] == "2025-12-24"
    assert row.source_metadata["effective_until"] is None
    assert row.source_metadata["sections"][1]["source_path"] == list(doc.sections[1].source_path)
    assert row.source_metadata["sections"][1]["source_end"] == doc.sections[1].source_end


def test_same_numeric_external_id_is_separate_from_national_law_and_other_kinds(corpus):
    with corpus.begin() as c:
        c.execute(insert(LawSource).values(source_id="33702"))
        c.execute(
            insert(ReferenceSource).values(
                source_key="agency_notice:33702", source_kind="agency_notice", external_id="33702"
            )
        )
    result = store_reference_document(corpus, rule())
    assert result.source_key == "administrative_rule:33702"
    with corpus.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM legal.law_sources WHERE source_id='33702'")) == 1
        assert (
            c.scalar(text("SELECT count(*) FROM legal.reference_sources WHERE external_id='33702'"))
            == 2
        )


def test_same_url_changed_html_and_same_rule_version_changed_raw_are_retained(corpus):
    snapshots = [
        store_reference_document(corpus, doc)
        for doc in [agency(), agency(changed=True), rule(), rule(changed=True)]
    ]
    assert len({x.snapshot_id for x in snapshots}) == 4
    with corpus.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM legal.reference_sources")) == 2
        assert c.scalar(text("SELECT count(*) FROM legal.reference_snapshots")) == 4
        assert (
            c.scalar(
                text(
                    "SELECT count(DISTINCT version_key) FROM legal.reference_snapshots "
                    "WHERE source_key='administrative_rule:33702'"
                )
            )
            == 1
        )


def test_mixed_dates_closed_notice_unread_attachments_and_noncurrent_rule_remain_distinct(corpus):
    for doc in [agency(), agency("notice"), rule(current=False)]:
        store_reference_document(corpus, doc)
    with corpus.connect() as c:
        rows = {
            r.source_key: r.source_metadata
            for r in c.execute(
                text("SELECT source_key,source_metadata FROM legal.reference_snapshots")
            )
        }
    faq = rows["agency_guidance:knrec:housing_faq:1"]
    assert [s["reference_day"] for s in faq["sections"]] == ["2026-02-25", "2024-08-22"]
    assert faq["published_on"] is None and faq["effective_until"] is None
    notice = rows["agency_notice:knrec:6323"]
    assert notice["observed_state"] == "closed" and notice["attachments"][0]["status"] == "unread"
    assert notice["published_on"] == "2026-03-17" and notice["updated_on"] is None
    admin = rows["administrative_rule:33702"]
    assert not admin["reported_current"] and admin["effective_until"] is None


@pytest.mark.parametrize("kind", ["hash", "title", "position", "url", "time"])
def test_constructed_or_tampered_contract_is_rejected_before_database_access(kind):
    doc = agency()
    if kind == "hash":
        doc = replace(doc, raw_sha256="0" * 64)
    if kind == "title":
        doc = replace(doc, title="fabricated title")
    if kind == "position":
        doc = replace(doc, sections=(replace(doc.sections[0], html_start=0), *doc.sections[1:]))
    if kind == "url":
        doc = replace(doc, source_url="https://private.invalid/?token=secret")
    if kind == "time":
        doc = replace(doc, collected_at=NOW.replace(tzinfo=None))
    engine = MagicMock()
    with pytest.raises(ReferenceStorageError, match="invalid_reference_document"):
        store_reference_document(engine, doc)
    engine.begin.assert_not_called()


def test_partial_write_rolls_back_source_snapshot_and_observation(corpus):
    def fail(_conn, _cursor, statement, _parameters, _context, _many):
        if "INSERT INTO legal.reference_observations" in statement:
            raise SQLAlchemyError("synthetic private failure")

    event.listen(corpus, "before_cursor_execute", fail)
    try:
        with pytest.raises(ReferenceStorageError, match="reference_storage_unavailable") as error:
            store_reference_document(corpus, rule())
        assert error.value.__cause__ is None and "private" not in str(error.value)
    finally:
        event.remove(corpus, "before_cursor_execute", fail)
    with corpus.connect() as c:
        for table in ["reference_sources", "reference_snapshots", "reference_observations"]:
            assert c.scalar(text(f"SELECT count(*) FROM legal.{table}")) == 0


@pytest.mark.parametrize("table", ["reference_snapshots", "reference_observations"])
@pytest.mark.parametrize("action", ["UPDATE", "DELETE"])
def test_snapshot_and_observation_are_append_only(corpus, table, action):
    store_reference_document(corpus, rule())
    with corpus.begin() as c:
        sql = (
            f"UPDATE legal.{table} SET snapshot_id=snapshot_id"
            if action == "UPDATE"
            else f"DELETE FROM legal.{table}"
        )
        with pytest.raises(ProgrammingError, match="append-only"), c.begin_nested():
            c.execute(text(sql))
        assert c.scalar(text(f"SELECT count(*) FROM legal.{table}")) == 1


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_public_browser_roles_cannot_read_new_tables(corpus, role):
    store_reference_document(corpus, agency("notice"))
    with corpus.begin() as c:
        assert c.scalar(
            text(
                "SELECT bool_and(relrowsecurity) FROM pg_class WHERE oid IN ("
                "'legal.reference_sources'::regclass,'legal.reference_snapshots'::regclass,"
                "'legal.reference_observations'::regclass)"
            )
        )
        c.execute(text(f"SET LOCAL ROLE {role}"))
        for table in ["reference_sources", "reference_snapshots", "reference_observations"]:
            with pytest.raises(ProgrammingError), c.begin_nested():
                c.execute(text(f"SELECT * FROM legal.{table}"))
        c.execute(text("RESET ROLE"))


def test_existing_metadata_conflict_is_not_silently_overwritten(corpus):
    doc = rule()
    with corpus.begin() as c:
        c.execute(
            insert(ReferenceSource).values(
                source_key=doc.source_key, source_kind=doc.source_kind, external_id=doc.rule_id
            )
        )
        c.execute(
            insert(ReferenceSnapshot).values(
                source_key=doc.source_key,
                version_key=doc.version_id,
                source_format="JSON",
                raw_source=doc.raw_source,
                raw_sha256=bytes.fromhex(doc.raw_sha256),
                source_metadata={"old_projection": True},
                first_collected_at=NOW,
            )
        )
    with pytest.raises(ReferenceStorageError, match="reference_metadata_conflict"):
        store_reference_document(corpus, doc)
    with corpus.connect() as c:
        assert c.scalar(text("SELECT source_metadata FROM legal.reference_snapshots")) == {
            "old_projection": True
        }
        assert c.scalar(text("SELECT count(*) FROM legal.reference_observations")) == 0
