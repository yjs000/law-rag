"""Official API adapter for the framework-independent collection runner."""

from datetime import datetime

from .ingestion import CollectionFailure, CollectionScope
from .law_api import LawAPI
from .law_documents import LawListEntry, LoadedLaw
from .law_listing import LawListingError, collect_law_list
from .law_loading import LawLoadError, load_law


class OfficialLawSource:
    def __init__(self, client: LawAPI) -> None:
        self.client = client

    def discover(self, scope: CollectionScope) -> tuple[LawListEntry, ...]:
        try:
            return collect_law_list(
                self.client,
                scope.query,
                history=scope.history,
                page_size=scope.page_size,
                max_pages=scope.max_pages,
            )
        except LawListingError as error:
            raise CollectionFailure(
                "listing", error.code, retry_not_before=error.retry_not_before
            ) from None

    def load(self, reference: LawListEntry, collected_at: datetime) -> LoadedLaw:
        try:
            return load_law(
                self.client,
                collected_at=collected_at,
                master_id=reference.master_id,
                effective_on=reference.effective_on,
            )
        except LawLoadError as error:
            raise CollectionFailure(
                error.stage,
                error.code,
                attempted_format=("XML" if error.stage.startswith("xml") else "JSON"),
                fallback_reason=error.fallback_reason,
                retry_not_before=error.retry_not_before,
            ) from None
