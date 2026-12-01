"""Explicit reference indexing; no startup/HTTP hook or provider activation."""

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .database import create_database_engine
from .index_snapshot import embed_index_documents
from .nvidia_embeddings import EmbeddingError
from .provider_budget import ProviderBudgetError
from .publication import PublicationError
from .reference_publication import publish_reference_snapshot, reference_snapshot_documents
from .settings import Settings
from .vector_store import VectorStoreError


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Index one retained reference and atomically publish its complete manifest"
    )
    parser.add_argument("--snapshot", type=UUID, required=True)
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    engine = None
    try:
        settings = Settings()
        if settings.database_url is None:
            raise PublicationError("database_required")
        url = make_url(settings.database_url.get_secret_value())
        if (
            url.host not in {"localhost", "127.0.0.1", "::1"}
            or settings.environment == "production"
        ) and not args.allow_remote:
            raise PublicationError("remote_reference_indexing_requires_allow_remote")
        engine = create_database_engine(settings.database_url)
        snapshot = reference_snapshot_documents(engine, args.snapshot)
        report = asyncio.run(
            embed_index_documents(settings, snapshot.documents, corpus="reference")
        )
        if report.stored != len(snapshot.documents):
            print(
                json.dumps(
                    {
                        "status": "incomplete",
                        "snapshot_id": str(args.snapshot),
                        "stored": report.stored,
                        "total": len(snapshot.documents),
                        "model_calls": report.model_calls,
                        "errors": sorted(
                            {item.error_code for item in report.items if item.error_code}
                        ),
                    }
                )
            )
            return 1
        publication = publish_reference_snapshot(engine, args.snapshot)
        print(
            json.dumps(
                {
                    "status": "index_ready",
                    "source_key": publication.source_key,
                    "snapshot_id": str(args.snapshot),
                    "chunk_count": publication.chunk_count,
                    "model_calls": report.model_calls,
                    "source_checked_at": str(publication.source_checked_at),
                    "skipped_ranges": len(snapshot.unprocessed["skipped_ranges"]),
                }
            )
        )
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "reference_indexing_cancelled"}))
        return 130
    except (PublicationError, EmbeddingError, ProviderBudgetError, VectorStoreError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"error": "invalid_reference_index_configuration"}))
        return 2
    except Exception:
        print(json.dumps({"error": "reference_indexing_failed"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
