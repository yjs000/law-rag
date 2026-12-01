"""Bounded KNREC page snapshots; guidance is not an approved legal rule.

Only explicit FAQ pages and notice6323 are read. Attachments, scripts, and links
are never executed or followed. HTML text is a projection tied to its raw range.
"""

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector, Request, build_opener

from .http_retry import retry_after_time
from .law_api import NoRedirect

MAX_BYTES = 2 * 1024 * 1024
FAQ_URL = "https://www.knrec.or.kr/biz/faq/faq_list02.do?depth_1=A010000&depth_2=A010100"
NOTICE_URL = "https://www.knrec.or.kr/biz/pds/notice/view.do?no=6323"
PageKind = Literal["housing_faq", "housing_notice"]


class AgencyDocumentError(ValueError):
    def __init__(self, code: str, *, retry_not_before: datetime | None = None) -> None:
        self.code, self.retry_not_before = code, retry_not_before
        super().__init__(code)


@dataclass(frozen=True)
class GuidanceSection:
    title: str
    text: str = field(repr=False)
    reference_day: date | None
    html_start: int
    html_end: int


@dataclass(frozen=True)
class AgencyAttachment:
    label: str
    locator: str = field(repr=False)
    status: Literal["unread"] = "unread"


@dataclass(frozen=True)
class AgencyDocument:
    source_key: str
    source_kind: Literal["agency_guidance", "agency_notice"]
    source_url: str
    title: str
    published_on: date | None
    updated_on: date | None
    notice_number: str | None
    observed_state: Literal["closed", "open", "unknown"]
    correction_observed: bool
    collected_at: datetime
    raw_sha256: str
    sections: tuple[GuidanceSection, ...] = field(repr=False)
    attachments: tuple[AgencyAttachment, ...]
    unreviewed: tuple[str, ...]
    raw_source: bytes = field(repr=False)
    source_format: Literal["HTML"] = "HTML"
    text_projection: Literal["knrec-html-text-v1"] = "knrec-html-text-v1"

    @property
    def version_key(self) -> str:
        return self.raw_sha256


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str | None]
    start: int
    end: int | None = None
    children: list["_Node | str"] = field(default_factory=list)


class _HTML(HTMLParser):
    _VOID = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self.source = source
        self.lines = [0]
        for match in re.finditer("\n", source):
            self.lines.append(match.end())
        self.root = _Node("root", {}, 0, len(source))
        self.stack = [self.root]
        self.nodes: list[_Node] = []
        self.feed(source)
        self.close()

    def _position(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.nodes) >= 20_000 or len(self.stack) >= 128:
            raise AgencyDocumentError("html_structure_limit")
        node = _Node(tag, dict(attrs), self._position())
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        if tag in self._VOID:
            node.end = self._position() + len(self.get_starttag_text() or "")
        else:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in self._VOID:
            self.stack.pop().end = self._position() + len(self.get_starttag_text() or "")

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                self.stack[i].end = self.source.index(">", self._position()) + 1
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def _nodes(node: _Node) -> list[_Node]:
    result = [node]
    for child in node.children:
        if isinstance(child, _Node):
            result.extend(_nodes(child))
    return result


def _class(node: _Node, name: str) -> bool:
    return name in (node.attrs.get("class") or "").split()


def _one(nodes: list[_Node], name: str) -> _Node:
    selected = [n for n in nodes if _class(n, name)]
    if len(selected) != 1 or selected[0].end is None:
        raise AgencyDocumentError("unexpected_agency_structure")
    return selected[0]


def _text(node: _Node) -> str:
    if node.tag in {"script", "style"}:
        return ""
    if node.tag == "br":
        return "\n"
    return "".join(_text(c) if isinstance(c, _Node) else c for c in node.children)


