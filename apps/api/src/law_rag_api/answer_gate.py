"""Publish only typed answers with structurally verified canonical evidence.

Meaning/entailment and applicability are evaluated separately, not inferred from
the retrieval distance or the presence of a valid citation.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import ValidationError

from .answering import AnswerDraft, GraphError, ValidationDecision
from .contracts import Answered, InsufficientEvidence, NeedsClarification, OutOfScope
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .search_policy import SOLAR_SOURCE_IDS, SearchConditions

if TYPE_CHECKING:
    from .citations import CitationCheck
    from .evidence_pack import EvidencePack, PackedEvidence

_UNSUPPORTED_MATERIAL = re.compile(r"조례|자치법규|판례|대법원")


_QUANTITY = re.compile(
    r"(?<![0-9A-Za-z_.])[-+]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?\s*"
    r"(?:kwh|kw|mw|w|%|퍼센트|억\s*원|만\s*원|천\s*원|원|개월|년|일|시간|미터|m2|m|가구|세대|배)"
    r"(?![a-z0-9])"
)
_AGENCY_DECISION = re.compile(
    r"(?:지원|보조금|신청|접수|허가|검사|지급).{0,16}"
    r"(?:대상입니다|가능합니다|받을 수 있습니다|면제됩니다|확정)"
)


def _quantities(value: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", value).lower()
    return {re.sub(r"\s+|,", "", match[0]) for match in _QUANTITY.finditer(normalized)}


def _claims_within_evidence(draft: AnswerDraft, canonical: tuple[PackedEvidence, ...]) -> bool:
    # Conservative lexical checks, not entailment or applicability approval.
    by_id = {item.evidence.evidence_id: item.evidence for item in canonical}
    for claim in draft.claims:
        sources = [by_id[identifier] for identifier in claim.evidence_ids]
        supported = set().union(*(_quantities(source.quote) for source in sources))
        if not _quantities(claim.text) <= supported:
            return False
        if claim.kind == "guidance":
            days = [source.item_reference_day or source.published_on for source in sources]
            if any(
                day is None or day.isoformat() not in claim.text for day in days
            ) or _AGENCY_DECISION.search(claim.text):
                return False
    return True


def _out_of_scope(request_id: UUID, conditions: SearchConditions) -> ValidationDecision:
    return ValidationDecision(
        code="accepted",
        answer=OutOfScope(
            request_id=request_id,
            as_of=conditions.as_of,
            status="out_of_scope",
            explanation="검증된 공식 자료로 태양광 관련 법률정보를 안내합니다. "
            "이 질문에 필요한 자료나 판단은 현재 지원 범위에서 확인할 수 없습니다.",
        ),
    )


def decide_answer(
    request_id: UUID,
    conditions: SearchConditions,
    pack: EvidencePack,
    draft: AnswerDraft,
    citations: CitationCheck,
) -> ValidationDecision:
    if pack.status == "not_ready":
        raise GraphError("corpus_not_ready")
    if pack.as_of != conditions.as_of:
        raise GraphError("evidence_date_mismatch")
    if pack.status == "empty":
        return ValidationDecision(
            code="accepted",
            answer=InsufficientEvidence(
                request_id=request_id,
                as_of=conditions.as_of,
                status="insufficient_evidence",
                reason="unsupported_date" if pack.reason == "unsupported_date" else "not_found",
            ),
        )
    try:
        # Recheck even injected/internal drafts, rather than trusting model_copy.
        draft = AnswerDraft.model_validate(draft.model_dump())
        if conditions.as_of > conditions.reference_day:
            return ValidationDecision(
                code="accepted",
                answer=InsufficientEvidence(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="insufficient_evidence",
                    reason="unsupported_date",
                ),
            )
        if conditions.mode == "historical" and conditions.date_basis == "current_date":
            return ValidationDecision(
                code="accepted",
                answer=NeedsClarification(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="needs_clarification",
                    questions=("설치·허가·행위가 있었던 날짜는 언제인가요?",),
                ),
            )
        if citations.code != "valid":
            return ValidationDecision(code="invalid_citation", answer=None)
        # Local ordinances and court decisions are not in the approved corpus.
        if _UNSUPPORTED_MATERIAL.search(conditions.query):
            return _out_of_scope(request_id, conditions)
        if draft.status == "needs_clarification":
            return ValidationDecision(
                code="accepted",
                answer=NeedsClarification(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="needs_clarification",
                    questions=draft.questions,
                ),
            )
        if draft.status == "insufficient_evidence":
            assert draft.reason is not None
            return ValidationDecision(
                code="accepted",
                answer=InsufficientEvidence(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="insufficient_evidence",
                    reason=draft.reason,
                ),
            )
        if draft.status == "out_of_scope":
            # Do not publish free-form unsupported legal conclusions as an explanation.
            return _out_of_scope(request_id, conditions)
        cited = {identifier for claim in draft.claims for identifier in claim.evidence_ids}
        canonical = citations.evidence
        if (
            not canonical
            or len(canonical) > 30
            or len({item.evidence.evidence_id for item in canonical}) != len(canonical)
            or cited != {item.evidence.evidence_id for item in canonical}
            or not {item.evidence.source_id for item in canonical}
            <= set(SOLAR_SOURCE_IDS + REFERENCE_SOURCE_KEYS)
        ):
            return ValidationDecision(code="invalid_citation", answer=None)
        versions: dict[str, UUID] = {}
        for item in canonical:
            previous = versions.setdefault(item.evidence.source_id, item.version_id)
            if previous != item.version_id:
                return ValidationDecision(
                    code="accepted",
                    answer=InsufficientEvidence(
                        request_id=request_id,
                        as_of=conditions.as_of,
                        status="insufficient_evidence",
                        reason="conflicting_sources",
                    ),
                )
        if "행정규칙" in conditions.query and not any(
            item.evidence.source_kind == "administrative_rule" for item in canonical
        ):
            return ValidationDecision(
                code="accepted",
                answer=InsufficientEvidence(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="insufficient_evidence",
                    reason="not_found",
                ),
            )
        if not _claims_within_evidence(draft, canonical):
            return ValidationDecision(code="unsupported_claim", answer=None)
        answer = Answered(
            request_id=request_id,
            as_of=conditions.as_of,
            status="answered",
            claims=draft.claims,
            evidence=tuple(item.evidence for item in canonical),
        )
        return ValidationDecision(code="accepted", answer=answer)
    except (ValidationError, TypeError, ValueError):
        return ValidationDecision(code="invalid_citation", answer=None)
