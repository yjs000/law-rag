"""Explicit bounded indexing command; startup/deployment never invoke this module."""

import argparse
import asyncio
import json
from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from langchain_core.documents import Document
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .database import create_database_engine
from .embedding_jobs import EmbeddingReport, embed_and_store
from .nvidia_embeddings import BoundedNVIDIAEmbeddings, EmbeddingError
from .provider_budget import ProviderBudgetError, open_provider_budget
from .publication import PublicationError, publish_snapshot, snapshot_documents
from .settings import Settings
from .vector_store import VectorStoreError, open_vector_store


async def embed_index_documents(
    settings: Settings,
    documents: Sequence[Document],
    *,
    corpus: Literal["law", "reference"] = "law",
) -> EmbeddingReport:
    if settings.database_url is None:
        raise PublicationError("database_required")
    async with (
        open_provider_budget(settings.database_url, rpm=settings.nvidia_rpm) as budget,
        open_vector_store(settings.database_url, corpus=corpus) as store,
    ):
        model = BoundedNVIDIAEmbeddings(settings, budget)
        return await embed_and_store(documents, model, store)


def main() -> int:
    parser = argparse.ArgumentParser(description="Index and publish one complete retained snapshot")
    parser.add_argument("--snapshot", type=UUID, required=True)
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    engine = None
    try:
        settings = Settings()
        if settings.database_url is None:
            print(json.dumps({"error": "database_required"}))
            return 2
        url = make_url(settings.database_url.get_secret_value())
        if (
            url.host not in {"localhost", "127.0.0.1", "::1"}
            or settings.environment == "production"
        ) and not args.allow_remote:
            print(json.dumps({"error": "remote_indexing_requires_allow_remote"}))
            return 2
        engine = create_database_engine(settings.database_url)
        snapshot = snapshot_documents(engine, args.snapshot)
        report = asyncio.run(embed_index_documents(settings, snapshot.documents))
        if report.stored != len(snapshot.documents):
            print(
                json.dumps(
                    {
                        "status": "incomplete",
                        "snapshot_id": str(args.snapshot),
                        "stored": report.stored,
                        "total": len(snapshot.documents),
                        "model_calls": report.model_calls,
                        "unprocessed_sections": snapshot.unprocessed_sections,
                        "excluded_units": snapshot.excluded_units,
                        "errors": sorted(
                            {item.error_code for item in report.items if item.error_code}
                        ),
                    }
                )
            )
            return 1
        publication = publish_snapshot(engine, args.snapshot)
        print(
            json.dumps(
                {
                    "status": "ready",
                    "snapshot_id": str(args.snapshot),
                    "chunk_count": publication.chunk_count,
                    "model_calls": report.model_calls,
                    "unprocessed_sections": snapshot.unprocessed_sections,
                    "excluded_units": snapshot.excluded_units,
                    "source_checked_at": publication.source_checked_at.isoformat(),
                }
            )
        )
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "indexing_cancelled"}))
        return 130
    except (EmbeddingError, PublicationError, VectorStoreError, ProviderBudgetError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"error": "invalid_index_configuration"}))
        return 2
    except Exception:
        print(json.dumps({"error": "indexing_failed"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
