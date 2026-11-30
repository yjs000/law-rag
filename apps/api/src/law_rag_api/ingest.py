"""Explicit operator command; never invoked by startup, deployment, or a public route."""

import argparse
import json
from dataclasses import asdict
from uuid import UUID

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .database import create_database_engine
from .ingestion import CollectionInterrupted, CollectionScope, RecordError, run_collection
from .ingestion_records import PostgreSQLCollectionRecords
from .ingestion_retry import retry_collection
from .law_api import LawAPI
from .law_collection_source import OfficialLawSource
from .settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect a bounded official law scope")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--query")
    action.add_argument("--retry-run", type=UUID)
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--max-pages", type=int, default=20)
    parser.add_argument("--max-items", type=int, default=100)
    parser.add_argument("--max-seconds", type=float, default=300)
    parser.add_argument("--max-source-bytes", type=int, default=64 * 1024 * 1024)
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    engine = None
    try:
        scope = CollectionScope(
            query=args.query or "retry",
            history=args.history,
            page_size=args.page_size,
            max_pages=args.max_pages,
            max_items=args.max_items,
            max_seconds=args.max_seconds,
            max_source_bytes=args.max_source_bytes,
        )
        settings = Settings()
        if settings.database_url is None or settings.law_api_oc is None:
            print(json.dumps({"error": "database_and_law_credentials_required"}))
            return 2
        url = make_url(settings.database_url.get_secret_value())
        if (
            url.host not in {"localhost", "127.0.0.1", "::1"}
            or settings.environment == "production"
        ) and not args.allow_remote:
            print(json.dumps({"error": "remote_collection_requires_allow_remote"}))
            return 2
        engine = create_database_engine(settings.database_url)
        source = OfficialLawSource(LawAPI(settings.law_api_oc))
        records = PostgreSQLCollectionRecords(engine)
        report = (
            retry_collection(args.retry_run, scope, source, records)
            if args.retry_run
            else run_collection(scope, source, records)
        )
        print(json.dumps(asdict(report), default=str))
        return 0 if report.status == "succeeded" else 1
    except CollectionInterrupted as error:
        print(json.dumps({"run_id": str(error.run_id), "error": error.code}))
        return 130 if error.code == "cancelled" else 1
    except RecordError as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"error": "invalid_configuration"}))
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
