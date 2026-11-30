"""JSON-first loading; retry the same reference as XML only for domain schema failure."""

import json
from dataclasses import replace
from datetime import date, datetime
from typing import Any, Literal
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree  # type: ignore[import-untyped]
from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]

from .law_api import LawAPI, LawAPIError
from .law_documents import LawDocument, LawParseError, LoadedLaw, parse_law_json


def xml_value(element: Element, depth: int = 0) -> Any:
    if depth > 32:
        raise LawParseError("xml_depth_exceeded")
    children = list(element)
    if not children and not element.attrib:
        return element.text or ""
    result: dict[str, Any] = dict(element.attrib)
    if children and element.text and element.text.strip():
        raise LawParseError("unsupported_mixed_xml_text")
    if not children and element.text:
        result["#text"] = element.text
    for child in children:
        if child.tail and child.tail.strip():
            raise LawParseError("unsupported_mixed_xml_text")
        if child.tag in element.attrib:
            raise LawParseError("xml_attribute_collision")
        value = xml_value(child, depth + 1)
        if child.tag not in result:
            result[child.tag] = value
        elif isinstance(result[child.tag], list):
            result[child.tag].append(value)
        else:
            result[child.tag] = [result[child.tag], value]
    return result


def decode_law_xml(content: bytes) -> dict[str, Any]:
    """Decode the retained XML into the same field tree used by the JSON API."""
    if len(content) > LawAPI.MAX_BYTES:
        raise LawParseError("source_too_large")
    try:
        root: Element = ElementTree.fromstring(
            content,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except (ParseError, DefusedXmlException, ValueError):
        raise LawParseError("invalid_or_unsafe_xml") from None
    if root.tag != "법령":
        raise LawParseError("missing_law")
    return {"법령": xml_value(root)}


def parse_law_xml(content: bytes, *, collected_at: datetime) -> LawDocument:
    document = parse_law_json(
        json.dumps(decode_law_xml(content), ensure_ascii=False).encode(),
        collected_at=collected_at,
    )
    return replace(document, raw_source=content, source_format="XML")


class LawLoadError(Exception):
    def __init__(
        self,
        stage: str,
        code: str,
        fallback_reason: str | None = None,
        *,
        retry_not_before: datetime | None = None,
    ) -> None:
        self.stage = stage
        self.code = code
        self.fallback_reason = fallback_reason
        self.retry_not_before = retry_not_before
        super().__init__(f"{stage}:{code}")


def load_law(
    client: LawAPI,
    *,
    collected_at: datetime,
    law_id: str | None = None,
    master_id: str | None = None,
    effective_on: date | None = None,
) -> LoadedLaw:
    fallback_reason: str | None = None
    formats: tuple[Literal["JSON", "XML"], ...] = ("JSON", "XML")
    for format in formats:
        try:
            payload = client.get_law(
                law_id=law_id,
                master_id=master_id,
                effective_on=effective_on,
                output=format,
            )
        except LawAPIError as error:
            # Authentication, host-domain checks, delay, and malformed HTTP data are not
            # domain-schema failures. Never bypass them with another format.
            raise LawLoadError(
                f"{format.lower()}_transport",
                error.code,
                fallback_reason,
                retry_not_before=error.retry_not_before,
            ) from None
        try:
            parser = parse_law_json if format == "JSON" else parse_law_xml
            document = parser(payload.content, collected_at=collected_at)
            if law_id is not None and document.law_id != law_id:
                raise LawParseError("law_id_mismatch")
            if effective_on is not None and document.effective_from != effective_on:
                raise LawParseError("effective_date_mismatch")
            return LoadedLaw(document=document, fallback_reason=fallback_reason)
        except LawParseError as error:
            if format == "XML":
                raise LawLoadError("xml_schema", str(error), fallback_reason) from None
            fallback_reason = "json_schema:" + str(error)
    raise AssertionError("unreachable")
