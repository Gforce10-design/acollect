"""페이지→글 부품: 허용 입력은 HTML·일반 글·PDF 셋뿐이며 로컬 변환기만 사용한다(네트워크 호출 금지).

HTML 부품은 본문(markdown)과 도구가 덧붙이는 글(appendix)을 따로 돌려준다. 둘은 판정이 끝난 뒤 잇는다(verdict.with_appendix).
"""
from __future__ import annotations

import html as htmllib
import os
import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, NamedTuple

from . import Unavailable, register

if TYPE_CHECKING:
    from .. import verdict as _verdict

SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe"}
BLOCK = {"p", "div", "section", "article", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6",
         "table", "ul", "ol", "dl", "dt", "dd", "pre", "blockquote"}


def _written_as_markdown(rows: list[tuple[str, str]]) -> str:
    """(도구가 붙인 표시, 화면의 글) 줄들을 글로 쓴다. 화면의 글은 줄마다 escape를 거치고, 표시만 마크다운으로 남는다."""
    from .. import verdict as _verdict
    out = "\n".join(f"{mark} {_verdict.escape(line)}".strip() if mark else _verdict.escape(line) for mark, line in rows)
    seen = _verdict.seen_text(out)
    if seen is not None and _verdict._letters(seen) != _verdict._letters("".join(line for _, line in rows)):
        # 줄마다는 괜찮아도 이어진 줄이 함께 링크나 표가 되는 화면이다. 모든 줄을 이스케이프한다
        out = "\n".join(f"{mark} {_verdict.escape_all(line)}".strip() if mark else _verdict.escape_all(line) for mark, line in rows)
    return out


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[list[str]] = [["", ""]]  # [도구가 붙인 제목·목록 표시, 화면의 글]. 표시는 글과 다른 칸에 둔다
        self.skip, self.title, self._in_title = 0, "", False

    def new_line(self, mark: str = "") -> None:
        self.lines.append([mark, ""])

    def rows(self) -> list[tuple[str, str]]:
        """빈칸을 정리한 줄들. 빈 줄은 잇달아 하나까지만 남긴다."""
        rows: list[tuple[str, str]] = []
        for mark, text in self.lines:
            text = re.sub(r"[ \t]+", " ", text).lstrip(" ")
            if mark or text or (rows and rows[-1] != ("", "")):
                rows.append((mark, text))
        while rows and not rows[-1][0] and not rows[-1][1].strip():
            rows.pop()
        while rows and not rows[0][0] and not rows[0][1].strip():
            rows.pop(0)
        return rows

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6") and not self.skip:
            self.new_line()
            self.new_line("#" * int(tag[1]))
        elif tag == "li" and not self.skip:
            self.new_line("-")
        elif tag in BLOCK and not self.skip:
            self.new_line()

    def handle_endtag(self, tag):
        if tag in SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in BLOCK and not self.skip:
            self.new_line()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            first, *rest = data.split("\n")
            self.lines[-1][1] += first
            self.lines += [["", line] for line in rest]


