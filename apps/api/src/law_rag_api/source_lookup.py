"""Read-only source excerpts, tied to published IDs and persisted raw provenance."""

import asyncio
from dataclasses import replace
from datetime import date, datetime
from uuid import UUID

from langchain_core.documents import Document
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .citations import verify_evidence
from .contracts import CalendarDate, Contract, QuestionRequest
from .database import create_async_database_engine, schema_is_missing
from .evidence_pack import SourceEvidence, pack_evidence
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .retrieval import RetrievalResult, SearchHit, resolve_published_sources
from .search_policy import SearchConditions, plan_search


class SourceLookupError(Exception):
    pass


class SourceDetail(Contract):
    as_of: CalendarDate
    item: SourceEvidence


async def lookup_source(
    evidence_id: str,
    as_of: date,
    *,
    database_url: SecretStr,
    now: datetime,
) -> SourceDetail:
    try:
        identifier = UUID(evidence_id.removeprefix("e:"))
        if evidence_id != f"e:{identifier}":
            raise ValueError
    except ValueError:
        raise SourceLookupError("source_not_found") from None
    conditions = plan_search(QuestionRequest(question="공식 근거 원문 조회", as_of=as_of), now=now)
    if not isinstance(conditions, SearchConditions):
        raise SourceLookupError("source_not_found")
    # Source views reproduce retained snapshots, not a claim about today's law.
    conditions = replace(conditions, mode="collected")
    try:
        engine = create_async_database_engine(database_url)
    except (SQLAlchemyError, ValueError):
        raise SourceLookupError("source_store_unavailable") from None
    try:
        async with asyncio.timeout(15):
            selected = None
            any_ready = False
            table = "published_chunks"
            for scope, candidate_table in (
                (conditions, "published_chunks"),
                *(
                    (
                        replace(conditions, source_ids=(), reference_source_keys=(key,)),
                        "published_reference_chunks",
                    )
                    for key in REFERENCE_SOURCE_KEYS
                ),
            ):
                selection = await resolve_published_sources(engine, scope)
                if selection.status != "ready":
                    continue
                any_ready = True
                selected = next(
                    (item for item in selection.sources if str(identifier) in item.chunk_ids), None
                )
                if selected is not None:
                    conditions, table = scope, candidate_table
                    break
            if selected is None:
                raise SourceLookupError("source_not_found" if any_ready else "source_not_ready")
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(f"""
                    SELECT content,langchain_metadata,embedding_spec,version_id,snapshot_id
                    FROM retrieval.{table} WHERE langchain_id=:id
                """),
                        {"id": identifier},
                    )
                ).one_or_none()
            if row is None:
                raise SourceLookupError("source_not_ready")
            metadata = row.langchain_metadata | {
                "embedding_spec": row.embedding_spec,
                "version_id": str(row.version_id),
                "snapshot_id": str(row.snapshot_id),
            }
            hit = SearchHit(
                Document(id=str(identifier), page_content=row.content, metadata=metadata),
                selected.source,
                1,
                0.0,
            )
            # No model or ranking is performed; public SourceEvidence omits metrics.
            pack = pack_evidence(RetrievalResult("ok", None, (hit,), 0, 0), conditions)
            checked = await verify_evidence(
                conditions, pack, {evidence_id}, database_url=database_url
            )
            if checked.code != "valid" or len(checked.evidence) != 1:
                raise SourceLookupError("source_changed")
            return SourceDetail(as_of=as_of, item=checked.evidence[0])
    except TimeoutError:
        raise SourceLookupError("source_lookup_timeout") from None
    except SQLAlchemyError as error:
        raise SourceLookupError(
            "source_not_ready" if schema_is_missing(error) else "source_store_unavailable"
        ) from None
    except (KeyError, TypeError, ValueError):
        raise SourceLookupError("source_store_unavailable") from None
    finally:
        try:
            await engine.dispose()
        except SQLAlchemyError:
            raise SourceLookupError("source_close_failed") from None
