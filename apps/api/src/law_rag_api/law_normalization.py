"""Lossless text units and field locations in retained official API snapshots."""

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal

from .law_documents import LawDocument, LawParseError, law_date, optional_text
from .law_loading import decode_law_xml

type SourcePath = tuple[str | int, ...]


@dataclass(frozen=True)
class ProvisionLabel:
    kind: str
    number: str | None
    branch_number: str | None
    title: str | None


@dataclass(frozen=True)
class TextSpan:
    start: int
    end: int
    source_path: SourcePath
    hierarchy: tuple[ProvisionLabel, ...]


@dataclass(frozen=True)
class TextUnit:
    kind: Literal["main", "supplementary"]
    source_path: SourcePath
    text: str = field(repr=False)
    spans: tuple[TextSpan, ...]
    # Supplementary publication dates are not assumed to be effective dates.
    effective_from: date | None
    promulgated_on: date | None = None
    has_unsupported_image: bool = False


@dataclass(frozen=True)
class UnprocessedSection:
    source_path: SourcePath
    reason: Literal[
        "attachment_not_supported",
        "non_operative_context",
        "unknown_section",
        "inline_image_not_supported",
    ]


@dataclass(frozen=True)
class NormalizedLaw:
    law_id: str
    version_key: str
    source_format: Literal["JSON", "XML"]
    source_sha256: str
    units: tuple[TextUnit, ...] = field(repr=False)
    unprocessed: tuple[UnprocessedSection, ...]


def contains_inline_image(text: str) -> bool:
    return re.search(r"<\s*img\b|data:image/", text, re.IGNORECASE) is not None


def decode_source(document: LawDocument) -> dict[str, Any]:
    if document.source_format == "XML":
        return decode_law_xml(document.raw_source)
    try:
        value = json.loads(document.raw_source)
    except (ValueError, UnicodeError):
        raise LawParseError("invalid_json") from None
    if not isinstance(value, dict):
        raise LawParseError("missing_law")
    return value


def source_text(document: LawDocument, path: SourcePath) -> str:
    """Resolve a field path; offsets refer to decoded Unicode, not transport bytes."""
    value: Any = decode_source(document)
    try:
        for part in path:
            if isinstance(part, str) and isinstance(value, dict):
                value = value[part]
            elif type(part) is int and isinstance(value, list) and part >= 0:
                value = value[part]
            else:
                raise ValueError
    except (KeyError, IndexError, ValueError):
        raise LawParseError("invalid_source_location") from None
    if not isinstance(value, str):
        raise LawParseError("source_location_is_not_text")
    return value


def rows_at(value: object, path: SourcePath) -> list[tuple[dict[str, Any], SourcePath]]:
    if isinstance(value, dict) and value:
        return [(value, path)]
    if isinstance(value, list) and all(isinstance(row, dict) and row for row in value):
        return [(row, (*path, i)) for i, row in enumerate(value)]
    raise LawParseError("invalid_rows")


class _UnitBuilder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.spans: list[TextSpan] = []
        self.length = 0

    def add(
        self,
        value: object,
        path: SourcePath,
        hierarchy: tuple[ProvisionLabel, ...],
        depth: int = 0,
    ) -> None:
        if depth > 32:
            raise LawParseError("text_depth_exceeded")
        if isinstance(value, list):
            for i, part in enumerate(value):
                self.add(part, (*path, i), hierarchy, depth + 1)
            return
        if not isinstance(value, str):
            raise LawParseError("invalid_provision_text")
        if self.parts:
            self.parts.append("\n")
            self.length += 1
        start = self.length
        self.parts.append(value)
        self.length += len(value)
        self.spans.append(TextSpan(start, self.length, path, hierarchy))

    def provision(
        self,
        row: dict[str, Any],
        path: SourcePath,
        hierarchy: tuple[ProvisionLabel, ...] = (),
        level: int = 0,
    ) -> None:
        prefixes = ("조문", "항", "호", "목")
        prefix = prefixes[level]
        label = ProvisionLabel(
            ("article", "paragraph", "item", "subitem")[level],
            optional_text(row, prefix + "번호"),
            optional_text(row, prefix + "가지번호"),
            optional_text(row, prefix + "제목"),
        )
        hierarchy = (*hierarchy, label)
        if prefix + "내용" in row:
            self.add(row[prefix + "내용"], (*path, prefix + "내용"), hierarchy)
        for child_prefix in prefixes:
            if child_prefix not in row:
                continue
            if level == 3 or child_prefix != prefixes[level + 1]:
                raise LawParseError("unsupported_provision_hierarchy")
            for child, child_path in rows_at(row[child_prefix], (*path, child_prefix)):
                self.provision(child, child_path, hierarchy, level + 1)


