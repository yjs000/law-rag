"""Publish only typed answers with structurally verified canonical evidence.

Meaning/entailment and applicability are evaluated separately, not inferred from
the retrieval distance or the presence of a valid citation.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import ValidationError

from .answering import AnswerDraft, GraphError, ValidationDecision
from .contracts import Answered, InsufficientEvidence, NeedsClarification, OutOfScope
from .search_policy import SOLAR_SOURCE_IDS, SearchConditions

if TYPE_CHECKING:
    from .citations import CitationCheck
    from .evidence_pack import EvidencePack

_UNSUPPORTED_MATERIAL = re.compile(r"조례|자치법규|판례|대법원|행정규칙")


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
        # Initial indexed sources contain national Acts/delegated legislation,
        # not local ordinances, court decisions or administrative rules.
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
            or not {item.evidence.source_id for item in canonical} <= set(SOLAR_SOURCE_IDS)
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