def _decode(body: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "cp949", "latin-1"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def _extract_html_title(text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip()


_STREAM_TEMPLATE_HINT_RE = re.compile(r"""<template\b[^>]*\bid\s*=\s*["']B:""", re.I)
_STREAM_CHUNK_HINT_RE = re.compile(r"""\bid\s*=\s*["']S:""", re.I)


def _is_ancestor(ancestor, node) -> bool:
    cur = node.getparent()
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.getparent()
    return False


def _detach_preserve_tail(el) -> None:
    parent = el.getparent()
    if parent is None:
        return
    tail = el.tail
    if tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
        el.tail = None
    parent.remove(el)


def join_streamed_html(html_text: str) -> str:
    """React/Next.js 스트리밍 HTML의 숨김 조각(div#S:<id>)을 대응 자리(template#B:<id>)로 옮겨 조립한다.

    조각과 자리가 모두 없는 일반 HTML은 원본 문자열을 그대로 돌려준다.
    파싱·조립에 실패해도 원본 HTML로 안전하게 되돌린다.
    """
    if not html_text or not (_STREAM_TEMPLATE_HINT_RE.search(html_text) and _STREAM_CHUNK_HINT_RE.search(html_text)):
        return html_text
    from lxml import etree, html as lxml_html
    try:
        root = lxml_html.document_fromstring(
            html_text.encode("utf-8", "ignore"),
            parser=lxml_html.HTMLParser(encoding="utf-8", huge_tree=True),
        )
        chunks: dict[str, object] = {}
        for el in root.iter("div"):
            if el.get("hidden") is None:
                continue
            raw_id = el.get("id") or ""
            if raw_id.startswith("S:") and len(raw_id) > 2:
                cid = raw_id[2:]
                chunks.setdefault(cid, el)
        if not chunks:
            return html_text
        moved_any = False
        for _ in range(len(chunks) + 1):
            changed = False
            for tmpl in list(root.iter("template")):
                tid = tmpl.get("id") or ""
                if not tid.startswith("B:") or len(tid) <= 2:
                    continue
                cid = tid[2:]
                chunk = chunks.get(cid)
                if chunk is None or chunk is tmpl or _is_ancestor(chunk, tmpl):
                    continue
                parent = tmpl.getparent()
                if parent is None:
                    continue
                tmpl_tail = tmpl.tail
                _detach_preserve_tail(chunk)
                chunk.attrib.pop("hidden", None)
                idx = parent.index(tmpl)
                parent.insert(idx, chunk)
                parent.remove(tmpl)
                chunk.tail = tmpl_tail
                del chunks[cid]
                changed = True
                moved_any = True
            if not changed:
                break
        if not moved_any:
            return html_text
        return lxml_html.tostring(root, encoding="unicode", method="html")
    except (etree.LxmlError, ValueError, TypeError):
        return html_text


_NOT_SHOWN = frozenset({"script", "style", "noscript", "svg"})
_RUNS_ON = frozenset({"a", "abbr", "b", "cite", "code", "em", "font", "i", "mark", "s", "small", "span", "strong", "sub", "sup", "u"}) | {"bdi", "bdo", "big", "data", "del", "dfn", "ins", "kbd", "nobr", "q", "rp", "rt", "ruby", "samp", "strike", "time", "tt", "var", "wbr"}


_BODY_AREA = frozenset({"article", "main"})  # 본문 구역으로 보는 상자. role="main"도 같다
_NOT_BODY = frozenset({"nav", "footer", "form", "button", "select"})  # 본문 구역 안에 있어도 본문으로 세지 않는 상자
_NOT_BODY_ROLES = frozenset({"navigation", "contentinfo", "banner", "search"})


def screen_lines(html_text: str) -> list[str]:
    """받은 화면의 글을 순서대로, 글이 끊기는 자리마다 나눈 줄들. 끝난 글과 견줄 원본이다(verdict.shown_gap).

    변환기에 넘기는 글 전부다: 메뉴, 머리말, 꼬리말, 숨긴 상자, 문서 제목까지 든다(스크립트, 스타일, 그림 코드, 주석만 뺀다).
    글자 사이에 끼는 태그(굵게, 기울임, 링크 따위)가 아닌 태그의 앞뒤에서 줄을 나눈다. 한 문단 안의 글자와 굵은 글은 한 줄이다.
    읽지 못하면 빈 목록이다.
    """
    return [line for line, _ in screen_marked(html_text)]


def _screen(html_text: str) -> dict:
    """추출 결과에 싣는 원본 화면: 견줄 줄 전부(source)와 그 가운데 본문 구역 안의 줄(in_body)."""
    marked = screen_marked(html_text)
    return {"source": [line for line, _ in marked], "in_body": [line for line, inside in marked if inside]}


def screen_marked(html_text: str) -> list[tuple[str, bool]]:
    """screen_lines의 줄마다 「본문 구역 안인가」를 붙인 것. 줄 자체는 screen_lines와 글자까지 같다.

    본문 구역은 article, main, role="main" 상자의 안이고, 그 안의 메뉴·꼬리말·입력 상자는 뺀다. 곁글(aside)은 빼지 않는다:
    본문 사이의 상자글이 여기 들기 때문이다. 화면에 그런 상자가 하나도 없으면 모든 줄이 「밖」이다.
    한 줄의 글자 가운데 하나라도 본문 구역 안에서 나왔으면 그 줄은 안이다.
    """
    from lxml import etree, html as lxml_html
    try:
        root = lxml_html.document_fromstring(
            join_streamed_html(html_text).encode("utf-8", "ignore"),
            parser=lxml_html.HTMLParser(encoding="utf-8", remove_comments=True, remove_pis=True, huge_tree=True))
    except (etree.LxmlError, ValueError):
        return []
    parts: list[tuple[str, bool]] = []
    unseen = area = outside = 0

    def kind(el) -> tuple[bool, bool]:
        role = (el.get("role") or "").strip().lower()
        return el.tag in _BODY_AREA or role == "main", el.tag in _NOT_BODY or role in _NOT_BODY_ROLES

    for event, el in etree.iterwalk(root, events=("start", "end")):
        if not isinstance(el.tag, str):
            continue
        skip = el.tag in _NOT_SHOWN
        gap = "" if el.tag in _RUNS_ON else "\n"
        is_area, is_out = kind(el)
        if event == "start":
            unseen += skip
            if not unseen:
                parts.append((gap, False))
            area += is_area
            outside += is_out
            if not unseen:
                parts.append((el.text or "", bool(area) and not outside))
            continue
        area -= is_area
        outside -= is_out
        if not unseen:
            parts.append((gap, False))
        unseen -= skip
        if not unseen:
            parts.append((el.tail or "", bool(area) and not outside))
    lines: list[tuple[str, bool]] = []
    text, inside = [], False
    for piece, mark in parts + [("\n", False)]:
        chunks = piece.split("\n")
        for n, chunk in enumerate(chunks):
            if n:  # 줄이 끝났다
                line = "".join(text)
                if line.strip():
                    lines.append((line, inside))
                text, inside = [], False
            if chunk:
                text.append(chunk)
                inside = inside or (mark and bool(chunk.strip()))
    return lines


def _restored(md: str, html_text: str) -> tuple[str, list[str]]:
    """원본 화면에서 한 줄로 보이던 글이 마크다운 문법으로 읽혀 사라졌으면 되살린다. 세 추출기가 함께 쓴다(verdict.restore_shown 하나)."""
    from .. import verdict as _verdict
    root = _visible_root(html_text)
    if root is None:
        return md, []
    return _verdict.restore_shown(md, _node_text(root, keep_lines=True).splitlines())


@register("extract", "html_text")
def extract_html_text(body: bytes, url: str, content_type: str) -> dict:
    text = _decode(body, content_type)
    if "html" not in (content_type or "html").lower():
        return {"title": "", "markdown": text}
    text = join_streamed_html(text)
    p = _Text()
    p.feed(text)
    rows = p.rows()
    md, _ = _restored(_written_as_markdown(rows), text)  # 줄마다 escape를 거쳤으므로 되살릴 것이 없어야 한다. 같은 확인을 지나게 할 뿐이다
    inserted = [line for _, line in rows if line.strip()]  # 화면의 글은 모두 escape로 넣은 것이다
    return {"title": htmllib.unescape(p.title.strip()), "markdown": md, "appendix": _appendix(text, md, inserted), "inserted": inserted, **_screen(text)}


@register("extract", "markdownify")
def extract_markdownify(body: bytes, url: str, content_type: str) -> dict:
    """표가 많은 HTML 전용 로컬 변환기(markdownify 직접 호출, 네트워크 없음)."""
    try:
        from markdownify import markdownify as to_md
    except ImportError:
        raise Unavailable("markdownify 미설치") from None
    text = join_streamed_html(_decode(body, content_type))
    # script/style/noscript/svg 제거 후 변환
    cleaned = re.sub(r"<(script|style|noscript|svg)\b[^>]*>.*?</\1>", "", text, flags=re.I | re.S)
    # 문단이나 상자를 감싼 링크는 앞뒤 글과 다른 줄이다(변환기가 한 줄로 붙인다)
    cleaned = re.sub(r"(<a\b[^>]*>\s*<(?:p|div|section|article|blockquote|table|ul|ol|h[1-6])\b)", r"<br>\1", cleaned, flags=re.I)
    cleaned = re.sub(r"(</(?:p|div|section|article|blockquote|table|ul|ol|h[1-6])\s*>\s*</a\s*>)", r"\1<br>", cleaned, flags=re.I)
    try:
        md = to_md(cleaned, heading_style="ATX")
    except Exception as e:
        raise Unavailable(f"markdownify: {type(e).__name__}") from None
    md = re.sub(r"\n{3,}", "\n\n", (md or "").strip())
    if not md:
        raise Unavailable("markdownify: 빈 결과")
    md, inserted = _restored(md, text)  # 본문은 변환기가 쓴 마크다운이다. 도구가 넣은 글자는 되살린 줄과 덧붙인 글뿐이다
    # 이 변환기는 화면을 통째로 바꾼다. 그래서 원본의 줄이 하나라도 빠지면 어긋난 것이다(whole). 견줄 원본은 변환기에 넘긴 글 전부다
    return {"title": _extract_html_title(text), "markdown": md, "appendix": _appendix(text, md, inserted), "inserted": inserted, **_screen(text), "whole": True}


_REF_CONTAINER_CLASSES = frozenset({"ref-list", "references", "bibliography"})


_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_INLINE = frozenset({"a", "abbr", "b", "cite", "code", "em", "font", "i", "mark", "s", "small", "span", "strong", "sub", "sup", "u"})


def _node_text(node, keep_lines: bool = False) -> str:
    """보이는 글만 잇는다. 줄바꿈이나 상자처럼 글을 끊는 태그 자리에는 빈칸을 넣는다. keep_lines면 줄이 나뉜 자리를 남긴다."""
    from lxml import etree
    parts: list[str] = []
    unseen = 0  # 겹친 깊이가 깊어도 되도록 재귀 없이 걷는다
    for event, el in etree.iterwalk(node, events=("start", "end", "comment", "pi")):
        skip = not isinstance(el.tag, str) or el.tag in SKIP
        gap = "" if skip or el.tag in _INLINE else "\n" if keep_lines and el.tag in BLOCK else " "
        if event == "start":
            unseen += skip
            if not unseen:
                parts.append(gap + (" " if (el.text or "").strip() == "↵" else el.text or ""))  # 이 글자뿐인 것은 본문으로 돌아가는 단추다
            continue
        if event == "end":
            if not unseen:
                parts.append(gap)
            unseen -= skip
        if not unseen and el is not node:
            parts.append(el.tail or "")
    text = "".join(parts)
    return _tidy_lines(text) if keep_lines else re.sub(r"\s+", " ", text).strip()


def _tidy_lines(text: str) -> str:
    return "\n".join(line for line in (re.sub(r"\s+", " ", raw).strip() for raw in text.splitlines()) if line)


_UNSEEN_TAGS = frozenset({"head", "script", "style", "noscript", "template", "svg", "iframe"})
_UNSEEN_STYLE_RE = re.compile(r"(?i)(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b")


def _visible_root(html_text: str):
    """화면에 보이는 것만 남긴 문서. 주석, 스크립트, 숨긴 상자는 뺀다. 읽지 못하면 None."""
    from lxml import etree, html as lxml_html
    html_text = join_streamed_html(html_text)
    try:
        root = lxml_html.document_fromstring(
            html_text.encode("utf-8", "ignore"),
            parser=lxml_html.HTMLParser(encoding="utf-8", remove_comments=True, remove_pis=True, huge_tree=True))
    except (etree.LxmlError, ValueError):
        return None
    unseen = [el for el in root.iter() if el is not root and (
        not isinstance(el.tag, str) or el.tag in _UNSEEN_TAGS or el.get("hidden") is not None
        or _UNSEEN_STYLE_RE.search(el.get("style") or ""))]
    for el in unseen:
        if el.getparent() is not None:
            el.drop_tree()
    return root


def html_references(html_text: str) -> tuple[bool, list[str]]:
    """화면에 보이는 참고문헌 구역이 있는가, 그 항목은 무엇인가. 원본 검사와 추출이 함께 쓴다."""
    from ..verdict import is_reference_heading
    root = _visible_root(html_text)
    if root is None:
        return False, []
    has_section = any((
        "ref-list" in (el.get("class") or "").lower().split()
        or (el.get("id") or "").lower().startswith("ref-list")
        or (el.tag in _HEADINGS and is_reference_heading(_node_text(el)))) and not _in_menu(el)
        for el in root.iter())
    items = [text for text, _ in _shown_references(root)]
    return has_section or bool(items), items


def _in_menu(el) -> bool:
    """메뉴 안인가. 메뉴의 「References」는 기사의 참고문헌이 아니다."""
    return any(a.tag == "nav" or a.get("role") == "navigation" for a in (el, *el.iterancestors()))


def _is_reference_box(el) -> bool:
    if el.tag in _HEADINGS or el.tag in ("html", "body", "article", "main"):
        return False
    elem_id = (el.get("id") or "").lower()
    return bool(set((el.get("class") or "").lower().split()) & _REF_CONTAINER_CLASSES) or elem_id.startswith("ref-list") or elem_id == "references"


_LOOKS_CITED_RE = re.compile(r"(?i)\b(?:1[89]|20)\d\d|\bdoi\b|https?://")
_WEB_LINK_RE = re.compile(r"(?i)(?:https?:)?//")
_PAGE_LINK_RE = re.compile(r"(?i)(?!#|javascript:|mailto:|tel:)\S")
_BUTTON_TEXT_RE = re.compile(
    r"(?i)(?:download|export|share|copy|cite this|cited by|view|show|see (?:all|more)|print|e-?mail|next|prev(?:ious)?|back to|top of|subscribe|sign (?:in|up)|log ?in|"
    r"follow|permissions|rights|advertis\w*|내려받기|다운로드|공유|인쇄|복사|더 ?보기|다음|이전|로그인|구독|목록|맨 ?위)(?!\w)")


def _is_loose_reference(text: str, plain: str, links: list[str], beside_list: bool) -> bool:
    """목록 밖의 한 줄이 참고문헌 항목인가. 글에 적힌 연도나 주소와 링크가 가리키는 주소를 같이 본다."""
    if not re.search(r"[^\W\d_]", text):
        return False
    has_plain = bool(re.search(r"[^\W\d_]", plain))
    linked = not _BUTTON_TEXT_RE.match(text.strip()) and any((_PAGE_LINK_RE if has_plain else _WEB_LINK_RE).match(href) for href in links)
    if beside_list:
        return "©" not in text and (linked or bool(_LOOKS_CITED_RE.search(text)))
    return linked or has_plain or bool(re.search(r"\d", text))


_OWN_BUTTON_RE = re.compile(r"(?i)(?:download|export|copy|view|show)\b.{0,20}\b(?:references?|citations?|bibliography)\b.{0,10}$|참고\s*문헌.{0,6}(?:내려받기|다운로드|복사|더 ?보기)$")


def _shown_references(root) -> list[tuple[str, list]]:
    """보이는 참고문헌 항목 전부와, 그 글이 확실한 목록 항목으로 나온 요소들(없으면 빈 목록). 판정과 덧붙이기가 이 목록 하나를 쓴다.

    참고문헌 상자마다, 참고문헌 제목마다 다음 형제들에서 다른 제목이 나오기 전까지 모은다.
    바깥쪽 목록 항목 하나, 또는 목록 밖의 글 한 줄이 한 건이다. 「Download references」 같은 단추는 항목이 아니다.
    목록이 있는 구역에서 목록 밖의 줄은 연도나 주소(링크가 가리키는 주소 포함)가 있을 때만 항목으로 센다(공유 단추, 저작권 줄을 빼려고).
    메뉴 안은 보지 않는다. 그 밖의 본문이 아닌 곳에 있는 것은 여기서 가르지 않는다. 덧붙일 때 본문 구역(BodyArea)으로 가른다.
    확실한 것은 목록 항목뿐이다. 제목으로 찾은 구역에서는 그 목록 앞에 항목이 아닌 글이나 메뉴가 끼면(참고문헌 내려받기 단추는 괜찮다) 확실하지 않다(관련 기사 목록일 수 있다).
    """
    from lxml import etree
    from ..verdict import is_item_line, is_reference_heading

    def collect(nodes, boxed: bool, first: str = "") -> list[tuple[str, object]]:
        rows: list[tuple] = [("line", [first, first, []])]  # 줄은 [글 전체, 링크 밖의 글, 걸린 링크 주소들]
        open_links: list[str] = []

        def new_line() -> None:
            rows.append(("line", ["", "", list(open_links)]))

        def add(text) -> None:
            if rows[-1][0] != "line":
                new_line()
            line = rows[-1][1]
            line[0] += text or ""
            line[1] += "" if open_links else text or ""

        def result() -> list[tuple[str, object]]:
            beside_list = any(kind == "item" for kind, _ in rows)
            found, sure = [], True
            for kind, row in rows:
                if kind == "item":
                    text, item = row
                    if re.search(r"[^\W\d_]", "".join(filter(is_item_line, text.splitlines()))):
                        found.append((text, item if boxed or sure else None))
                elif kind == "menu":
                    sure = False
                elif not is_item_line(" ".join(row[0].split())):
                    continue
                elif _is_loose_reference(*row, beside_list):
                    found.append((_tidy_lines(row[0]), None))
                elif re.search(r"\w", row[0]) and not _OWN_BUTTON_RE.match(row[0].strip()):
                    sure = False
            return found

        for node in nodes:
            unseen = 0
            for event, el in etree.iterwalk(node, events=("start", "end")):
                heading, item, menu = el.tag in _HEADINGS, el.tag == "li", el.tag in SKIP
                if event == "start":
                    if not unseen and heading and not is_reference_heading(_node_text(el)):
                        return result()
                    if not unseen and (item or menu):
                        rows.append(("item", (_node_text(el, keep_lines=True), el)) if item else ("menu", ""))
                    unseen += heading or item or menu
                    if unseen:
                        continue
                    if el.tag in BLOCK:
                        new_line()
                    if el.tag == "a":
                        open_links.append((el.get("href") or "").strip())
                        rows[-1][1][2].append(open_links[-1]) if rows[-1][0] == "line" else new_line()
                    add((" " if el.tag in ("td", "th") else "") + (el.text or ""))
                    continue
                if not unseen and el.tag in BLOCK:
                    new_line()
                if not unseen and el.tag == "a":
                    open_links.pop()
                unseen -= heading or item or menu
                if not unseen and el is not node:
                    add(el.tail)
            add(node.tail)
        return result()

    found: dict[str, list] = {}
    for el in root.iter():
        section = []
        if _is_reference_box(el) and not _in_menu(el):
            section = collect([el], True)
        elif el.tag in _HEADINGS and is_reference_heading(_node_text(el)) and not _in_menu(el):
            el = _climb_title_box(el)
            section = collect(el.itersiblings(), False, el.tail or "")
        for text, item in section:
            found.setdefault(text, []).extend([] if item is None else [item])
    return list(found.items())


def _climb_title_box(el):
    """제목만 담은 상자 안에 있으면 그 상자를 돌려준다."""
    while el.getnext() is None and not (el.tail or "").strip() and el.getparent() is not None and el.getparent().tag in ("header", "hgroup", "div"):
        el = el.getparent()
    return el


def _extract_html_references(html_text: str) -> list[str]:
    """추출한 글 뒤에 덧붙일 만큼 확실한 목록 항목만."""
    return [" ".join(item.split()) for item in _listed_references(html_text)]


def _listed_references(html_text: str, body: str | None = None) -> list[str]:
    """확실한 목록 항목. body를 주면 그 본문의 구역 안에 있는 것만."""
    root = _visible_root(html_text)
    listed = [] if root is None else [(text, items) for text, items in _shown_references(root) if items]
    if not listed or body is None:
        return [text for text, _ in listed]
    area = body_area(root, body)
    if area.inside is None or not area.known:  # 본문 상자를 정하지 못했거나, 분석기가 없어 본문에 무엇이 남았는지 모른다. 참고문헌은 덧붙이지 않는다. 남지 않은 것은 판정이 일부로 알린다
        return []
    return [text for text, items in listed if any(area.holds(item) for item in items)]


_PAGE_PARTS = SKIP - {"form"}  # 화면 전체를 form으로 감싸는 사이트가 있어 form 안의 글과 설명은 본다
_CAPTION_SKIP_ANCESTORS = _PAGE_PARTS | {"aside"}
_PAGE_PART_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary"})
_CAPTION_TAGS = frozenset({"figcaption", "caption"})
_CAPTION_CLASSES = frozenset({"fig-caption", "table-caption"})


def _is_caption_element(el) -> bool:
    if not isinstance(el.tag, str):
        return False
    return el.tag in _CAPTION_TAGS or bool(_CAPTION_CLASSES & set((el.get("class") or "").lower().split()))


_BOX_SHARE = 0.9
_BOX_MIN_LETTERS = 40


def _paragraphs(root) -> list[tuple[object, str, int, int]]:
    """화면의 글 문단들: 문단을 담은 요소, 글, 글자 수, 문서 순서(문단이 끝날 때까지 나온 마지막 요소의 번호). 문단은 글을 끊는 태그 사이에 이어진 글이다(<p>가 없는 화면도 있다).

    그림·표 설명과 메뉴·머리말·꼬리말은 본문 문단으로 세지 않는다.
    """
    from lxml import etree
    from .. import verdict as _verdict
    found: list[tuple[object, str, int, int]] = []
    parts: list[str] = []
    owners = [root]
    unseen = 0
    at = -1  # root.iter()로 센 요소 번호

    def close() -> None:
        text = "".join(parts)
        parts.clear()
        size = len(_verdict._letters(text))
        if size >= _BOX_MIN_LETTERS:
            found.append((owners[-1], text, size, at))

    for event, el in etree.iterwalk(root, events=("start", "end")):
        skip = el.tag in _PAGE_PARTS or _is_caption_element(el)
        breaks = skip or el.tag not in _INLINE
        if event == "start":
            if breaks and not unseen:
                close()
            at += 1
            unseen += skip
            if breaks and el is not root:
                owners.append(el)
            if not unseen:
                parts.append(el.text or "")
            continue
        if breaks and not unseen:
            close()
        if breaks and el is not root:
            owners.pop()
        unseen -= skip
        if not unseen and el is not root:
            parts.append(el.tail or "")
    close()
    return found


def body_box(root, body: str) -> tuple[object, int]:
    """본문 상자와 마지막 본문 문단의 문서 순서.

    본문 상자: 추출한 본문에 실제로 들어간 원본 문단 글자의 90% 이상을 담는 가장 작은 요소. 그 위에 article이 있으면 가장 가까운 article.

    본문에 들어간 문단을 하나도 찾지 못하면 (None, -1)이다.
    """
    from .. import verdict as _verdict
    seen = _verdict.SeenText(body)
    inside: dict = {}
    total, last = 0, -1
    for owner, text, size, at in _paragraphs(root):
        if not seen.has(text, whole_words=False):
            continue
        total += size
        last = max(last, at)
        # 안에 다른 상자도 설명도 없는 요소는 문단 그 자체이지 상자가 아니다
        if owner.getparent() is not None and not any(
                (c.tag in BLOCK and c.tag != "br") or _is_caption_element(c) for c in owner.iterdescendants()):
            owner = owner.getparent()
        while owner is not None:
            inside[owner] = inside.get(owner, 0) + size
            owner = owner.getparent()
    if not total:
        return None, -1
    box = max((el for el, n in inside.items() if n >= _BOX_SHARE * total),
              key=lambda el: sum(1 for _ in el.iterancestors()))
    return (box if box.tag == "article" else next(box.iterancestors("article"), box)), last


class BodyArea(NamedTuple):
    """본문 구역. 그림·표 설명과 참고문헌이 모두 이것 하나로 「본문의 것인가」를 정한다."""
    inside: frozenset | None  # 본문 상자와 그 안의 요소들. 상자를 정하지 못했으면 None
    last: int  # 마지막 본문 문단의 문서 순서
    known: bool  # 분석기가 있어 본문에 무엇이 남았는지 아는가

    @staticmethod
    def skipped(el) -> bool:
        """추출기가 본문에서 건너뛰는 메뉴·머리말·꼬리말·곁글 안인가."""
        return any(a.tag in _CAPTION_SKIP_ANCESTORS or a.get("role") in _PAGE_PART_ROLES for a in el.iterancestors())

    def holds(self, el) -> bool:
        """덧붙여도 되는 자리인가. 상자를 정하지 못했으면 아니다. 분석기가 없을 때의 그림·표 설명만 건너뛰는 곳 밖이면 받는다(참고문헌은 받지 않는다)."""
        return not self.skipped(el) and (not self.known if self.inside is None else el in self.inside)


def body_area(root, body: str) -> BodyArea:
    from .. import verdict as _verdict
    box, last = body_box(root, body)
    return BodyArea(None if box is None else frozenset(box.iter()), last, _verdict.SeenText(body).known)


def shown_captions(html_text: str, body: str) -> _verdict.Captions:
    """화면에 보이는 그림·표 설명을 중복 없이 한 줄씩 나눈다. 추출과 판정이 이 결과 하나를 쓴다.

    본문의 설명은 본문 상자 안에 있고 문서 순서로 마지막 본문 문단보다 앞에 있는 것이다.
    body는 추출한 본문만이다(덧붙인 글을 넣지 않는다). 메뉴·머리말·꼬리말·곁글 안의 것은 본문의 설명으로 보지 않는다.
    """
    from .. import verdict as _verdict
    root = _visible_root(html_text) if "caption" in html_text.lower() else None
    if root is None:
        return _verdict.NO_CAPTIONS
    area = body_area(root, body)
    ours: dict[str, str] = {}
    left: dict[str, str] = {}
    for at, el in enumerate(root.iter()):
        if not _is_caption_element(el) or any(_is_caption_element(a) for a in el.iterancestors()):
            continue
        text = " ".join(_node_text(el).split())
        key = _verdict._letters(text).lower()
        if key:
            (ours if (area.holds(el) and at <= area.last) or (area.inside is None and not area.skipped(el)) else left).setdefault(key, text)
    return _verdict.Captions(list(ours.values()), [text for key, text in left.items() if key not in ours], area.inside is not None)


def _captions_appendix(html_text: str, body: str, into: list[str] | None = None) -> str:
    """본문에 없는 본문의 그림·표 설명으로 만든 덧붙일 글. 없거나 본문 상자를 정할 수 없으면 빈 글."""
    from .. import verdict as _verdict
    captions = shown_captions(html_text, body)
    # 분석기가 없으면 본문 상자를 정할 수 없고 남았는지도 모른다. 아는 설명을 모두 덧붙인다
    lost = _verdict.lost_captions(body, captions.ours) if captions.boxed or not _verdict.SeenText(body).known else []
    if lost and into is not None:
        into.append(_verdict.CAPTIONS_HEADING.strip("#\n "))  # 제목도 도구가 넣은 글자다
    return _verdict.CAPTIONS_HEADING + "\n".join(f"- {_verdict.put(c, into, body)}" for c in lost) if lost else ""


def _references_appendix(html_text: str, body: str, into: list[str] | None = None) -> str:
    """본문 구역 안에 있는데 본문에 글자 그대로 남지 않은 확실한 참고문헌 항목으로 만든 덧붙일 글. 없으면 빈 글."""
    from .. import verdict as _verdict
    refs = _listed_references(html_text, body)
    added = [" ".join(filter(_verdict.is_item_line, ref.splitlines())) for ref, kept in zip(refs, _verdict.kept_references(body, refs)) if not kept]
    if added and into is not None:
        into.append(_verdict.REFERENCES_HEADING.strip("#\n "))
    return _verdict.REFERENCES_HEADING + "\n".join(f"- {_verdict.put(ref, into, body)}" for ref in added) if added else ""


def _appendix(html_text: str, body: str, into: list[str] | None = None) -> str:
    """HTML을 글로 바꾸는 세 추출기가 함께 쓴다. 덧붙인 글자는 into에 넣은 순서대로 적힌다."""
    return _captions_appendix(html_text, body, into) + _references_appendix(html_text, body, into)


@register("extract", "trafilatura")
def extract_trafilatura(body: bytes, url: str, content_type: str) -> dict:
    """이미 받은 HTML 문자열만 trafilatura에 넘긴다(스스로 네트워크 요청하지 않음)."""
    try:
        import trafilatura
    except ImportError:
        raise Unavailable("trafilatura 미설치") from None
    text = join_streamed_html(_decode(body, content_type))
    md = trafilatura.extract(text, url=url, output_format="markdown", include_tables=True,
                             include_links=True, favor_recall=True)
    if not md:
        raise Unavailable("trafilatura: 본문을 찾지 못함")
    md, inserted = _restored(md, text)
    appendix = _appendix(text, md, inserted)
    meta = trafilatura.extract_metadata(text, default_url=url)
    return {"title": (meta.title if meta and meta.title else ""), "markdown": md, "appendix": appendix, "inserted": inserted, **_screen(text)}


@register("extract", "pdftotext")
def extract_pdftotext(body: bytes, url: str, content_type: str) -> dict:
    """PDF 글자화 전용: 로컬 poppler pdftotext(표준 입력→표준 출력, 네트워크 없음)."""
    import shutil
    import subprocess
    exe = shutil.which("pdftotext") or ("/opt/homebrew/bin/pdftotext" if os.path.exists("/opt/homebrew/bin/pdftotext") else None)
    if not exe:
        raise Unavailable("pdftotext 없음")
    if body[:5] != b"%PDF-":
        raise Unavailable("pdftotext: PDF 아님")
    try:
        r = subprocess.run([exe, "-enc", "UTF-8", "-q", "-", "-"], input=body, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unavailable(f"pdftotext: {type(e).__name__}") from None
    md = re.sub(r"\n{3,}", "\n\n", r.stdout.decode("utf-8", "replace").replace("\f", "\n\n")).strip()
    if r.returncode != 0 or not md:
        raise Unavailable(f"pdftotext: 종료 {r.returncode}")
    return {"title": "", "markdown": md}
