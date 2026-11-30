import asyncio
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from test_citations import setup
from test_retrieval import NOW, prepare
from test_retrieval import corpus as corpus

from law_rag_api.source_lookup import SourceLookupError, lookup_source


def lookup(identifier, day):
    return asyncio.run(
        lookup_source(
            identifier, day, database_url=SecretStr(os.environ["TEST_DATABASE_URL"]), now=NOW
        )
    )


def test_source_lookup_preserves_raw_identity_without_rank_or_model_calls(corpus, collect):
    conditions, pack, _ = setup(corpus, collect)
    item = pack.items[0]
    result = lookup(item.evidence.evidence_id, conditions.as_of)
    assert result.item.evidence == item.evidence
    assert result.item.version_id == item.version_id and result.item.snapshot_id == item.snapshot_id
    assert result.item.locations == item.locations
    assert "rank" not in result.model_dump()["item"]
    assert "cosine_distance" not in result.model_dump()["item"]


def test_unknown_unpublished_or_replaced_ids_are_not_source_successes(corpus, collect):
    conditions, pack, _ = setup(corpus, collect)
    for identifier in ("not-a-source", "e:" + str(uuid4())):
        with pytest.raises(SourceLookupError, match="source_not_found"):
            lookup(identifier, conditions.as_of)
    old = pack.items[0].evidence.evidence_id
    prepare(corpus, collect(changed=True))
    with pytest.raises(SourceLookupError, match="source_not_found"):
        lookup(old, conditions.as_of)


def test_unsupported_dates_cannot_be_replaced_by_current_sources(corpus, collect):
    conditions, pack, _ = setup(corpus, collect)
    with pytest.raises(SourceLookupError, match="source_not_found"):
        lookup(pack.items[0].evidence.evidence_id, conditions.as_of + timedelta(days=1))
    with pytest.raises(SourceLookupError, match="source_not_ready"):
        lookup(pack.items[0].evidence.evidence_id, conditions.as_of - timedelta(days=1))