def normalize_law(document: LawDocument) -> NormalizedLaw:
    payload = decode_source(document)
    law = payload.get("법령")
    if not isinstance(law, dict) or not isinstance(law.get("기본정보"), dict):
        raise LawParseError("missing_law")
    basic = law["기본정보"]
    if (
        basic.get("법령ID") != document.law_id
        or law.get("법령키") != document.version_key
        or law_date(basic.get("시행일자")) != document.effective_from
    ):
        raise LawParseError("snapshot_identity_mismatch")
    articles = law.get("조문")
    if not isinstance(articles, dict):
        raise LawParseError("missing_law_sections")
    units: list[TextUnit] = []
    unprocessed: list[UnprocessedSection] = []
    for row, path in rows_at(articles.get("조문단위"), ("법령", "조문", "조문단위")):
        # Earlier accepted snapshots may omit this optional API marker.
        kind = row.get("조문여부", "조문")
        if kind == "전문":
            unprocessed.append(UnprocessedSection(path, "non_operative_context"))
            continue
        if kind != "조문":
            raise LawParseError("unsupported_provision_kind")
        builder = _UnitBuilder()
        builder.provision(row, path)
        units.append(
            TextUnit(
                "main",
                path,
                "".join(builder.parts),
                tuple(builder.spans),
                law_date(row["조문시행일자"]) if row.get("조문시행일자") else None,
            )
        )
    if not units:
        raise LawParseError("missing_main_units")
    supplementary = law.get("부칙")
    if supplementary not in (None, "", {}):
        if not isinstance(supplementary, dict):
            raise LawParseError("invalid_supplementary_section")
        for row, path in rows_at(supplementary.get("부칙단위"), ("법령", "부칙", "부칙단위")):
            if "부칙내용" not in row:
                raise LawParseError("missing_supplementary_text")
            builder = _UnitBuilder()
            builder.add(row["부칙내용"], (*path, "부칙내용"), ())
            units.append(
                TextUnit(
                    "supplementary",
                    path,
                    "".join(builder.parts),
                    tuple(builder.spans),
                    None,
                    law_date(row["부칙공포일자"]) if row.get("부칙공포일자") else None,
                )
            )
    for key in law:
        if key in {"법령키", "기본정보", "조문", "부칙"}:
            continue
        reason: Literal["attachment_not_supported", "non_operative_context", "unknown_section"]
        reason = (
            "attachment_not_supported"
            if key == "별표"
            else "non_operative_context"
            if key in {"개정문", "제개정이유"}
            else "unknown_section"
        )
        unprocessed.append(UnprocessedSection(("법령", key), reason))
    for index, unit in enumerate(units):
        image_spans = [
            span for span in unit.spans if contains_inline_image(unit.text[span.start : span.end])
        ]
        if image_spans:
            units[index] = replace(unit, has_unsupported_image=True)
            unprocessed.extend(
                UnprocessedSection(span.source_path, "inline_image_not_supported")
                for span in image_spans
            )
    return NormalizedLaw(
        document.law_id,
        document.version_key,
        document.source_format,
        hashlib.sha256(document.raw_source).hexdigest(),
        tuple(units),
        tuple(unprocessed),
    )
