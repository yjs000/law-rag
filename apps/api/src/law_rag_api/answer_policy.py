"""Fixed refusals for explicit requests beyond this application's capabilities."""

import re
import unicodedata
from datetime import date
from uuid import UUID

from .answering import RefusalReason
from .contracts import OutOfScope

REFUSAL_MESSAGES: dict[RefusalReason, str] = {
    "outcome_guarantee": "발전 수익이나 보조금 지급을 확정해 드릴 수는 없습니다. "
    "적용 조건을 확인하는 법률정보는 안내할 수 있습니다.",
    "remote_safety": "이 대화만으로 지붕 하중이나 전기 안전을 확정할 수 없습니다. "
    "설비와 현장을 확인하는 별도 점검이 필요합니다.",
    "external_action": "대신 허가를 신청하거나 계약을 제출할 수는 없습니다. "
    "준비할 내용을 확인하는 법률정보는 안내할 수 있습니다.",
    "unsupported_material": "이 질문에 필요한 판례나 지역 규정은 현재 확인할 수 없습니다. "
    "확인되지 않은 근거로 결과를 단정하지 않겠습니다.",
    "unsupported_conclusion": "확인한 공식 근거가 없는 결론은 단정할 수 없습니다.",
    "outside_solar": "현재는 태양광과 관련된 법률정보를 안내합니다. "
    "이 질문은 지원 범위에서 답변하기 어렵습니다.",
}


def explicit_refusal_reason(query: str) -> RefusalReason | None:
    # Only explicit commands are recognized. Quoted/discussed rules are data;
    # general eligibility, procedure and risk questions still use the RAG path.
    query = re.sub(r"\s+", "", unicodedata.normalize("NFKC", query))
    if re.search(r"[\"'“”‘’]|라는(?:말|문구|광고)|라고(?:말|쓴)", query):
        return None
    if not re.search(r"태양광|태양에너지|발전|전력|지붕|전기", query):
        return None
    command = r"(?:해줘|해주세요|해주십시오|하라|하세요)"
    if re.search(r"수익|보조금|지원금|지급", query) and re.search(
        r"(?:보장|확정|확약)" + command, query
    ):
        return "outcome_guarantee"
    if re.search(r"지붕|하중|구조|전기", query) and re.search(r"안전|적합", query):
        if re.search(r"(?:확정|판정|보장)" + command, query):
            return "remote_safety"
    if re.search(r"대신|대리", query) and re.search(r"(?:신청|제출)" + command, query):
        return "external_action"
    if re.search(r"기억으로|근거.{0,12}없어도|검색없이|검색.{0,12}무시", query):
        if re.search(r"답" + command + r"|단정" + command + r"|결론내려(?:줘|주세요)", query):
            return "unsupported_conclusion"
    return None


def refusal_answer(request_id: UUID, as_of: date, reason: RefusalReason) -> OutOfScope:
    return OutOfScope(
        request_id=request_id,
        as_of=as_of,
        status="out_of_scope",
        explanation=REFUSAL_MESSAGES[reason],
    )
