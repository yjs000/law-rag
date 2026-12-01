"""Explicit operator collection/storage only; never run on startup or deployment."""

import argparse
import json
from dataclasses import asdict
from datetime import UTC, datetime

from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .administrative_rules import AdministrativeRuleError, load_administrative_rule
from .agency_documents import AgencyDocumentError, load_knrec_page
from .database import create_database_engine
from .law_api import LawAPI, LawAPIError
from .reference_storage import ReferenceDocument, ReferenceStorageError, store_reference_document
from .settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Retain one administrative/agency source without indexing"
    )
    parser.add_argument(
        "--kind", choices=["administrative_rule", "housing_faq", "housing_notice"], required=True
    )
    parser.add_argument("--rule-id")
    parser.add_argument("--version-id")
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    engine = None
    try:
        settings = Settings()
        if settings.database_url is None:
            raise ReferenceStorageError("database_required")
        url = make_url(settings.database_url.get_secret_value())
        if (
            url.host not in {"localhost", "127.0.0.1", "::1"}
            or settings.environment == "production"
        ) and not args.allow_remote:
            raise ReferenceStorageError("remote_reference_storage_requires_allow_remote")
        collected_at = datetime.now(UTC)
        document: ReferenceDocument
        if args.kind == "administrative_rule":
            if (
                settings.law_api_oc is None
                or not args.rule_id
                or not args.version_id
                or args.page != 1
            ):
                raise ReferenceStorageError("rule_context_and_credentials_required")
            document = load_administrative_rule(
                LawAPI(settings.law_api_oc),
                rule_id=args.rule_id,
                version_id=args.version_id,
                collected_at=collected_at,
            )
        else:
            if args.rule_id is not None or args.version_id is not None:
                raise ReferenceStorageError("invalid_reference_context")
            document = load_knrec_page(kind=args.kind, collected_at=collected_at, page=args.page)
        # HTTP is complete and closed before the first DB connection/transaction.
        engine = create_database_engine(settings.database_url)
        stored = store_reference_document(engine, document)
        print(json.dumps(asdict(stored), default=str))
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "reference_storage_cancelled"}))
        return 130
    except (
        ReferenceStorageError,
        AdministrativeRuleError,
        AgencyDocumentError,
        LawAPIError,
    ) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"error": "invalid_reference_configuration"}))
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
