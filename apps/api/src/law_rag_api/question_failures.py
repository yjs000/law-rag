"""One fixed mapping for JSON, SSE and stored-question failures."""

from uuid import UUID

from .events import Failed, FailureCode
from .nvidia_embeddings import EmbeddingError
from .nvidia_generation import GenerationError
from .provider_budget import ProviderBudgetError
from .question_admission import QuestionAdmissionError
from .question_service import QuestionServiceError

QUESTION_ERRORS = (
    TimeoutError,
    QuestionAdmissionError,
    QuestionServiceError,
    EmbeddingError,
    GenerationError,
    ProviderBudgetError,
)


def question_failure(error: Exception, request_id: UUID, sequence: int) -> Failed:
    code: FailureCode = "internal_error"
    retry_after = None
    if isinstance(error, TimeoutError):
        code = "timeout"
    elif isinstance(error, QuestionAdmissionError):
        code = (
            "rate_limited"
            if error.code == "rate_limited"
            else "corpus_not_ready"
            if error.code == "corpus_not_ready"
            else "upstream_unavailable"
        )
        retry_after = error.retry_after if code == "rate_limited" else None
    elif isinstance(error, QuestionServiceError):
        code = "ai_disabled" if str(error) == "ai_disabled" else "upstream_unavailable"
    elif isinstance(error, (EmbeddingError, GenerationError, ProviderBudgetError)):
        code = "upstream_unavailable"
    return Failed(
        request_id=request_id,
        sequence=sequence,
        event="failed",
        code=code,
        retry_after_seconds=retry_after,
    )
