"""Law JSON to immutable domain records, retaining the exact source for provenance."""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal


class LawParseError(ValueError):
    pass


@dataclass(frozen=True)
class Provision:
    kind: Literal["article", "paragraph", "item", "subitem"]
    number: str | None
    branch_number: str | None
    effective_from: date | None
    title: str | None
    text: tuple[str, ...] = field(repr=False)
    children: tuple["Provision", ...] = field(repr=False)


@dataclass(frozen=True)
class LawDocument:
    law_id: str
    version_key: str
    title: str
    promulgated_on: date
    effective_from: date
    collected_at: datetime
    provisions: tuple[Provision, ...] = field(repr=False)
    raw_source: bytes = field(repr=False)
    source_format: Literal["JSON", "XML"] = "JSON"


@dataclass(frozen=True)
class LawListEntry:
    law_id: str
    master_id: str
    title: str | None
    effective_on: date
    promulgated_on: date


@dataclass(frozen=True)
class LoadedLaw:
    document: LawDocument
    fallback_reason: str | None


def law_date(value: object) -> date:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{8}", value) is None:
        raise LawParseError("invalid_date")
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:
        raise LawParseError("invalid_date") from None


def object_rows(value: object) -> tuple[dict[str, Any], ...]:
    # The official API serializes a singleton as an object and plural rows as a list.
    rows = value if isinstance(value, list) else [value]
    if not rows or any(not isinstance(row, dict) or not row for row in rows):
        raise LawParseError("invalid_rows")
    return tuple(rows)


def required_text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise LawParseError("missing_or_invalid_text")
    return value


def optional_text(data: dict[str, Any], key: str) -> str | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, str):
        raise LawParseError("invalid_text")
    return value


def text_parts(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return tuple(value)
    raise LawParseError("invalid_provision_text")


def parse_provision(data: dict[str, Any], level: int = 0) -> Provision:
    kinds: tuple[Literal["article", "paragraph", "item", "subitem"], ...] = (
        "article",
        "paragraph",
        "item",
        "subitem",
    )
    prefixes = ("조문", "항", "호", "목")
    prefix = prefixes[level]
    content_key = prefix + "내용"
    parts = text_parts(data[content_key]) if content_key in data else ()
    children: tuple[Provision, ...] = ()
    if level < 3 and prefixes[level + 1] in data:
        children = tuple(
            parse_provision(child, level + 1) for child in object_rows(data[prefixes[level + 1]])
        )
    if not any(part.strip() for part in parts) and not children:
        raise LawParseError("empty_provision")
    return Provision(
        kind=kinds[level],
        number=(
            required_text(data, "조문번호") if level == 0 else optional_text(data, prefix + "번호")
        ),
        branch_number=optional_text(data, prefix + "가지번호"),
        effective_from=(
            law_date(data["조문시행일자"])
            if data.get("조문시행일자") is not None and data.get("조문시행일자") != ""
            else None
        ),
        title=optional_text(data, prefix + "제목"),
        text=parts,
        children=children,
    )


def parse_law_json(content: bytes, *, collected_at: datetime) -> LawDocument:
    if collected_at.tzinfo is None or collected_at.utcoffset() is None:
        raise LawParseError("collection_time_requires_timezone")
    try:
        payload = json.loads(content)
    except (ValueError, UnicodeError):
        raise LawParseError("invalid_json") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("법령"), dict):
        raise LawParseError("missing_law")
    law = payload["법령"]
    basic = law.get("기본정보")
    articles = law.get("조문")
    if not isinstance(basic, dict) or not isinstance(articles, dict):
        raise LawParseError("missing_law_sections")
    law_id = required_text(basic, "법령ID")
    if re.fullmatch(r"[0-9]{1,20}", law_id) is None:
        raise LawParseError("invalid_law_id")
    provisions = tuple(parse_provision(item) for item in object_rows(articles.get("조문단위")))
    return LawDocument(
        law_id=law_id,
        version_key=required_text(law, "법령키"),
        title=required_text(basic, "법령명_한글"),
        promulgated_on=law_date(basic.get("공포일자")),
        effective_from=law_date(basic.get("시행일자")),
        collected_at=collected_at,
        provisions=provisions,
        raw_source=content,
    )
