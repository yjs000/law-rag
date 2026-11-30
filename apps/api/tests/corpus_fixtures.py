"""Shared validated-source setup for PostgreSQL publication/retrieval integration tests."""

import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import text

from law_rag_api.ingestion import CollectionScope, run_collection
from law_rag_api.ingestion_records import PostgreSQLCollectionRecords
from law_rag_api.law_documents import LawListEntry, LoadedLaw, parse_law_json
from law_rag_api.publication import snapshot_documents
from law_rag_api.vector_store import open_vector_store

NOW = datetime(2026, 11, 30, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures/official_law_excerpt.json"


def collect_snapshot_factory(engine):
    master = str(uuid4().int)[:15]
    tick = 0

    def now():
        nonlocal tick
        tick += 1
        return NOW + timedelta(seconds=tick)

    def run(
        *, changed=False, history=False, master_id=None, effective=None, clock=None, transform=None
    ):
        payload = json.loads(FIXTURE.read_bytes())
        if changed:
            payload["법령"]["조문"]["조문단위"][0]["조문내용"] += "\n구조 검사용 변경"
        if effective:
            payload["법령"]["기본정보"]["시행일자"] = effective
            payload["법령"]["법령키"] = "example-" + effective
        if transform is not None:
            transform(payload)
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


def stage_chunks(engine, snapshot_id, *, subset=None, max_chars=1600, overlap=160):
    snapshot = snapshot_documents(engine, snapshot_id, max_chars=max_chars, overlap=overlap)
    documents = snapshot.documents if subset is None else snapshot.documents[subset]

    async def scenario():
        async with open_vector_store(SecretStr(os.environ["TEST_DATABASE_URL"])) as store:
            await store.put(documents, [[1.0] + [0.0] * 4095 for _ in documents])

    asyncio.run(scenario())
    return snapshot
