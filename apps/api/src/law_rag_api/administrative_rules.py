"""Pinned official administrative rules with reversible, untrusted source text.

This read contract does not publish a corpus or prove applicability on a past day.
The provider's current flag is an observation, not a legal validity interval.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from .law_api import LawAPI
from .law_documents import LawParseError, law_date
from .law_normalization import SourcePath, contains_inline_image


class AdministrativeRuleError(ValueError):
    pass


@dataclass(frozen=True)
class RuleSection:
    source_path: SourcePath
    text: str = field(repr=False)
    article_number: str | None
    indexable: bool
    source_start: int
    source_end: int


@dataclass(frozen=True)
class AdministrativeRule:
    rule_id: str
    version_id: str
    title: str
    promulgation_number: str
    promulgated_on: date
    effective_from: date
    reported_current: bool
    collected_at: datetime
    raw_sha256: str
    sections: tuple[RuleSection, ...] = field(repr=False)
    unprocessed_paths: tuple[SourcePath, ...]
    raw_source: bytes = field(repr=False)
    source_kind: Literal["administrative_rule"] = "administrative_rule"
    source_format: Literal["JSON"] = "JSON"

    @property
    def source_key(self) -> str:
        # Keep separate from a national law with the same numeric external ID.
        return f"administrative_rule:{self.rule_id}"

    @property
    def source_url(self) -> str:
        return f"https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq={self.version_id}"


def _identifier(value: object) -> str:
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{1,20}", value) is None or int(value) == 0:
        raise AdministrativeRuleError("invalid_rule_identifier")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AdministrativeRuleError("missing_rule_metadata")
    return value


def parse_administrative_rule(
    content: bytes,
    *,
    expected_rule_id: str,
    expected_version_id: str,
    collected_at: datetime,
) -> AdministrativeRule:
    expected_rule_id = _identifier(expected_rule_id)
    expected_version_id = _identifier(expected_version_id)
    if collected_at.tzinfo is None or collected_at.utcoffset() is None:
        raise AdministrativeRuleError("rule_clock_requires_timezone")
    if len(content) > LawAPI.MAX_BYTES:
        raise AdministrativeRuleError("rule_source_too_large")
    try:
        payload = json.loads(content)
    except (ValueError, UnicodeError, RecursionError):
        raise AdministrativeRuleError("invalid_rule_json") from None
    root = payload.get("AdmRulService") if isinstance(payload, dict) else None
    basic = root.get("행정규칙기본정보") if isinstance(root, dict) else None
    if not isinstance(root, dict) or not isinstance(basic, dict):
        raise AdministrativeRuleError("missing_rule")
    rule_id = _identifier(basic.get("행정규칙ID"))
    version_id = _identifier(basic.get("행정규칙일련번호"))
    if (rule_id, version_id) != (expected_rule_id, expected_version_id):
        raise AdministrativeRuleError("rule_identity_mismatch")
    current = basic.get("현행여부")
    if current not in ("Y", "N"):
        raise AdministrativeRuleError("invalid_rule_current_flag")
    try:
        promulgated_on = law_date(basic.get("발령일자"))
        effective_from = law_date(basic.get("시행일자"))
    except LawParseError:
        raise AdministrativeRuleError("invalid_rule_date") from None
    body = root.get("조문내용")
    entries: list[tuple[object, SourcePath]]
    if isinstance(body, str):
        entries = [(body, ("AdmRulService", "조문내용"))]
    elif isinstance(body, list) and body and len(body) <= 20_000:
        entries = [(item, ("AdmRulService", "조문내용", i)) for i, item in enumerate(body)]
    else:
        raise AdministrativeRuleError("invalid_rule_sections")
    sections: list[RuleSection] = []
    unprocessed: list[SourcePath] = []
    for value, path in entries:
        if not isinstance(value, str):
            raise AdministrativeRuleError("invalid_rule_section_text")
        # A numbered article is distinct from a chapter heading or arbitrary text.
        match = re.match(r"^\s*(제[0-9]+조(?:의[0-9]+)?)(?=[\s(])", value)
        indexable = bool(match) and not contains_inline_image(value)
        sections.append(
            RuleSection(path, value, match[1] if match else None, indexable, 0, len(value))
        )
        if not indexable:
            unprocessed.append(path)
    if not any(s.indexable for s in sections):
        raise AdministrativeRuleError("missing_rule_articles")
    for key, value in root.items():
        if key not in {"행정규칙기본정보", "조문내용"} and value not in (None, "", {}, []):
            # Retain supplementary/attachments in raw without inferring their dates/text.
            unprocessed.append(("AdmRulService", key))
    return AdministrativeRule(
        rule_id=rule_id,
        version_id=version_id,
        title=_text(basic.get("행정규칙명")),
        promulgation_number=_text(basic.get("발령번호")),
        promulgated_on=promulgated_on,
        effective_from=effective_from,
        reported_current=current == "Y",
        collected_at=collected_at,
        raw_sha256=hashlib.sha256(content).hexdigest(),
        sections=tuple(sections),
        unprocessed_paths=tuple(unprocessed),
        raw_source=content,
    )


def load_administrative_rule(
    client: LawAPI,
    *,
    rule_id: str,
    version_id: str,
    collected_at: datetime,
) -> AdministrativeRule:
    # Validate context before spending an API call. This endpoint has no as_of input.
    rule_id, version_id = _identifier(rule_id), _identifier(version_id)
    if collected_at.tzinfo is None or collected_at.utcoffset() is None:
        raise AdministrativeRuleError("rule_clock_requires_timezone")
    payload = client.get_administrative_rule(version_id)
    if payload.format != "JSON":
        raise AdministrativeRuleError("unsupported_rule_format")
    return parse_administrative_rule(
        payload.content,
        expected_rule_id=rule_id,
        expected_version_id=version_id,
        collected_at=collected_at,
    )
