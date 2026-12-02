"""Publish only typed answers with structurally verified canonical evidence.

Meaning/entailment and applicability are evaluated separately, not inferred from
the retrieval distance or the presence of a valid citation.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import ValidationError

from .answer_policy import refusal_answer
from .answering import (
    AnswerDraft,
    ClarificationField,
    GraphError,
    RefusalReason,
    ValidationCode,
    ValidationDecision,
)
from .contracts import (
    Answered,
    Claim,
    Evidence,
    InsufficientEvidence,
    NeedsClarification,
)
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .search_policy import SOLAR_SOURCE_IDS, SearchConditions

if TYPE_CHECKING:
    from .citations import CitationCheck
    from .evidence_pack import EvidencePack, PackedEvidence

_UNSUPPORTED_MATERIAL = re.compile(r"조례|자치법규|판례|대법원")
_TENANT_HINT = re.compile(r"(?:전세|월세).{0,12}(?:사는|살고|사는데)|세입자")

_FACT_QUESTIONS: dict[ClarificationField, str] = {
    "purpose": "만든 전기는 주로 직접 쓰실 건가요, 판매하실 건가요?",
    "region": "설치 장소가 있는 시·군·구는 어디인가요?",
    "capacity": "생각 중이거나 설치한 설비의 용량은 어느 정도인가요? 모르면 모른다고 알려 주세요.",
    "installation_site": "지붕·마당·그 밖의 땅 중 어디에 설치하려고 하시나요?",
    "ownership": "설치 장소는 본인 소유인가요? 다른 사람 소유라면 사용 동의를 받으셨나요?",
    "stage": "현재 설치 계획이나 허가·공사는 어느 단계인가요?",
    "event_date": "설치·허가·행위가 있었던 때는 언제인가요? 정확히 모르면 그 점도 알려 주세요.",
    "land": "땅을 현재 어떻게 이용하고 있나요? 농지·임야인지 아시면 함께 알려 주세요.",
    "notice": "연락한 곳은 어디이며, 어떤 점검과 비용을 안내받으셨나요?",
    "contract": "설치나 전력 거래 때 작성한 계약이 있나요? 있다면 어떤 계약인지 알려 주세요.",
    "change": "어떤 규정이나 안내가 바뀌었다고 들으셨나요?",
    "distance": "집에서 얼마나 떨어진 곳에 설치되는지, 설치 위치와 규모를 아시는 만큼 알려 주세요.",
    "reported_rule": "어떤 허가나 신고가 면제된다는 말을 들으셨나요? "
    "알고 계신 용량이나 안내 출처도 알려 주세요.",
    "installation_form": "설비의 대략적인 높이와 지지·고정 방식은 어떻게 되나요? "
    "모르면 아시는 만큼만 알려 주세요.",
}


def _literal_known_facts(query: str) -> set[ClarificationField]:
    # Only suppress redundant questions for explicit, unambiguous wording.
    # Never turn these hints into search filters or a legal/applicability fact.
    if re.search(r"아니|않|안\s*(?:쓰|팔|설치|달|올|하)|말고|또는|할지|인지|[\"'“”‘’]", query):
        return set()
    known: set[ClarificationField] = set()
    if re.search(
        r"쓰려고|쓸\s*(?:계획|예정)|쓰고\s*싶|사용하려|사용할\s*(?:계획|예정)|"
        r"판매하려|판매할\s*(?:계획|예정)|팔려고|팔고\s*싶|팔\s*생각",
        query,
    ):
        known.add("purpose")
    sites = set(re.findall(r"(지붕|마당)에", query))
    if len(sites) == 1:
        known.add("installation_site")
    return known


_UNIT_ALIASES = {
    "킬로와트시": "kwh",
    "킬로와트": "kw",
    "메가와트": "mw",
    "와트": "w",
    "제곱미터": "m2",
    "퍼센트": "%",
    **{
        unit: unit
        for unit in (
            "kwh",
            "kw",
            "mw",
            "w",
            "%",
            "원",
            "개월",
            "년",
            "일",
            "시간",
            "미터",
            "m2",
            "m",
            "가구",
            "세대",
            "배",
        )
    },
}
_UNIT_ALIASES["미터"] = "m"
_QUANTITY = re.compile(
    r"(?<![0-9A-Za-z_.,])(?P<number>[-+]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*"
    r"(?P<scale>천|만|억)?\s*(?P<unit>"
    + "|".join(re.escape(unit) for unit in sorted(_UNIT_ALIASES, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
_SCALE = {None: 1, "천": 1000, "만": 10000, "억": 100000000}
_AGENCY_DECISION = re.compile(
    r"(?:지원|보조금|신청|접수|허가|검사|지급).{0,16}"
    r"(?:대상입니다|가능합니다|받을 수 있습니다|면제됩니다|확정)|현재(?:에도)?\s*적용"
)


def _quantities(value: str) -> set[tuple[Decimal, str]]:
    # Exact spelling equivalence only. No cross-unit conversion or applicability inference.
    normalized = unicodedata.normalize("NFKC", value).lower()
    with localcontext() as context:
        # Multiplication by a Korean magnitude must not round long source numbers.
        context.prec = max(28, len(normalized) + 8)
        return {
            (
                Decimal(match["number"].replace(",", "")) * _SCALE[match["scale"]],
                _UNIT_ALIASES[match["unit"]],
            )
            for match in _QUANTITY.finditer(normalized)
        }


def _defers_settlement_details(source: Evidence) -> bool:
    return source.source_kind in {
        "national_law",
        "administrative_rule",
    } and "상계거래처리기준에서정하는바에따른다" in re.sub(r"\s+", "", source.quote)


def _compact_text(value: str) -> str:
    return re.sub(r"\s+|,", "", unicodedata.normalize("NFKC", value).lower())


def _source_relation_error(text: str, sources: list[Evidence]) -> ValidationCode | None:
    # These explicit source patterns bound known failures; they are not a general
    # parser for statutory references, roles, or semantic entailment.
    text = _compact_text(text)
    for source in sources:
        if source.source_kind not in {"national_law", "administrative_rule"}:
            continue
        quote = _compact_text(source.quote)
        if "다음달수전전력에서차감" in quote and re.search(
            r"다음(?:달|월)(?:의)?(?:전기)?(?:요금|전기료|금액)"
            r"(?:에서|을|은|이|으로)?[^。.!?]{0,20}?"
            r"차감(?:할수있|합니다|됩니다|한다|하거나|받(?:습니다|을수있))",
            text,
        ):
            return "source_quantity_kind_mismatch"
        if "발전전력이수전전력보다많은경우그차이에대하여" in quote:
            for sentence in re.split(r"[。.!?]", text):
                difference = re.search(
                    r"(?:발전량|발전전력|사용량|수전전력|전력량)[^。.!?]{0,80}?"
                    r"차액(?:을|은|이|에대해|에대하여)?[^。.!?]{0,35}?"
                    r"(?:현금|정산|지급|받|별도(?:의)?전력요금)",
                    sentence,
                )
                if difference and not re.search(
                    r"요금채권|전기요금의|요금의|금액으로환산|요금으로환산|차액(?:이|은)?아니",
                    difference[0],
                ):
                    return "source_quantity_kind_mismatch"
        scopes = re.findall(r"제([0-9]+)항에따른이격거리가적용되지아니한다", quote)
        if len(scopes) == 1:
            for sentence in re.split(r"[。.!?]", text):
                exemption = re.search(
                    r"이격거리[^。.!?]{0,100}?"
                    r"(?:적용되지않|적용되지아니|면제됩니다|없습니다|적용예외(?:가인정됩니다|를인정받을수있습니다|대상이됩니다))",
                    sentence,
                )
                if (
                    exemption
                    and f"제{scopes[0]}항" not in sentence
                    and not re.search(r"단정할수없|뜻은아니|것은아니", sentence)
                ):
                    return "source_scope_mismatch"
        if "수요관리사업자도상호약정체결에참여할수있" in quote and re.search(
            r"수요관리사업자(?:의)?참여(?:가|는)?"
            r"(?:필요(?!하지(?:는)?않|없)|필수(?!가아니|는아니|는아닙))"
            r"|수요관리사업자(?:도|가|는)참여해야",
            text,
        ):
            return "source_role_mismatch"
        if "전기판매사업자에게전력거래중개를요청" in quote and re.search(
            r"수요관리사업자(?:"
            r"(?:가|는)[^.。!?]{0,24}?"
            r"중개(?:하면|하는|하여|하고|하며|하거나|하게|해|합니다|를통해)"
            r"|(?:의)?중개(?:[)）]|로|방식|를통해|입니다))",
            text,
        ):
            return "source_role_mismatch"
    return None


def _solar_exception_mismatch(text: str, sources: list[Evidence]) -> bool:
    # A narrow safety check for an explicit solar kW exception in the cited text.
    # It does not establish eligibility or understand arbitrary legal exceptions.
    claimed = re.findall(
        r"(?:태양광|태양에너지)[^0-9。.;①②③④⑤⑥⑦]{0,24}([0-9]+(?:\.[0-9]+)?)kw(?:이하|까지)",
        _compact_text(text).replace("킬로와트", "kw"),
    )
    if not claimed:
        return False
    for source in sources:
        if source.source_kind not in {"national_law", "administrative_rule"}:
            continue
        exceptions = re.findall(
            r"다만[、,]?(?:태양에너지|태양광)발전설비는([0-9]+(?:\.[0-9]+)?)kw이하",
            _compact_text(source.quote).replace("킬로와트", "kw"),
        )
        if len(exceptions) == 1 and any(
            Decimal(value) != Decimal(exceptions[0]) for value in claimed
        ):
            return True
    return False


def _claim_error(
    draft: AnswerDraft, canonical: tuple[PackedEvidence, ...]
) -> ValidationCode | None:
    # Conservative lexical checks, not entailment or applicability approval.
    by_id = {item.evidence.evidence_id: item.evidence for item in canonical}
    for claim in draft.claims:
        sources = [by_id[identifier] for identifier in claim.evidence_ids]
        if relation_error := _source_relation_error(claim.text, sources):
            return relation_error
        if _solar_exception_mismatch(claim.text, sources):
            return "source_exception_mismatch"
        supported = set().union(*(_quantities(source.quote) for source in sources))
        if not _quantities(claim.text) <= supported:
            return "unsupported_quantity"
        if any(_defers_settlement_details(source) for source in sources) and re.search(
            r"현금|지급|정산", claim.text
        ):
            if re.search(
                r"(?:무조건|누구나).{0,30}(?:받|지급|정산)|"
                r"(?:반드시|자동으로).{0,16}(?:지급|입금|받게|받을)",
                claim.text,
            ):
                return "missing_source_condition"
            if not any(
                "처리기준" in related.text and set(related.evidence_ids) & set(claim.evidence_ids)
                for related in draft.claims
            ):
                return "missing_source_condition"
        if claim.kind == "guidance":
            days = [source.item_reference_day or source.published_on for source in sources]
            if any(day is None for day in days):
                return "missing_guidance_date"
            actual_days = {day.isoformat() for day in days if day is not None}
            if any(
                day not in actual_days and not any(day in source.quote for source in sources)
                for day in re.findall(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", claim.text)
            ):
                return "conflicting_guidance_date"
            if _AGENCY_DECISION.search(claim.text):
                return "unverified_agency_eligibility"
    return None


def _bounded_claims(draft: AnswerDraft, canonical: tuple[PackedEvidence, ...]) -> tuple[Claim, ...]:
    # Only verified dates and an explicit condition already present in the cited
    # normative quote may be supplied. Original legal assertions are not rewritten.
    by_id = {item.evidence.evidence_id: item.evidence for item in canonical}
    claims = []
    for claim in draft.claims:
        days = {
            day.isoformat()
            for identifier in claim.evidence_ids
            if (day := by_id[identifier].item_reference_day or by_id[identifier].published_on)
            is not None
        }
        if claim.kind == "guidance" and any(day not in claim.text for day in days):
            claim = Claim(
                text=" · ".join(sorted(days)) + " 당시 공식 안내: " + claim.text,
                evidence_ids=claim.evidence_ids,
                kind=claim.kind,
            )
        claims.append(claim)
    for source in by_id.values():
        related = [claim for claim in claims if source.evidence_id in claim.evidence_ids]
        if (
            _defers_settlement_details(source)
            and any(re.search(r"현금|지급|정산", claim.text) for claim in related)
            and not any("처리기준" in claim.text for claim in related)
        ):
            claims.append(
                Claim(
                    text="세부 조건은 전기판매사업자의 상계거래 처리기준을 확인해야 합니다.",
                    evidence_ids=(source.evidence_id,),
                    kind="legal",
                )
            )
    return tuple(claims)


def _out_of_scope(
    request_id: UUID,
    conditions: SearchConditions,
    reason: RefusalReason = "unsupported_material",
) -> ValidationDecision:
    if re.search(r"기억으로|근거.{0,12}없어도|검색.{0,12}무시", conditions.query):
        reason = "unsupported_conclusion"
    return ValidationDecision(
        code="accepted",
        answer=refusal_answer(request_id, conditions.as_of, reason),
    )


def decide_answer(
    request_id: UUID,
    conditions: SearchConditions,
    pack: EvidencePack,
    draft: AnswerDraft,
    citations: CitationCheck,
    *,
    confirmed_fact_keys: frozenset[ClarificationField] = frozenset(),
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
            omitted = _literal_known_facts(conditions.query) | set(confirmed_fact_keys)
            fields = draft.questions
            is_tenant = bool(_TENANT_HINT.search(conditions.query))
            if re.search(
                r"(?:점검|검사).{0,12}(?:연락|통보)|(?:연락|통보).{0,16}(?:점검|검사)",
                conditions.query,
            ):
                notice_field: ClarificationField = "notice"
                fields = (
                    notice_field,
                    *(
                        name
                        for name in fields
                        if name
                        in {
                            "contract",
                            "stage",
                            "event_date",
                            "capacity",
                        }
                    ),
                )[:3]
            elif is_tenant:
                ownership_field: ClarificationField = "ownership"
                fields = (ownership_field, *(name for name in fields if name != "ownership"))[:3]
            elif (
                re.search(r"들었|들어봤|들은|들어본|하더라|한다고\s*해", conditions.query)
                and re.search(
                    r"면제|허가|신고|기준|몇\s*킬로|그냥\s*(?:해도|설치)", conditions.query
                )
                and not re.search(r"안\s*들|못\s*들|들은.{0,8}없|들어본.{0,8}없", conditions.query)
            ):
                # Clarify the reported rule, without assuming an installation plan or unit.
                reported_field: ClarificationField = "reported_rule"
                fields = (
                    reported_field,
                    *(
                        name
                        for name in fields
                        if name in {"purpose", "region", "stage", "event_date"}
                    ),
                )[:3]
            elif re.search(r"어떤\s*땅|놀리(?:는|고\s*있는)\s*땅|빈\s*땅", conditions.query):
                land_field: ClarificationField = "land"
                fields = (
                    land_field,
                    *(name for name in fields if name == "region"),
                    *(name for name in fields if name not in {"land", "region"}),
                )[:3]
            elif (
                re.search(r"집.{0,12}지붕", conditions.query)
                and re.search(
                    r"달아볼까|설치하려|설치할까|설치하고\s*싶|달까|달면", conditions.query
                )
                and not re.search(r"설치했|설치된|계약|이미|기존", conditions.query)
            ):
                initial_fields: tuple[ClarificationField, ...] = ("purpose", "region", "ownership")
                fields = (
                    *initial_fields,
                    *(name for name in fields if name not in {*initial_fields, "contract"}),
                )
                if re.search(
                    r"(?:제가|내가|본인이)\s*소유한|(?:제|내|본인)\s*소유(?:의)?\s*집",
                    conditions.query,
                ):
                    omitted.add("ownership")
            if re.search(
                r"(?:집\s*(?:근처|옆|앞)|옆집).{0,24}태양광.{0,16}(?:들어온|들어선|생긴)",
                conditions.query,
            ):
                # A nearby installation is not a request about the reader's contract/purpose.
                omitted.update(("purpose", "ownership", "contract"))
            questions = tuple(
                (
                    "임대인이나 소유자에게 태양광 설치 동의를 받으셨나요? "
                    "합의한 내용이 있으면 알려 주세요."
                    if is_tenant and name == "ownership"
                    else _FACT_QUESTIONS[name]
                )
                for name in fields
                if name not in omitted
                and (
                    name != "notice"
                    or re.search(r"연락|통보|안내문|고지서|요구서", conditions.query)
                )
                and not (
                    name == "purpose"
                    and conditions.purpose is not None
                    or name == "region"
                    and conditions.region is not None
                    or name == "event_date"
                    and conditions.date_basis == "event_date"
                )
            )[:3]
            if not questions:
                return ValidationDecision(code="unsupported_claim", answer=None)
            return ValidationDecision(
                code="accepted",
                answer=NeedsClarification(
                    request_id=request_id,
                    as_of=conditions.as_of,
                    status="needs_clarification",
                    questions=questions,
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
            assert draft.explanation is not None
            return _out_of_scope(request_id, conditions, draft.explanation)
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
        draft = AnswerDraft.model_validate(
            draft.model_dump() | {"claims": _bounded_claims(draft, canonical)}
        )
        claim_error = _claim_error(draft, canonical)
        if claim_error is not None:
            return ValidationDecision(code=claim_error, answer=None)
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