def project_html_fragment(fragment: str) -> tuple[str, bool]:
    """Reproduce a section projection and identify unsupported non-text content."""
    if len(fragment.encode("utf-8")) > MAX_BYTES:
        raise AgencyDocumentError("invalid_agency_size")
    tree = _HTML(fragment)
    unsupported = any(
        n.tag in {"table", "img", "iframe", "object", "video", "audio", "svg", "math", "canvas"}
        for n in tree.nodes
    )
    return _text(tree.root), unsupported


def _day(value: str) -> date:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise AgencyDocumentError("invalid_agency_date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise AgencyDocumentError("invalid_agency_date") from None


def _context(kind: PageKind, page: int, collected_at: datetime) -> tuple[str, str]:
    if collected_at.tzinfo is None or collected_at.utcoffset() is None:
        raise AgencyDocumentError("agency_clock_requires_timezone")
    if type(page) is not int or not 1 <= page <= 4:
        raise AgencyDocumentError("invalid_agency_page")
    if kind == "housing_faq":
        return f"agency_guidance:knrec:housing_faq:{page}", FAQ_URL + f"&page={page}"
    if kind == "housing_notice" and page == 1:
        return "agency_notice:knrec:6323", NOTICE_URL
    raise AgencyDocumentError("invalid_agency_page")


def parse_knrec_page(
    content: bytes, *, kind: PageKind, collected_at: datetime, page: int = 1
) -> AgencyDocument:
    key, url = _context(kind, page, collected_at)
    if not content or len(content) > MAX_BYTES:
        raise AgencyDocumentError("invalid_agency_size")
    try:
        source = content.decode("utf-8")
    except UnicodeError:
        raise AgencyDocumentError("invalid_agency_encoding") from None
    tree = _HTML(source)
    sections: list[GuidanceSection] = []
    attachments: list[AgencyAttachment] = []
    unreviewed = ["not_legal_authority", "current_eligibility_and_amounts", "correction_history"]
    published = None
    number = None
    state: Literal["closed", "open", "unknown"] = "unknown"
    correction = False
    if kind == "housing_faq":
        navigation = _one(tree.nodes, "search_radio_btn")
        selected = [n for n in _nodes(navigation) if n.tag == "li" and _class(n, "on")]
        if len(selected) != 1 or _text(selected[0]).strip() != "주택지원":
            raise AgencyDocumentError("agency_identity_mismatch")
        # The official template nests a paging div inside an identically named wrapper.
        paging = next((n for n in tree.nodes if _class(n, "paging")), None)
        if paging is None or paging.end is None:
            raise AgencyDocumentError("unexpected_agency_structure")
        active = [n for n in _nodes(paging) if n.tag == "li" and _class(n, "on")]
        if len(active) != 1 or _text(active[0]).strip() != str(page):
            raise AgencyDocumentError("agency_identity_mismatch")
        listing = _one(tree.nodes, "faq_list")
        rows = [n for n in listing.children if isinstance(n, _Node) and n.tag == "li"]
        if not 1 <= len(rows) <= 100:
            raise AgencyDocumentError("unexpected_agency_structure")
        title = "주택지원 FAQ"
        for row in rows:
            nodes = _nodes(row)
            if any(n.tag in {"img", "iframe", "object", "video"} for n in nodes):
                unreviewed.append("embedded_media_unread")
            if any(n.tag == "table" for n in nodes):
                unreviewed.append("table_layout_unreviewed")
            question = _one(nodes, "faq_q_left")
            answer = _one(nodes, "faq_a")
            dates = [n for n in _nodes(answer) if _class(n, "faq_date")]
            em = [n for n in _nodes(answer) if n.tag == "em"]
            if len(dates) > 1 or len(em) != 1 or em[0].end is None:
                raise AgencyDocumentError("unexpected_agency_structure")
            day = None
            if dates:
                match = re.fullmatch(r"\s*\(기준일\s*:\s*([^)]*)\)\s*", _text(dates[0]))
                if match is None:
                    raise AgencyDocumentError("invalid_agency_date")
                day = _day(match[1])
            else:
                unreviewed.append("missing_item_reference_day")
            q = next((n for n in _nodes(question) if n.tag == "em"), None)
            if q is None or not _text(q).strip() or not _text(em[0]).strip():
                raise AgencyDocumentError("unexpected_agency_structure")
            sections.append(
                GuidanceSection(_text(q).strip(), _text(em[0]), day, em[0].start, em[0].end)
            )
        unreviewed.extend(["other_faq_pages", "page_publication_and_update_dates"])
    else:
        view = _one(tree.nodes, "notice_view")
        nodes = _nodes(view)
        title = _text(_one(nodes, "notice_view_tit")).strip()
        info = _one(nodes, "notice_view_info")
        days = [
            _text(n).strip()
            for n in info.children
            if isinstance(n, _Node)
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", _text(n).strip())
        ]
        if len(days) != 1 or not title:
            raise AgencyDocumentError("unexpected_agency_structure")
        published = _day(days[0])
        observed = [n for n in nodes if _class(n, "notice_cont")]
        if len(observed) > 1:
            raise AgencyDocumentError("unexpected_agency_structure")
        label = _text(observed[0]).strip() if observed else ""
        state = "closed" if label == "종료" else "open" if label == "접수중" else "unknown"
        body = _one(nodes, "notice_view_txt")
        if any(n.tag in {"img", "iframe", "object", "video"} for n in _nodes(body)):
            unreviewed.append("embedded_media_unread")
        if any(n.tag == "table" for n in _nodes(body)):
            unreviewed.append("table_layout_unreviewed")
        text = _text(body)
        match = re.search(r"[^\n<>]*공고\s*제[0-9]{4}-[0-9]+호", text)
        if match is None:
            raise AgencyDocumentError("missing_notice_number")
        number = match[0].strip()
        assert body.end is not None
        sections.append(GuidanceSection(title, text, None, body.start, body.end))
        correction = "정정" in title or "수정" in title
        files = [n for n in nodes if _class(n, "add_file_btn")]
        for container in files:
            for node in _nodes(container):
                if node.tag == "a":
                    attachments.append(
                        AgencyAttachment(_text(node).strip(), node.attrs.get("href") or "")
                    )
        if attachments:
            unreviewed.append("attachments_unread")
        else:
            unreviewed.append("attachment_metadata_missing")
        unreviewed.extend(["notice_update_date", "application_validity_interval"])
    return AgencyDocument(
        key,
        "agency_guidance" if kind == "housing_faq" else "agency_notice",
        url,
        title,
        published,
        None,
        number,
        state,
        correction,
        collected_at,
        hashlib.sha256(content).hexdigest(),
        tuple(sections),
        tuple(attachments),
        tuple(dict.fromkeys(unreviewed)),
        content,
    )


def load_knrec_page(
    *,
    kind: PageKind,
    collected_at: datetime,
    page: int = 1,
    timeout_seconds: float = 15,
    opener: OpenerDirector | None = None,
) -> AgencyDocument:
    _, url = _context(kind, page, collected_at)
    if (
        type(timeout_seconds) not in {int, float}
        or not math.isfinite(timeout_seconds)
        or not 0 < timeout_seconds <= 30
    ):
        raise AgencyDocumentError("invalid_agency_timeout")
    try:
        with (opener or build_opener(NoRedirect())).open(
            Request(url, headers={"User-Agent": "law-rag-source-review/1"}), timeout=timeout_seconds
        ) as response:
            content = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        try:
            retry = retry_after_time(error.headers.get("Retry-After"), datetime.now(UTC))
            code = "agency_rate_limited" if error.code == 429 else "agency_unavailable"
        finally:
            error.close()
        raise AgencyDocumentError(code, retry_not_before=retry) from None
    except TimeoutError:
        raise AgencyDocumentError("agency_timeout") from None
    except URLError as error:
        code = "agency_timeout" if isinstance(error.reason, TimeoutError) else "agency_unavailable"
        raise AgencyDocumentError(code) from None
    except OSError:
        raise AgencyDocumentError("agency_unavailable") from None
    return parse_knrec_page(content, kind=kind, collected_at=collected_at, page=page)
