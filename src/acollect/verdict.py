"""단일 결과 판정기.

read · crawl · CLI · MCP · 보관이 모두 같은 말을 쓴다. 「다 읽었다」고 말하는 상태는 없다:
  - 다른 곳 찾음(받은 화면 기준): 받은 원본 화면과 내보낸 글을 견주어 다른 곳을 찾음 (CLI rc=0)
  - 확인된 차이 없음(받은 화면 기준, 다 읽었다는 보증 아님): 견주었고 못 찾음 (CLI rc=0)
  - 미확인: 견주지 못했거나 본문으로 볼 근거가 부족함 (CLI rc=0)
  - 일부: 잘림·미리보기·목차만·짧은 본문·iframe 일부. 받은 것이 공개된 일부뿐 (CLI rc=0)
  - 결과 n건: 찾기처럼 견줄 원본 화면이 없는 종류 (CLI rc=0)
  - 차단: 401·402·403·429·로그인·동의·봇 차단 (즉시 중단, CLI rc=4)
  - 원천 오류: 404·410·5xx·긴 404 안내·도메인 주차 (CLI rc=4)
  - 도구 오류: 빈 본문(폭 없는 문자만 포함)·변환 실패·네트워크/TLS 오류 (CLI rc=4)
"""
from __future__ import annotations

import bisect
import dataclasses
import functools
import heapq
import itertools
import json
import re
import time
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import urljoin

from . import netguard

# 받았고 원본 화면과 견준 결과의 말은 셋이다. 어느 것도 「다 읽었다」는 보증이 아니다.
#   다른 곳 찾음        받은 원본 화면의 글과 내보낸 글을 견주어 다른 곳을 찾았다.
#   확인된 차이 없음    견주었고 다른 곳을 찾지 못했다. 받은 화면에 없는 글(화면을 그려야 나오는 글)은 볼 수 없다.
#   미확인              견주지 못했다(견줄 화면이 없는 종류, 분석기 없음, 시간 한도). 견주지 못했으면 반드시 이 말이다.
# 「일부」는 다른 축의 말이다: 받은 것이 공개된 일부뿐(유료 벽, 접힌 구역).
STATUS_DIFF = "다른 곳 찾음(받은 화면 기준)"
STATUS_SAME = "확인된 차이 없음(받은 화면 기준, 다 읽었다는 보증 아님)"
STATUS_PARTIAL = "일부"
STATUS_UNVERIFIED = "미확인"
# 도구 안에서만 쓰는 중간 값: 「본문으로 볼 만한 글을 받았다, 아직 견주지 않았다」. 밖으로 나가지 않는다. 나가는 값은 final()이 정한다
STATUS_RECEIVED = "받음"
STATUS_BLOCKED = "차단"
STATUS_ORIGIN_ERROR = "원천 오류"
STATUS_TOOL_ERROR = "도구 오류"
STATUS_EMPTY = "결과 없음"

ALL_STATUSES = (
    STATUS_DIFF,
    STATUS_SAME,
    STATUS_PARTIAL,
    STATUS_UNVERIFIED,
    STATUS_BLOCKED,
    STATUS_ORIGIN_ERROR,
    STATUS_TOOL_ERROR,
    STATUS_EMPTY,
)

USABLE_STATUSES = (STATUS_DIFF, STATUS_SAME, STATUS_PARTIAL, STATUS_UNVERIFIED)


def results_status(count: int) -> str:
    """찾기·논문 찾기처럼 견줄 원본 화면이 없는 종류의 말. 대조의 말을 쓰지 않고 건수만 말한다."""
    return f"결과 {int(count)}건"
FAILURE_STATUSES = (STATUS_BLOCKED, STATUS_ORIGIN_ERROR, STATUS_TOOL_ERROR)

# 폭 없는 문자·방향 제어 문자(표시 내용이 없는지 검사할 때만 제거, 원문 서식은 보존)
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_ARTICLE_OR_MAIN_RE = re.compile(r"<(?:article|main)\b[^>]*>(.*?)</(?:article|main)>", re.I | re.S)
_P_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)
_FORM_RE = re.compile(r"<form\b[^>]*>(.*?)</form>", re.I | re.S)
_REF_HEADING_TEXT_RE = re.compile(
    r"(?i)^(?:\(?(?:\d+(?:\.\d+)*|[IVX]+|[A-Z](?=[.):]))\)?\s*[.):–—-]?\s*)?"
    r"(?:(?:cited\s+)?references(?:\s+(?:and|&)\s+notes)?|notes\s+(?:and|&)\s+references|(?:literature|works)\s+cited|"
    r"(?:selected\s+)?bibliography|참고\s*문헌)\s*(?:[(\[]\d+[)\]])?\s*:?$"
)

SOFT_BLOCK_MARKERS = (
    "cookies must be enabled",
    "please enable cookies",
    "enable javascript and cookies",
    "please enable javascript",
    "you have been blocked",
    "access to this page has been denied",
    "verify you are human",
    "checking your browser before accessing",
    "just a moment...",
    "attention required! | cloudflare",
    "ddos-guard",
    "automated access to this page is prohibited",
    "too many requests",
)

LOGIN_WALL_MARKERS = (
    "sign in to continue",
    "log in to continue",
    "sign in to your account",
    "log in to your account",
    "please sign in",
    "please log in",
    "로그인 후 이용",
    "로그인이 필요합니다",
)

CONSENT_WALL_MARKERS = (
    "accept all cookies",
    "manage cookie preferences",
    "before you continue to",
    "we value your privacy",
    "consent to the use of cookies",
    "cookie consent",
    "쿠키 사용에 동의",
)

LOADING_SHELL_MARKERS = (
    "로딩 중",
    "불러오는 중",
    "잠시만 기다려",
    "loading...",
    "please wait while",
)

SOFT_404_HEADING_MARKERS = (
    "404",
    "page not found",
    "not found",
    "페이지를 찾을 수 없",
    "존재하지 않는 페이지",
)

PARKED_DOMAIN_MARKERS = (
    "is parked free, courtesy of godaddy.com",
    "this domain is parked",
    "domain is for sale",
    "sedo domain parking",
    "buy this domain",
)

PARKED_BOILERPLATE_CUES = (
    "get this domain",
    "related searches",
    "godaddy, llc",
    "buy this domain",
    "inquire about this domain",
    "domain parking",
    "parked free",
)

PREVIEW_CTA_MARKERS = (
    "this is a preview. read the complete article",
    "read the complete article on",
    "subscribe to read the full article",
    "sign in to read the full article",
    "continue reading with a subscription",
    "유료 구독 후 전문을 읽을 수 있습니다",
)

QUOTE_CONTEXT_CUES = (
    "according to",
    "reported",
    "quoted",
    "example",
    "기사",
    "보도",
    "인용",
    "예시",
    "사례",
    "문구가 뜨는",
    "안내 문구",
)

DART_TOC_MARKERS = (
    "현재목차",
    "전체문서",
    "본문문서선택",
    "직전 정기보고서 바로가기",
    "문서목차",
)

DART_HINT = "DART 공시 본문은 공식 OpenDART API(opendart.fss.or.kr)나 DART 화면에서 확인하세요."


@dataclass(frozen=True)
class Verdict:
    status: str           # 6상태 중 하나
    reason: str           # 짧은 영문 사유 코드
    notice: str | None = None
    hint: str | None = None
    stop_retrying: bool = False  # True면 다른 엔진으로 재시도하지 않고 즉시 중단
    page_notice: str | None = None  # 설명 알림과 부품의 알림을 잇기 전, 판정 자체의 알림
    captions: Captions | None = None  # 원본 화면에서 찾은 그림·표 설명. 글을 뒤에서 자르는 부품이 마지막 글로 다시 센다


def visible_text(text: str) -> str:
    """폭 없는 문자·공백을 제거한 표시 가능 텍스트."""
    return _INVISIBLE_RE.sub("", text or "").strip()


def _strip_tags(html_frag: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", html_frag or "")).strip()


def _extract_heading_text(raw_html: str) -> str:
    parts = []
    for rx in (_TITLE_RE, _H1_RE):
        for m in rx.findall(raw_html):
            t = _strip_tags(m)
            if t:
                parts.append(t.lower())
    return " | ".join(parts)


def _article_prose_chars(raw_html: str) -> int:
    """<article>/<main> 또는 <p> 안의 실제 문단 글자 수 추정."""
    blocks = _ARTICLE_OR_MAIN_RE.findall(raw_html)
    if blocks:
        return sum(len(visible_text(_strip_tags(b))) for b in blocks)
    ps = _P_RE.findall(raw_html)
    return sum(len(visible_text(_strip_tags(p))) for p in ps if len(visible_text(_strip_tags(p))) >= 40)


def _is_quoted_in_prose(text: str, marker: str, raw_html: str) -> bool:
    """문구가 단순 안내/배너가 아니라 기사 문장 속에 인용된 경우 True."""
    low = text.lower()
    idx = low.find(marker)
    if idx < 0:
        return False
    window = low[max(0, idx - 80): min(len(low), idx + len(marker) + 80)]
    quoted_chars = any(ch in window for ch in ('"', "'", "「", "」", "“", "”", "‘", "’"))
    has_cue = any(c in low for c in QUOTE_CONTEXT_CUES)
    has_article_tag = bool(_ARTICLE_OR_MAIN_RE.search(raw_html))
    # 인용 부호와 보도/인용 맥락이 함께 있거나, <article> 내부 문장 안에 인용 부호로 감싸져 있으면 인용 기사로 본다
    return (quoted_chars and has_cue) or (has_article_tag and quoted_chars)


def is_reference_heading(text: str) -> bool:
    """참고문헌 구역의 제목인가. 원본 검사, 추출기, 추출한 글의 검사가 함께 쓰는 하나뿐인 기준."""
    return bool(_REF_HEADING_TEXT_RE.match(re.sub(r"\s+", " ", _INVISIBLE_RE.sub("", text).replace("\u00ad", "")).strip()))


# 마크다운이 줄 앞에 붙이는 표시. 뒤가 비어 있을 때만 표시다. 「-RNA」의 -는 제목이다
_LINE_MARK_RE = re.compile(r"^(?:(?:[-*+>•↑^]|#{1,6}|\d{1,3}\\?[.)])\s+|\\?\[\^?\d{1,4}\\?\](?:\([^()\s]*\)|:)?\s+)")
_MD_IMAGE_RE = re.compile(r"!\[[^\[\]]*\]\((?:[^()]|\([^()]*\))*\)")
_MD_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
_MD_ADDRESS_RE = re.compile(r"<(https?://[^<>\s]+)>")
_NOT_ITEM_LINE_RE = re.compile(
    r"(?i)(?:[-*+•]\s+)?(?:[\[(]\^?\d{1,4}[\])]\s*[.:]?|\d{1,3}\s*[.)]?|"
    r"(?:(?:view\s+(?:article|abstract)|article|full\s*text|pdf|open\s*url|cross\s*ref|cas|ads|pubmed(?:\s*central|/ncbi)?|pmc|medline|scopus|"
    r"web\s+of\s+science|google\s+scholar|mathscinet|math|doi)[\s,;·|/]*)+)")


def is_item_line(line: str) -> bool:
    """항목의 글이 있는 줄인가. 줄 전체가 번호이거나 논문 사이트의 단추 이름이면 아니다. 원본 항목과 추출한 글을 같은 기준으로 본다."""
    line = _INVISIBLE_RE.sub("", line).strip()
    return bool(line) and not _NOT_ITEM_LINE_RE.fullmatch(line)


def _letters(text: str) -> str:
    """빈칸과 보이지 않는 글자만 뺀 글. 문장부호와 대소문자는 남긴다."""
    return re.sub(r"\s+", "", _INVISIBLE_RE.sub("", text).replace("\u00ad", ""))


def _head_letters(text: str) -> str:
    """줄의 글자. 앞머리 표시 뒤의 빈칸 하나는 남긴다. 「- RNA」는 표시가 붙은 RNA이고 「-RNA」는 제목이다."""
    text = _INVISIBLE_RE.sub("", text).strip()
    mark = _LINE_MARK_RE.match(text)
    return f"{_letters(mark[0])} {_letters(text[mark.end():])}" if mark else _letters(text)


@functools.cache
def _parser():
    """CommonMark 표준 분석기에 표만 더한 것. 불러올 수 없으면 None이다."""
    try:
        from markdown_it import MarkdownIt
    except ImportError:
        return None
    return MarkdownIt("commonmark", {"maxNesting": 100}).enable("table")


_LINKED_NUMBER_RE = re.compile(r"\s*\d{1,4}")


@functools.lru_cache(maxsize=16)
def _seen_lines(markdown: str) -> tuple[tuple[str, int], ...] | None:
    """보이는 글의 줄들. 줄 앞이 번호만 든 링크(본문의 인용 자리로 돌아가는 번호)이면 그 길이를 함께 준다. 분석기가 없으면 None."""
    parser = _parser()
    return None if parser is None else tuple(_lines_of(parser.parse(markdown)))


def _lines_of(tokens, numbers: list[int] | None = None) -> list[tuple[str, int]]:
    """분석한 덩어리들에서 보이는 줄들. numbers를 주면 줄마다, 그 줄 앞에 분석기가 붙인 목록 번호의 길이를 적는다(없으면 0)."""
    lines: list[tuple[str, int]] = []
    numbers = [] if numbers is None else numbers
    cells: list[str] | None = None
    number = ""
    for block in tokens:
        if block.type == "tr_open":
            cells = []
        elif block.type == "tr_close":
            lines.append((" ".join(cells or ()), 0))
            numbers.append(0)
            cells = None
        elif block.type == "list_item_open":
            number = f"{block.info}{block.markup} " if block.info else ""
        elif block.type == "list_item_close" and number:  # 글이 없는 항목의 번호. 다음 덩어리의 글에 붙이지 않는다
            lines.append((number, 0))
            numbers.append(len(number))
            number = ""
        elif block.type in ("code_block", "fence"):
            rows = (number + block.content).split("\n")
            lines += [(line, 0) for line in rows]
            numbers += [len(number), *[0] * (len(rows) - 1)]
            number = ""
        elif block.type == "inline":
            line, lead, linked, first = number, 0, None, len(number)
            blank = not number  # 지금 줄에 빈칸 아닌 글자가 아직 없는가. 쌓인 줄을 링크마다 다시 훑지 않으려고 표시로 들고 간다
            number = ""
            for part in block.children or ():
                if part.type in ("text", "code_inline"):
                    line += part.content
                    blank = blank and not part.content.strip()
                elif part.type in ("html_inline", "image"):
                    line += " "
                elif part.type == "link_open":
                    linked = len(line) if blank else None  # 앞이 빈칸뿐인 링크의 글이 시작되는 자리
                elif part.type == "link_close":
                    if linked is not None and _LINKED_NUMBER_RE.fullmatch(line, linked):
                        lead = len(line)
                    linked = None
                elif part.type in ("softbreak", "hardbreak"):
                    if cells is None:
                        lines.append((line, lead))
                        numbers.append(first)
                        line, lead, first, blank = "", 0, 0, True
                        linked = None if linked is None else 0  # 링크 안에서 줄이 바뀌면 새 줄의 처음부터 본다
                    else:
                        line += " "
            if cells is None:
                lines.append((line, lead))
                numbers.append(first)
            else:
                cells.append(line)
    return lines


def seen_text(markdown: str) -> str | None:
    """마크다운에서 읽는 사람에게 보이는 글. 원본의 글이 추출한 글에 「있다」를 묻는 곳은 모두 이 분석 결과 하나를 쓴다.

    분석기가 글과 코드로 읽은 것, 줄바꿈, 목록 번호만 모은다. 링크와 그림의 주소·제목·대체 글, 링크 정의, 원시 HTML은 들어가지 않는다.
    표는 한 행이 한 줄이다. 분석기가 없으면 None이고, 부르는 쪽은 아무것도 「있다」고 하지 않는다.
    """
    lines = _seen_lines(markdown)
    return None if lines is None else "\n".join(line for line, _ in lines)


def _line_forms(line: str) -> list[str]:
    """줄 하나를 읽는 방법들. 보이는 그대로, 거기서 줄 앞의 표시를 벗긴 대로."""
    forms = []
    for _ in range(5):  # 겹친 표시는 넷까지 벗긴다
        forms.append(_head_letters(line))
        bare = _LINE_MARK_RE.sub("", line.strip(), count=1)
        if bare == line.strip():
            break
        line = bare
    return list(dict.fromkeys(filter(None, forms)))


def _read_lines(lines: tuple[tuple[str, int], ...]) -> list[list[str]]:
    """보이는 글의 줄마다 읽는 방법들. 빈 줄, 번호뿐인 줄, 「Google Scholar」 같은 단추뿐인 줄은 뺀다."""
    out = []
    for line, lead in lines:
        ways = [line, line[lead:]] if lead else [line]
        if line.lstrip().startswith("|"):  # 추출기가 머리 줄 없이 적은 표의 행은 분석기도 글로 읽는다
            ways.append(line.replace("|", " "))
        ways += [way.replace("*", "").replace("_", "") for way in ways if "*" in way or "_" in way]  # 추출기가 짝을 잘못 맞춰 글자로 남은 강조 표시
        ways = [_INVISIBLE_RE.sub("", way) for way in ways]
        if is_item_line(ways[-1]) and (forms := list(dict.fromkeys(form for way in ways for form in _line_forms(way)))):
            out.append(forms)
    return out


def kept_references(markdown: str, items: list[str]) -> list[bool]:
    """원본의 참고문헌 항목 가운데 추출한 글에 글자 그대로 남은 것. 항목 안의 줄바꿈은 원본에서 줄이 나뉜 자리다.

    남았다는 뜻은 하나다. 이어진 줄들이 항목의 글자와 처음부터 끝까지 같다. 줄은 원본에서 나뉜 자리에서만 나뉠 수 있다.
    다를 수 있는 것은 빈칸, 마크다운 서식, 줄 앞에 더 붙은 목록 표시, 그리고 줄 전체가 번호이거나 단추 이름인 줄뿐이다.
    글자나 문장부호 하나가 빠지거나 뒤가 잘리면 남은 것이 아니다. 링크 제목이나 그림의 대체 글처럼 보이지 않는 곳에만 있는 것도 아니다.
    글의 줄 하나는 항목 하나에만 쓴다. 같은 줄을 두고 다투는 항목이 열둘 이하면 가장 많이 놓는 방법을 찾고, 더 많으면 자리가 적은 항목부터 놓는다. 많이 세지는 않는다.
    """
    seen_lines = _seen_lines(markdown or "")
    if seen_lines is None:
        return [False] * len(items)
    lines = _read_lines(seen_lines)
    longest = max((len(form) for forms in lines for form in forms), default=0)
    where: dict[str, list[int]] = {}
    for at, forms in enumerate(lines):
        for form in forms:
            where.setdefault(form, []).append(at)
    # 글자가 하나도 없는 것(「[1]」)은 항목이 아니다
    # 원본의 항목은 적힌 글자 그대로다. 마크다운으로 읽지 않는다. 읽으면 「[Protocol](/local)」의 기호가 사라져도 남은 것이 된다
    parts = {n: [(_head_letters(part), is_item_line(part)) for part in item.splitlines() if _letters(part)] for n, item in enumerate(items) if re.search(r"[^\W\d_]", item)}

    def steps(part: list[tuple[str, bool]], begin: int):
        """begin부터 글의 줄 하나가 될 수 있는 글자들과 그다음 자리. 번호나 단추뿐인 줄은 앞에서는 건너뛸 수 있고, 가운데부터는 모두 넣거나 모두 뺀다."""
        first = next((i for i in range(begin, len(part)) if part[i][1]), len(part))
        for start, every in (*((i, True) for i in range(begin, first + 1)), (first, False)):
            joined = ""
            for end in range(start, len(part)):
                text, real = part[end]
                if every or real:
                    joined += text.replace(" ", "") if joined else text
                if len(joined) > longest:
                    break
                if joined and (every or real):
                    yield joined, end + 1

    budget = 300_000 + 40 * len(lines)  # 똑같은 줄 수천 개로 꾸민 글에서 멈추지 않으려는 상한. 넘으면 남지 않은 것으로 센다

    def places(part: tuple[tuple[str, bool], ...]) -> list[range]:
        """항목이 통째로 놓인 자리들. 자리는 글에서 이어진 줄들이다."""
        nonlocal budget
        ends = max((i for i, (_, real) in enumerate(part) if real), default=-1) + 1  # 이 뒤에는 단추뿐인 줄만 있다
        found = []
        for at in sorted({at for joined, _ in steps(part, 0) for at in where.get(joined, ())} if ends else ()):
            waiting, seen = [(0, at)], set()
            while waiting and budget > 0:
                begin, here = waiting.pop()
                if here > at and begin >= ends:
                    found.append(range(at, here))
                elif (begin, here) not in seen and here < len(lines):
                    seen.add((begin, here))
                    for joined, end in steps(part, begin):
                        budget -= 1
                        if joined in lines[here]:
                            waiting.append((end, here + 1))
        return sorted(dict.fromkeys(found), key=len)  # 줄을 적게 쓰는 자리부터

    known: dict[tuple, list[range]] = {}
    spots = {n: known[key] if (key := tuple(part)) in known else known.setdefault(key, places(key)) for n, part in parts.items()}
    held: set[int] = set()  # 자리를 찾은 항목
    line_items: dict[int, list[int]] = {}
    for n, taken in spots.items():
        for i in {i for spot in taken for i in spot}:
            line_items.setdefault(i, []).append(n)

    def group(first: int) -> list[int]:
        """같은 줄을 두고 다투는 항목들."""
        waiting, seen = [first], {first}
        while waiting:
            for i in {i for spot in spots[waiting.pop()] for i in spot}:
                fresh = [n for n in line_items.pop(i, ()) if n not in seen]
                seen.update(fresh)
                waiting += fresh
        return sorted(seen, key=lambda n: (len(spots[n]), n))

    def most(rivals: list[int]) -> set[int]:
        """다투는 항목이 적으면 놓는 방법을 모두 따져 가장 많이 놓는다. 글의 줄을 앞에서부터 하나씩 정한다."""
        nonlocal budget
        begins = sorted({spot.start for n in rivals for spot in spots[n]})
        best: dict[tuple[int, int], frozenset[int]] = {(0, 0): frozenset()}  # (다음에 쓸 수 있는 줄, 놓은 항목들)
        for at in begins:
            for (free, mask), placed in list(best.items()):
                for k, n in enumerate(rivals):
                    if free <= at and not mask >> k & 1:
                        for spot in spots[n]:
                            budget -= 1
                            if spot.start == at:
                                best.setdefault((spot.stop, mask | 1 << k), placed | {n})
            if budget <= 0:
                return set()
        return set(max(best.values(), key=len))

    done: set[int] = set()
    for n in sorted(spots, key=lambda n: len(spots[n])):
        if n in done or not spots[n]:
            continue
        rivals = group(n)
        done.update(rivals)
        found = most(rivals) if 1 < len(rivals) <= 12 else set()
        if not found:  # 많이 얽혔으면 자리가 적은 항목부터 차례로 놓는다
            used: set[int] = set()
            tried: dict[int, int] = {}  # 같은 항목이 여럿이면 앞에서 본 자리부터 이어 본다
            for m in rivals:
                key = id(spots[m])
                for k in range(tried.get(key, 0), len(spots[m])):
                    tried[key] = k + 1
                    if used.isdisjoint(spots[m][k]):
                        used.update(spots[m][k])
                        found.add(m)
                        break
        held |= found
    return [n in held for n in range(len(items))]


def references_kept(markdown: str, items: list[str]) -> bool:
    """보이는 항목이 있고 그 열에 아홉 넘게 추출한 글에 남아 있는가."""
    return bool(items) and sum(kept_references(markdown, items)) * 10 >= len(items) * 9


_MD_EXTRACT_LINK_RE = re.compile(
    r"(?<!!)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(([^()\s]+(?:\([^()]*\)[^()\s]*)*)(?:\s+[\"'][^\"']*[\"'])?\)"
)
_COLLAPSED_LINK_CUES = ("더보기", "펼치기", "read more", "show more")
_LOCKED_LINK_WORD_RE = re.compile(r"\b(?:unlock|upgrade)\b", re.I)


def _clean_md_link_text(raw: str) -> str:
    text = _MD_IMAGE_RE.sub("", raw or "")
    text = _MD_ESCAPE_RE.sub(r"\1", text)
    text = re.sub(r"[*_`~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _same_site_host(base_host: str, target_host: str) -> bool:
    b = (base_host or "").lower().removeprefix("www.")
    t = (target_host or "").lower().removeprefix("www.")
    return bool(b and t) and (t == b or t.endswith("." + b) or b.endswith("." + t))


_LOCKED_MIN_NON_LINK_CHARS = 3000
_LOCKED_COMPLETE_NOTICE = "유료 안내 링크가 있음"
_MEMBER_ONLY_CUES = (
    "for members",
    "members only",
    "create a free account",
    "create free account",
)


def _non_link_visible_chars(markdown: str) -> int:
    """추출한 글에서 링크와 그림을 통째로 뺀 보이는 글자 수."""
    text = _MD_IMAGE_RE.sub("", markdown or "")
    text = _MD_EXTRACT_LINK_RE.sub("", text)
    text = _MD_ADDRESS_RE.sub("", text)
    return len(visible_text(text))


def _check_incomplete_links(markdown: str, page_url: str) -> Verdict | None:
    """추출한 본문의 접힘 링크·잠금 링크·회원 전용 안내를 검사한다.
    - collapsed_section: 항상 일부.
    - locked_section: 같은 사이트 unlock/upgrade 링크 또는 회원 전용 안내가 있고
      링크를 통째로 뺀 보이는 글자가 3,000자 미만이면 일부(locked_section),
      3,000자 이상이면 받은 것으로 두되 알림 '유료 안내 링크가 있음'을 붙인다."""
    base_parsed = netguard.parse_http_url(page_url or "")
    base_host = base_parsed.host if base_parsed else ""
    has_locked = False
    for m in _MD_EXTRACT_LINK_RE.finditer(markdown or ""):
        text = _clean_md_link_text(m.group(1))
        low_text = text.lower()
        target = m.group(2).strip()
        low_target = target.lower()
        if low_target.startswith("javascript:"):
            if any(cue in low_text for cue in _COLLAPSED_LINK_CUES):
                return Verdict(STATUS_PARTIAL, "collapsed_section", notice="일부만 읽음 가능")
        elif not has_locked and _LOCKED_LINK_WORD_RE.search(low_text):
            resolved = urljoin(page_url, target) if page_url else target
            sp = netguard.parse_http_url(resolved)
            if sp is None:
                continue
            if not base_host or _same_site_host(base_host, sp.host):
                has_locked = True
    if not has_locked:
        vis_low = visible_text(markdown).lower()
        if any(cue in vis_low for cue in _MEMBER_ONLY_CUES):
            has_locked = True
    if has_locked:
        if _non_link_visible_chars(markdown) < _LOCKED_MIN_NON_LINK_CHARS:
            return Verdict(STATUS_PARTIAL, "locked_section", notice="일부만 읽음 가능")
        return Verdict(STATUS_RECEIVED, "body_received", notice=_LOCKED_COMPLETE_NOTICE)
    return None


CAPTIONS_HEADING = "\n\n## Figure and table captions\n\n"
REFERENCES_HEADING = "\n\n## References\n\n"


def with_appendix(body: str, appendix: str) -> str:
    """내보내는 글. 추출기가 따로 돌려준 덧붙임을 본문 뒤에 잇는다."""
    return body.rstrip() + appendix if appendix else body


_WORD_RE = re.compile(r"[^\W_\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7a3\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]")  # 띄어 쓰는 글의 글자와 숫자


class _Words:
    """빈칸을 뺀 글에서 찾되, 낱말 한가운데에 걸린 것은 찾은 것으로 치지 않는다(「AP」는 「paper」에 없다).

    한국어·일본어·중국어는 글자가 이어져 있으면 찾은 것이다. 조사가 붙거나 띄어 쓰지 않기 때문이다.
    """

    def __init__(self, text: str):
        words = [w for w in (_letters(w).lower() for w in text.split()) if w]
        self.letters = "".join(words)
        self.edges = {0}
        at = 0
        for w in words:
            at += len(w)
            self.edges.add(at)

    def has(self, key: str) -> bool:
        at = self.letters.find(key)
        while at >= 0:
            end = at + len(key)
            starts = at in self.edges or not (_WORD_RE.match(key[0]) and _WORD_RE.match(self.letters[at - 1]))
            ends = end in self.edges or not (_WORD_RE.match(key[-1]) and _WORD_RE.match(self.letters[end]))
            if starts and ends:
                return True
            at = self.letters.find(key, at + 1)
        return False


_MARKS_RE = re.compile(r"[*_`~\\|]")


class SeenText:
    """추출한 글의 보이는 글에서 원본의 글을 찾는다. 빈칸과 대소문자의 차이는 넘어간다.

    원본의 글은 적힌 글자 그대로 찾는다. 기호 하나라도 보이는 글에서 사라졌으면 남은 것이 아니다.
    거꾸로 추출기가 짝을 잘못 맞춘 강조 표시(*, _)나 표의 칸막이가 글에 더 남은 것은 넘어간다.
    """

    def __init__(self, markdown: str):
        text = seen_text(markdown or "")
        self.known = text is not None
        self._plain = _Words(text or "")
        self._bare = _Words(_MARKS_RE.sub("", text or "").replace("\n", " "))

    def has(self, text: str, whole_words: bool = True) -> bool:
        key = _letters(text).lower()
        if not self.known or not key:
            return False
        for words in (self._plain,) if _MARKS_RE.search(key) else (self._plain, self._bare):
            if words.has(key) if whole_words else key in words.letters:
                return True
        return False


def lost_captions(markdown: str, captions: list[str]) -> list[str]:
    """원본의 그림·표 설명 가운데 추출한 글의 보이는 글에 그대로 남지 않은 것. 덧붙이기, 누락 판정, 알림 세기가 이 함수 하나를 쓴다."""
    if not captions:
        return []
    # 보이는 글의 글자는 적힌 글자에서 문법 글자를 뺀 것이다(문자 참조 「&…;」만 다른 글자가 된다). 그러니 설명의 글자가 적힌 글에 순서대로조차
    # 없으면 보이는 글에도 없다. 그런 설명은 분석하지 않고도 남지 않은 것이다. 하나도 가능하지 않으면 분석을 건너뛴다(기호만 수만 번 되풀이한 글에서 분석이 느리다)
    raw = None if "&" in markdown or "\0" in markdown else _letters(markdown).lower()
    possible = [raw is None or _in_order(raw, _letters(c).lower()) for c in captions]
    if not any(possible):
        return list(captions)
    text = SeenText(markdown)
    return [c for c, maybe in zip(captions, possible) if not (maybe and text.has(c))]


def _in_order(text: str, key: str) -> bool:
    """key의 글자가 text에 순서대로 있는가(사이에 다른 글자가 끼어도 된다)."""
    rest = iter(text)
    return all(char in rest for char in key)


_PUNCTUATION_RE = re.compile(r"([!-/:-@\[-`{-~])")
_MAY_BE_MARK_RE = re.compile(r"[\\`*_\[<>&|~#=+\-]|^\d")
_RULE_LINE_RE = re.compile(r"[\s|:=+-]+")
_BRACKET_RE = re.compile(r"([\[\]])")


@functools.lru_cache(maxsize=16384)
def escape(text: str) -> str:
    """그냥 글자를 출력(마크다운)에 넣는 하나뿐인 문. 한 줄로 만들고, 보이는 글이 넣은 글자와 똑같도록 필요할 때만 이스케이프한다.

    문단, 목록, 제목에 넣었을 때와 앞뒤에 다른 줄이 있을 때를 모두 분석기로 확인한다. 하나라도 글자가 달라지면 문장부호를 모두 이스케이프한다.
    """
    line = " ".join(text.replace("\0", "").split())
    if not _MAY_BE_MARK_RE.search(line):
        return line
    want = _letters(line)
    if _parser() is not None and not _RULE_LINE_RE.fullmatch(line) and all(
            _letters(seen_text(before + line + after) or "") == _letters(shown + want + after)
            for before, shown, after in (("", "", ""), ("- ", "", ""), ("## ", "", ""), ("a\n", "a", ""), ("", "", "\nb"))):
        # 혼자서는 글자 그대로 보여도, 대괄호는 문서의 다른 곳에 있는 링크 정의와 만나면 링크가 된다. 그래서 언제나 이스케이프한다
        return _BRACKET_RE.sub(r"\\\1", line)
    return escape_all(line)


def escape_all(line: str) -> str:
    return _PUNCTUATION_RE.sub(r"\\\1", line)


_MAY_BE_DEFINITION_RE = re.compile(r"(?m)^[ >\-*+\d.)]*\[[^\]]+\]:")


def escape_beside(text: str, markdown: str) -> str:
    """다른 부품이 쓴 마크다운 옆에 그냥 글자를 넣을 때의 escape. 그 글에 링크 정의가 있으면 「[1]」이 링크로 읽힐 수 있어 모두 이스케이프한다."""
    line = escape(text)
    return escape_all(" ".join(text.replace("\0", "").split())) if "[" in line and _MAY_BE_DEFINITION_RE.search(markdown) else line


INSERTED_CHANGED_NOTICE = "도구가 넣은 글자 일부가 보이는 글에서 달라짐"
LATE_NOTICE = "시간 한도를 넘겨 문법 없이 글자만 적음"


def put(text: str, into: list[str] | None, beside: str | None = None) -> str:
    """그냥 글자를 출력에 넣으며, 넣은 글자를 into에 넣은 순서대로 적는다.

    글자 넣기는 여전히 escape 하나를 지난다. 이 함수는 「무엇을 어느 순서로 넣었는가」를 남길 뿐이다. 목록은 마지막에 합친 글에서
    inserted_lost로 한 번 견준다. beside를 주면 그 마크다운 옆에 넣는 것이다(escape_beside).
    """
    if into is not None and (line := " ".join(text.replace("\0", "").split())):
        into.append(line)
    return escape(text) if beside is None else escape_beside(text, beside)


def inserted_lost(markdown: str, inserted) -> int | None:
    """넣은 글자 가운데, 마지막 글의 보이는 줄에 넣은 순서대로 글자 그대로 있지 않은 것의 수. 분석기가 없어 볼 수 없으면 None.

    조각마다가 아니라 모두 합친 글을 한 번 분석해 본다. 한 조각의 링크 정의가 다른 조각에 넣은 「[이름]」을 링크로 바꾸면 여기서 드러난다.
    """
    lines = _seen_lines(markdown)
    if lines is None:
        return None
    seen = [_letters(line) for line, _ in lines]
    row, at, lost = 0, 0, 0
    for item in inserted:
        key = _letters(item)
        if not key:
            continue
        # 넣은 글자는 보이는 한 줄 안에 있어야 한다. 두 문단에 걸쳐 이어 붙여야 맞는 것은 같은 글이 아니다
        for n in range(row, len(seen)):
            found = seen[n].find(key, at if n == row else 0)
            if found >= 0:
                row, at = n, found + len(key)
                break
        else:
            lost += 1
    return lost


SHOWN_CHANGED_NOTICE = "변환 중 글자가 빠지거나 바뀜"
SHOWN_UNCHECKED_NOTICE = "시간 한도 안에 원본 화면과 다 견주지 못함"
NOT_COMPARED_NOTICE = "원본 화면과 견주지 못함"
NO_SCREEN = "견줄 원본 화면이 없는 종류"
NO_PARSER = "분석기를 쓸 수 없음"
_GAP_TRIES = 5000  # 줄 하나를 원본의 줄들로 채워 볼 때 견주는 횟수의 한도


class Gap(NamedTuple):
    """끝난 글의 화면과 원본 화면을 견준 결과."""
    letters: int  # 원본의 줄 그대로가 아닌 글자 수(빈칸 제외). 빠진 것, 바뀐 것, 순서가 바뀐 것
    lines: int  # 그런 줄의 수
    unchecked: bool = False  # 시간 한도 안에 끝까지 견주지 못했다


def judge_shown(v: "Verdict", markdown: str, source, inserted=(), whole: bool = False, expected: bool = False) -> tuple["Verdict", Gap | None]:
    """마지막 판정. 받은 글의 말은 여기 한 곳에서 정해진다.

    견줌 하나(shown_gap)의 결과만 본다.
      다른 글자를 찾음             -> 다른 곳 찾음
      끝까지 견주었고 못 찾음      -> 확인된 차이 없음
      견주지 못함                  -> 미확인. 견줄 원본 화면이 없는 종류(PDF, JSON, 일반 글, 공개 API의 서지), 분석기 없음,
                                      화면을 읽지 못함(expected인데 줄이 없음), 시간 한도 안에 다 보지 못함이 모두 여기다.
    「일부」(받은 것이 공개된 일부뿐)와 못 받은 상태는 바꾸지 않는다. 구조만 보고 「미확인」이던 글은 다른 곳을 찾았을 때만 말이 바뀐다.
    """
    gap = None
    if source:
        gap = shown_gap(markdown, source, inserted, whole=whole, until=time.monotonic() + GAP_SECONDS)
    elif expected:
        gap = Gap(0, 0, True)
    if v.status not in (STATUS_RECEIVED, STATUS_UNVERIFIED):
        return v, gap
    if gap is None:
        why = NO_PARSER if source else NO_SCREEN
        reason = v.reason if v.status == STATUS_UNVERIFIED else "shown_not_compared"
        v = with_notice(dataclasses.replace(v, status=STATUS_UNVERIFIED, reason=reason), f"{NOT_COMPARED_NOTICE}: {why}")
    elif gap.letters:
        v = with_notice(dataclasses.replace(v, status=STATUS_DIFF, reason="shown_text_differs"), f"{SHOWN_CHANGED_NOTICE}: {gap.lines}줄 {gap.letters}자")
    elif gap.unchecked:
        v = with_notice(dataclasses.replace(v, status=STATUS_UNVERIFIED, reason="shown_text_unchecked"), SHOWN_UNCHECKED_NOTICE)
    elif v.status == STATUS_RECEIVED:
        v = dataclasses.replace(v, status=STATUS_SAME, reason="no_difference_found")
    assert v.status != STATUS_RECEIVED
    return v, gap


PARAGRAPH_LETTERS = 40  # 이만큼의 글자(빈칸 제외)가 있으면 문단이다
SENTENCE_LETTERS = 10  # 이만큼의 글자가 있고 문장 부호로 끝나면 문단이다
_SENTENCE_END = (".", "!", "?", "。", "…", ".”", '."', ".)", "다")


def is_paragraph(line: str) -> bool:
    """문단으로 세는 줄. 글자 40자 이상이거나, 10자 이상이고 문장으로 끝나는 줄. 메뉴 낱말과 단추 글은 여기서 빠진다."""
    size = len(_letters(line))
    return size >= PARAGRAPH_LETTERS or (size >= SENTENCE_LETTERS and line.rstrip().endswith(_SENTENCE_END))


PLACE_WORK = 3_000_000  # 자리 배정의 최대를 구하는 데 쓸 수 있는 일의 한도. 입력만으로 정해진다. 넘으면 최대를 증명하지 못한 것이고 수를 내지 않는다
_SCAN = 1024  # 일 하나가 내장 연산(찾기, 견주기, 빈칸 빼기, 잇기)으로 훑을 수 있는 글자 수
_HEAD = 8  # 후보 자리를 찾을 때 먼저 찾는 앞머리의 글자 수. 내장 찾기가 한 번에 견주는 글자를 이만큼으로 묶는다


class _TooMuchWork(Exception):
    """일의 한도를 넘었다. 세던 것을 그 자리에서 그만둔다."""


class _Work:
    """세는 한도 하나. 자리 배정을 구하는 모든 반복이 한 걸음마다, 그 걸음을 걷기 **전에** 여기에 일을 적는다.

    일의 단위는 하나다: 파이썬 반복 한 걸음이 일 하나이고, 그 걸음이 부르는 내장 연산이 글자를 훑으면 글자 _SCAN개마다 일 하나를 더한다.
    시계를 보지 않는다. 같은 입력은 어느 기계에서 어떤 부하로 돌려도 같은 일을 쓰고 같은 답(수 또는 미확인)을 낸다."""

    __slots__ = ("limit", "done")

    def __init__(self, limit: int) -> None:
        self.limit, self.done = limit, 0

    def spend(self, steps: int = 1) -> None:
        self.done += steps
        if self.done > self.limit:
            raise _TooMuchWork

    def scan(self, letters: int) -> None:
        self.spend(1 + letters // _SCAN)


def place_paragraphs(lines, keys, work: int | None = None, raw: bool = False) -> list[bool] | None:
    """원본 문단(keys, 빈칸을 뺀 글자)마다 내보낸 글(lines, 보이는 줄들)에 자리를 받았는가. **자리를 받는 문단의 수가 최대인 배정** 하나를 돌려준다.
    최대임을 증명하지 못하면(일의 한도 PLACE_WORK를 넘으면) None이다. 어림수를 내지 않는다. work를 주면 그 값이 한도다(시험용).
    raw이면 keys가 빈칸을 빼지 않은 문단이고, 빼는 일도 같은 셈 안에서 한다.

    정의: 자리는 내보낸 글의 글자(빈칸 제외)를 한 줄로 이은 것 안에서 그 문단의 글자가 통째로 있는 곳이다. 한 글자도 건너뛰지 않는다.
    문단 하나는 자리 하나만 받고, 받은 자리들은 서로 겹치지 않는다. 원본의 순서는 묻지 않는다. 글자가 없는 문단은 찾을 것이 없으므로 언제나 받은 것이다.

    구하는 법. 먼저 고정하는 것이 없다(긴 것부터도, 앞에서부터도, 줄 경계부터도 아니다).
    1. 후보 자리를 모두 뽑는다: 글마다 내보낸 글에서 그 글이 있는 모든 곳(서로 겹치는 곳도).
    2. 서로 얽힌 글끼리 묶는다: 후보 자리가 겹치는 글들은 한 묶음이다(겹침을 따라 이어지는 데까지). 다른 묶음의 자리와는 겹치지 않고 건수도 글마다 따로이므로,
       묶음마다 따로 구한 최대를 더한 것이 전체의 최대다. 글 하나뿐인 묶음의 최대는 「원본의 건수와, 겹치지 않게 놓을 수 있는 곳의 수 가운데 작은 쪽」이다.
    3. 묶음 안에서는 글의 앞에서 뒤로 가며 「여기서 시작하는 자리를 하나 쓴다 / 쓰지 않고 넘어간다」의 모든 갈래를 따진다(_place_group).
    줄 경계와 꼭 맞는 자리(내보낸 글의 한 줄과 같은 자리)는 **건수가 같은 배정들 사이에서만** 먼저다. 같은 문단이 여럿이면 원본에서 앞의 것부터 받은 것으로 적는다.
    """
    return _place_counted(lines, keys, PLACE_WORK if work is None else work, raw)[0]


def _place_counted(lines, keys, limit: int, raw: bool) -> tuple[list[bool] | None, int]:
    """(배정 또는 None, 쓴 일). **수가 나가는 길은 이 함수의 마지막 줄 하나뿐이다**: 끝까지 간 뒤에 한도를 넘지 않았음을 다시 본 다음에만 배정을 돌려준다.
    limit은 일의 한도다. 시계는 어디서도 보지 않는다."""
    work = _Work(limit)
    try:
        found = _place_all(lines, keys, work, raw)
    except _TooMuchWork:
        return None, work.done
    return (found if work.done <= work.limit else None), work.done


def _spots_of(whole: str, key: str, work: _Work):
    """whole에서 key가 있는 모든 곳의 시작(서로 겹치는 곳도), 앞에서부터.

    내장 찾기를 글 전체에 한 번에 걸지 않는다. key의 앞머리(_HEAD 글자)를 _SCAN 글자씩 끊어 찾고, 앞머리가 맞은 곳에서만 key 전체를 견준다.
    그래서 한 걸음이 훑는 글자는 정해진 수를 넘지 않고(찾기는 _SCAN + _HEAD 글자를 앞머리 길이만큼, 견주기는 key의 길이만큼), 걸음마다 먼저 일을 적는다."""
    head, last = key[:_HEAD], len(whole) - len(key)
    cost = 1 + len(key) // _SCAN
    at = 0
    while at <= last:
        work.spend()
        end = at + _SCAN
        hit = whole.find(head, at, end + len(head) - 1)  # 시작이 at 이상 end 미만인 앞머리
        if hit == -1:
            at = end
            continue
        if hit <= last:
            work.spend(cost)
            if whole.startswith(key, hit):
                yield hit
        at = hit + 1


def _place_all(lines, keys, work: _Work, raw: bool) -> list[bool]:
    parts, size = [], 0
    for line in lines:
        work.scan(len(line))
        parts.append(_letters(line))
        size += len(parts[-1])
    work.scan(size + len(parts))
    whole = "".join(parts)
    exact, at = set(), 0  # 내보낸 글의 한 줄과 꼭 같은 자리들
    for part in parts:
        work.spend()
        if part:
            exact.add((at, at + len(part)))
        at += len(part)
    found: list[bool] = []
    kinds: dict[str, list[int]] = {}
    for i, key in enumerate(keys):
        work.scan(len(key))
        if raw:
            key = _letters(key)
        found.append(not key)
        if key:
            kinds.setdefault(key, []).append(i)
    work.spend(2 * len(kinds))
    names = list(kinds)
    room = [len(kinds[key]) for key in names]  # 글마다 원본의 건수
    most: list[int] = []  # 글마다 받을 수 있는 건수의 위 한계: 원본의 건수와, 그 글만 놓을 때 겹치지 않게 놓을 수 있는 곳의 수 가운데 작은 쪽
    tight: list[bool] = []  # 놓을 곳이 원본의 건수보다 많은 글. 이런 글만 건수가 모자랄 수 있다
    spots: list[tuple[int, int, int]] = []  # (시작, 끝, 글 번호)
    for n, key in enumerate(names):
        work.spend()
        apart, free = 0, 0
        for at in _spots_of(whole, key, work):
            work.spend()
            spots.append((at, at + len(key), n))
            if at >= free:  # 길이가 같은 자리들이므로 앞에서부터 놓으면 겹치지 않는 최대 수다
                apart, free = apart + 1, at + len(key)
        most.append(min(apart, room[n]))
        tight.append(apart > room[n])
    # 2. 얽힌 글끼리 묶는다: 시작 순서로 훑으며, 앞의 자리들이 닿은 끝보다 앞에서 시작하는 자리는 그 무리와 겹친다
    work.spend(len(spots) + len(names))
    spots.sort()
    group = list(range(len(names)))

    def root(n):
        while group[n] != n:
            work.spend()
            group[n] = group[group[n]]
            n = group[n]
        return n
    reach, head = -1, -1
    for at, end, n in spots:
        work.spend()
        if at < reach:
            group[root(n)] = root(head)
        else:
            head = n
        reach = max(reach, end)
    packs: dict[int, list[tuple[int, int, int]]] = {}
    for spot in spots:
        work.spend()
        packs.setdefault(root(spot[2]), []).append(spot)
    got = [0] * len(names)
    for pack in packs.values():  # 훑은 순서(내보낸 글의 앞에서부터) 그대로다
        work.spend(1 + len(pack))
        members = {n for _, _, n in pack}
        if len(members) == 1:
            n = pack[0][2]
            got[n] = most[n]
            continue
        for n, count in _place_group(pack, room, most, tight, exact, work).items():
            work.spend()
            got[n] = count
    for n, key in enumerate(names):
        work.spend(1 + got[n])
        for i in kinds[key][:got[n]]:
            found[i] = True
    return found


def _place_group(pack, room, most, tight, exact, work: _Work) -> dict[int, int]:
    """얽힌 글 한 묶음에서 자리를 받는 문단의 최대 건수를 구해 글마다 받은 건수를 돌려준다. 일의 한도를 넘으면 _TooMuchWork로 그만둔다.

    갈래의 상태는 (지금 위치, 건수가 모자랄 수 있는 글마다 쓴 건수)이고 값은 (건수, 줄과 꼭 맞는 자리 수)다. 건수를 먼저 견준다.
    따질 것을 줄이는 셋은 모두 최대를 바꾸지 않는다:
      - 같은 상태로 모이는 갈래는 가장 좋은 하나만 남긴다. 어느 글도 더 많이 쓰지 않았으면서 값이 같거나 좋은 상태가 있으면 못한 쪽을 버린다
        (못한 쪽에서 이어 갈 수 있는 배정은 좋은 쪽에서도 그대로 이어 갈 수 있다).
      - 같은 곳에서 시작하는 「모자랄 일 없는」 글의 자리들 가운데는 가장 짧은 것과 줄에 꼭 맞는 것만 본다(긴 것을 쓴 배정은 짧은 것으로 바꿔도 건수가 같다).
        건수를 세는 글의 자리도, 같은 곳에 더 짧은 「모자랄 일 없는」 자리가 있고 줄에 꼭 맞지 않으면 그것으로 바꿔도 되므로 뺀다.
      - 건수가 이 묶음의 위 한계(글마다의 위 한계를 더한 것)에 닿으면 거기서 끝낸다. 그때 글마다의 건수는 위 한계 그대로다(달리 될 수 없다).
    일은 걸음마다 먼저 적는다. 한 상태의 일은 1 + (거기서 시작하는 자리 수) × (1 + 상태의 칸 수)이고, 상태 둘을 견주는 일은 1 + 상태의 칸 수다.
    """
    work.spend(3 * len(pack))
    members = sorted({n for _, _, n in pack})
    ceiling = sum(most[n] for n in members)
    if ceiling == 0:
        return {n: 0 for n in members}
    slot = {n: i for i, n in enumerate(n for n in members if tight[n])}  # 건수를 세는 글 -> 상태 안의 칸
    wide = 1 + len(slot)  # 상태 하나를 만들거나 다른 상태와 견주는 데 드는 일
    starts: dict[int, list[tuple[int, int]]] = {}
    for at, end, n in pack:
        work.spend()
        starts.setdefault(at, []).append((end, n))
    work.spend(len(starts))
    order = sorted(starts)
    for at in order:
        work.spend(1 + 4 * len(starts[at]))
        free_ones = sorted(x for x in starts[at] if x[1] not in slot)  # 건수가 모자랄 일 없는 글의 자리들, 짧은 것부터
        keep = free_ones[:1]
        if free_ones and (at, free_ones[0][0]) not in exact:
            keep += [x for x in free_ones[1:] if (at, x[0]) in exact]  # 줄과 꼭 맞는 것(같은 곳에서 시작하는 줄은 하나뿐이다)
        shortest = keep[0][0] if keep else None
        keep += [x for x in starts[at] if x[1] in slot and (shortest is None or x[0] < shortest or (at, x[0]) in exact)]
        starts[at] = keep
    zero = (0,) * len(slot)
    work.spend(len(order) + 1)
    table: list[dict] = [{} for _ in range(len(order) + 1)]
    table[0][zero] = ((0, 0), None)
    for k, at in enumerate(order):
        work.spend()
        here = table[k]
        if len(here) > 1:  # 갈래가 갈라진 곳: 못한 상태를 버린다
            work.spend(len(here) * wide)
            kept: list = []
            for used, entry in sorted(here.items(), key=lambda kv: (-kv[1][0][0], -kv[1][0][1], kv[0])):  # 값이 좋은 것부터
                work.spend()
                for better, _ in kept:
                    work.spend(wide)
                    if all(a <= b for a, b in zip(better, used)):
                        break
                else:
                    kept.append((used, entry))
            here = table[k] = dict(kept)
        for used, (value, _) in here.items():
            work.spend(1 + len(starts[at]) * wide)
            moves = [(k + 1, used, value, None)]  # 여기서 시작하는 자리를 쓰지 않는다
            for end, n in starts[at]:
                if n in slot:
                    if used[slot[n]] >= room[n]:
                        continue
                    nxt = used[:slot[n]] + (used[slot[n]] + 1,) + used[slot[n] + 1:]
                else:
                    nxt = used
                if value[0] + 1 == ceiling:
                    return {m: most[m] for m in members}
                moves.append((bisect.bisect_left(order, end), nxt, (value[0] + 1, value[1] + ((at, end) in exact)), n))
            for j, nxt, val, n in moves:
                old = table[j].get(nxt)
                if old is None or val > old[0]:
                    table[j][nxt] = (val, (k, used, n))
    work.spend(1 + len(table[-1]) * wide)
    used, (value, back) = max(table[-1].items(), key=lambda kv: (kv[1][0], [-x for x in kv[0]]))
    got = {n: 0 for n in members}
    while back is not None:
        work.spend()
        k, used, n = back
        if n is not None:
            got[n] += 1
        back = table[k][used][1]
    return got


def missing_paragraphs(markdown: str, paragraphs) -> list[str] | None:
    """paragraphs 가운데 내보낸 글에 자리가 없는 것들. 어느 도구의 글이든 같은 이 함수로 센다. 셀 수 없으면 None(분석기가 없음, 또는 최대를 증명하지 못함).

    **빠진 문단 수 = 원본 문단의 등장 건수 − 내보낸 글에서 서로 겹치지 않게 자리를 줄 수 있는 문단의 최대 건수**.
    내보낸 글을 화면 글로 바꾸고 빈칸을 뺀 글자를 한 줄로 이어, 문단의 글자(빈칸 제외)가 통째로 있는 곳을 자리로 본다.
    강조 표식, 공백, 줄바꿈이 달라도 같은 글이면 있는 것이다. 보이는 글자나 문장부호가 하나라도 다르면 없는 것이다.
    같은 문단이 원본에 두 번 있는데 내보낸 글에 한 번만 있으면 한 건이 없는 것이다. 한 자리는 한 문단에만 준다.
    어느 순서로 세든 수가 같다: 최대를 구하기 때문이다(place_paragraphs). 긴 문단부터 앞자리를 잡으면 문단이 다 있어도 빠졌다고 셀 수 있다.
    돌려주는 목록은 최대 배정 하나에서 자리를 받지 못한 문단들이다. 같은 문단이 여럿이면 원본에서 뒤에 나온 것이 남는다.
    한도는 일의 한도 하나뿐이다. 시계를 보지 않는다. 줄과 문단에서 빈칸을 빼는 일도 그 셈 안에서 한다.
    """
    lines = _seen_lines(markdown)
    if lines is None:
        return None
    found = place_paragraphs((line for line, _ in lines), paragraphs, raw=True)
    if found is None:
        return None
    return [p for p, ok in zip(paragraphs, found) if not ok]


SCOPE_BODY = "본문 구역"  # 원본 화면의 article·main·role=main 안(메뉴, 꼬리말, 양식, 단추 제외)
SCOPE_SCREEN = "받은 화면 전체"  # 본문 구역이 없는 화면은 이 범위로 센다(메뉴와 꼬리말의 긴 글도 문단으로 잡힌다)
NOT_COUNTED = "문단 누락 수 미확인"


def paragraph_check(markdown: str, in_body, source) -> dict:
    """받은 원본 화면의 문단 가운데 내보낸 글에 없는 것의 수. 상태 말을 바꾸지 않고 숫자로 낸다.

    범위는 하나를 골라 이름과 함께 낸다: 본문 구역에 문단이 있으면 그 안(SCOPE_BODY), 없으면 받은 화면 전체(SCOPE_SCREEN).
    셀 수 없으면 0이라고 하지 않는다: 견줄 화면이 없는 종류, 화면을 읽지 못함, 분석기 없음, **자리 배정의 최대를 일의 한도 안에 증명하지 못함**은
    counted False이고 수는 None이다. 사람이 읽는 줄, 이 칸, 저장 기록이 모두 같은 이 값에서 나온다.
    본문이 온전해도 추천 기사 요약, 구독 권유, 글자 크기 안내 때문에 이 수가 1 이상인 화면이 흔하다.
    그래서 상태 말에는 넣지 않는다. 없는 문단이 본문인지 상자글인지는 이 수로 알 수 없다."""
    body = [line for line in (in_body or ()) if is_paragraph(line)]
    scope = SCOPE_BODY if body else SCOPE_SCREEN
    paragraphs = body or [line for line in (source or ()) if is_paragraph(line)]
    gone = missing_paragraphs(markdown, paragraphs) if source else None
    if gone is None:
        return {"counted": False, "scope": None, "paragraphs": None, "not_in_text": None}
    return {"counted": True, "scope": scope, "paragraphs": len(paragraphs), "not_in_text": len(gone)}


def paragraph_words(check: dict) -> str:
    """문단 세기를 사람이 읽는 말로. 범위와 수가 한 자리에 함께 나온다. 수는 등장 건수다(같은 문단이 원본에 두 번이면 두 건)."""
    if not check["counted"]:
        return NOT_COUNTED
    if check["not_in_text"]:
        return f"{check['scope']} 문단 {check['paragraphs']}개 중 {check['not_in_text']}개가 내보낸 글에 없음"
    return f"{check['scope']} 문단 {check['paragraphs']}개 중 내보낸 글에 없는 것 0개"


# 없는 문단이 1개 이상일 때 「확인된 차이 없음」 줄의 앞말. 두 검사의 범위를 가른다:
# 견줌은 「내보낸 글에 든 글자가 받은 화면과 다른가」를 보고, 문단 세기는 「받은 화면의 문단이 내보낸 글에 있는가」를 본다.
# 상태 값(result_status)은 그대로다. 사람이 읽는 한 줄의 앞말만 다르다
SAME_WITHIN_TEXT = "내보낸 글 안에서는 확인된 차이 없음(받은 화면 기준, 다 읽었다는 보증 아님)"


def status_line(status: str, check: dict) -> str:
    """상태 말과 문단 세기를 한 줄로. 상태만 읽는 사람도 같은 줄에서 범위와 없는 문단 수를 본다.
    「확인된 차이 없음」인데 없는 문단이 있으면, 화면 전체에 차이가 없다고 읽히지 않게 앞말을 「내보낸 글 안에서는…」으로 쓴다."""
    lead = SAME_WITHIN_TEXT if status == STATUS_SAME and check["counted"] and check["not_in_text"] else status
    return f"{lead} · {paragraph_words(check)}"


def compare_word(v: "Verdict") -> str:
    """기계가 읽는 대조 결과: difference, no_difference, not_compared, 그리고 대조의 말이 아닌 상태는 not_applicable."""
    return {STATUS_DIFF: "difference", STATUS_SAME: "no_difference", STATUS_UNVERIFIED: "not_compared"}.get(v.status, "not_applicable")


def _indexed(units: list[str]) -> dict[str, list[int]]:
    """앞 세 글자로 찾는 줄 번호들. 세 글자보다 짧은 줄은 그 글자 그대로가 열쇠다."""
    index: dict[str, list[int]] = {}
    for k, unit in enumerate(units):
        index.setdefault(unit[:3], []).append(k)
    return index


def shown_gap(markdown: str, source, inserted=(), whole: bool = False, until: float | None = None, bad: list[str] | None = None) -> Gap | None:
    """내보낼 글을 화면 글로 바꿔 원본 화면 글과 순서대로 견준다. 밖으로 나갈 말은 이 견줌 하나로 정한다.

    source는 원본 화면의 줄들(상자, 줄바꿈, 표의 행처럼 글이 끊기는 자리에서 나눈 것)이고 inserted는 도구가 넣은 글자들이다. 둘 다 순서대로다.
    내보낼 글의 보이는 줄마다, 빈칸을 뺀 글자가 원본의 줄 「통째」들을 순서대로 이은 것이어야 한다. 원본의 줄을 건너뛰는 것은 된다(본문만
    고르는 추출기는 메뉴와 꼬리말을 뺀다). 원본의 한 줄이 여러 줄로 나뉘어 보이는 것도 된다. 그 밖은 모두 어긋난 것이다:
    줄의 앞 글자가 빠짐(「# 굵은 글」의 #), 글자가 바뀜(&amp;가 &로), 줄의 순서가 바뀜, 원본의 줄이 도중에 끊김, 원본에 없는 글자가 보임.
    whole이면 화면을 통째로 바꾸는 변환기의 글이다. 이때는 원본의 줄을 건너뛰는 것도 어긋난 것이다(문법으로 읽혀 통째로 사라진 줄이 여기서 드러난다).
    whole이 아니면 추출기가 고르지 않은 줄은 건너뛰어도 되지만, 추출기가 적어 놓고도 화면에 보이지 않는 줄은 어긋난 것이다.
    분석기가 붙인 목록 번호는 원본에 없어도 된다. 분석기가 없어 볼 수 없으면 None이다. until(time.monotonic 값)을 넘기면 남은 줄은 보지 못한 것으로 적는다. bad를 주면 어긋난 글자를 거기에 적는다.
    """
    parser = _parser()
    if parser is None:
        return None
    numbers: list[int] = []
    seen = _lines_of(parser.parse(markdown), numbers)
    units = ([key for key in map(_letters, source) if key], [key for key in map(_letters, inserted) if key])
    index = (_indexed(units[0]), _indexed(units[1]))

    def candidates(rest: str, at: tuple[int, int]):
        """rest의 앞에 올 수 있는 줄들을 (원본인가 넣은 글인가, 번호)로. 원본을 먼저, 앞의 것부터."""
        for kind in (0, 1):
            found = [index[kind].get(key, ()) for key in {rest[:3], rest[:2], rest[:1]}]
            yield from ((kind, k) for k in heapq.merge(*(ks[bisect.bisect_left(ks, at[kind]):] for ks in found)))

    def fill(rest: str, at: tuple[int, int]) -> tuple[tuple[int, int], str] | None:
        """rest를 at부터의 통째 줄들로 채운다. (다음 자리, 마지막 줄에서 남은 뒷부분) 또는 None. 되돌아가며 찾되 횟수에 한도를 둔다."""
        tries = 0
        stack = [(0, at, candidates(rest, at), -1)]
        partial = None
        while stack:
            offset, here, more, _ = stack[-1]
            if offset == len(rest):
                used.update(k for _, _, _, k in stack[1:])
                return here, ""
            step = next(more, None)
            if step is None:
                stack.pop()
                continue
            tries += 1
            if tries > _GAP_TRIES:
                break
            kind, k = step
            unit = units[kind][k]
            after = (k + 1, here[1]) if kind == 0 else (here[0], k + 1)
            if rest.startswith(unit, offset):
                stack.append((offset + len(unit), after, candidates(rest[offset + len(unit):], after), k if kind == 0 else -1))
            elif partial is None and unit.startswith(rest[offset:]):
                partial = (after, unit[len(rest) - offset:], [k for _, _, _, k in stack[1:]] + [k if kind == 0 else -1])
        if partial:
            used.update(partial[2])
            return partial[:2]
        return None

    at, carry = (0, 0), ""
    used: set[int] = set()  # 내보낸 글에 쓰인 원본 줄의 번호
    missed = [] if bad is None else bad
    miss = missed.append
    for n, ((line, _), number) in enumerate(zip(seen, numbers)):
        if until is not None and n % 64 == 0 and time.monotonic() > until:
            return Gap(sum(map(len, missed)), len(missed), True)
        ways = list(dict.fromkeys(filter(None, (_letters(line), _letters(line[number:])))))
        if not ways:
            continue
        got = None
        for way in ways if carry else ():
            if carry.startswith(way):
                got = (at, carry[len(way):])
            elif way.startswith(carry):
                got = fill(way[len(carry):], at)
            if got:
                break
        if got is None:
            for way in ways:
                got = fill(way, at)
                if got:
                    break
            if got and carry:  # 원본의 줄이 도중에 끊기고 다음 줄로 넘어갔다
                miss(carry)
        if got is None:
            miss(ways[0])
            carry = ""
            continue
        at, carry = got
    if carry:
        miss(carry)
    if whole:
        for k, unit in enumerate(units[0]):
            if k not in used:
                miss(unit)
    else:
        # 본문만 고르는 추출기가 「적어 놓은」 줄인데 화면에는 그 줄로 보이지 않는 것. 문법으로 읽혀 통째로 사라진 줄이다(주석, 링크 정의, 밑줄 표시 따위).
        # 적힌 줄마다 덩어리 문법 없이 글자만 읽어(글자 사이의 문법만 푼다) 원본의 줄과 같은지 보고, 화면에 쓰인 횟수보다 많이 적혀 있으면 그만큼이 사라진 것이다
        wrote: dict[str, int] = {}
        for n, row in enumerate(_LINE_BREAK_RE.split(markdown)):
            if until is not None and n % 64 == 0 and time.monotonic() > until:
                return Gap(sum(map(len, missed)), len(missed), True)
            if row.strip():
                key = _letters("".join(line for line, _ in _lines_of(parser.parseInline(row))))
                wrote[key] = wrote.get(key, 0) + 1
        have: dict[str, int] = {}
        shown: dict[str, int] = {}
        for k, unit in enumerate(units[0]):
            if unit in wrote:
                have[unit] = have.get(unit, 0) + 1
                shown[unit] = shown.get(unit, 0) + (k in used)
        told = list(missed)  # 앞에서 이미 어긋난 줄로 적은 것. 그 줄이 바로 이 줄의 달라진 모습이면 두 번 세지 않는다
        for unit, count in have.items():
            for _ in range(min(count, wrote[unit]) - shown[unit]):
                same = next((line for line in told if line in unit), None)
                if same is None:
                    miss(unit)
                else:
                    told.remove(same)
    return Gap(sum(map(len, missed)), len(missed))


_LINE_BREAK_RE = re.compile(r"\r\n?|\n")


@functools.lru_cache(maxsize=16)
def _blocks(markdown: str) -> tuple[tuple[int, int, tuple[str, ...]], ...]:
    """맨 위 덩어리마다 (첫 줄, 끝 줄, 보이는 줄들). 글 전체를 한 번에 분석해, 뒤에 적힌 링크 정의도 안다."""
    groups: list[list] = []
    for token in _parser().parse(markdown):
        if token.level == 0 and token.nesting >= 0:
            groups.append([])
        groups[-1].append(token)
    return tuple((*group[0].map, tuple(line for line, _ in _lines_of(group) if line.strip())) for group in groups if group[0].map)


def _shown_size(line: str) -> int:
    """보이는 줄 하나의 길이. 이어진 빈칸은 하나로, 줄바꿈도 한 글자로 센다."""
    return len(" ".join(line.split())) + 1


_FIT_NEAR = 16  # 자리 바로 아래에서 하나씩 보는 수
_CUT_ROUNDS = 4  # 자른 글을 다시 분석해 덩어리를 보이는 글로 바꾸는 되풀이의 한도


def _fit(line: str, room: int) -> int:
    """escape한 앞부분이 room 글자에 드는 길이. 긴 줄에서도 분석은 몇십 번을 넘지 않는다.

    escape는 글을 그대로 두거나 문장부호를 모두 이스케이프한다. 모두 이스케이프한 길이는 분석 없이 알 수 있으므로, 그 길이로 드는 가장 긴
    앞부분(sure)은 언제나 든다. 그보다 긴 앞부분은 그대로 두어도 될 때만 든다. 자리 바로 아래 _FIT_NEAR개는 하나씩, 그 아래는 간격을 두 배씩
    넓혀 내려가며 드는 곳을 찾고, 찾으면 그 위쪽을 이분으로 좁힌다. 그래서 드물게, 들 수 있는 가장 긴 앞부분보다 몇 글자 짧은 것을 고른다. 한 글자씩 내려가며 수천 번 분석하지 않는다.
    """
    fits = lambda size: len(escape(line[:size])) <= room
    if room <= 0 or fits(len(line)):  # 이어진 빈칸은 하나가 되므로, 줄이 자리보다 길어도 통째로 들 수 있다
        return len(line) if room > 0 else 0
    top = min(len(line) - 1, room)
    if top <= 0:
        return 0
    if fits(top):
        return top
    sure, over = 0, top  # 모두 이스케이프해도 드는 길이와 넘는 길이
    while over - sure > 1:
        mid = (sure + over) // 2
        if len(escape_all(" ".join(line[:mid].replace("\0", "").split()))) <= room:
            sure = mid
        else:
            over = mid
    size, step, bad, tried = top - 1, 1, top, 0
    while size > sure:
        tried += 1
        if fits(size):
            while bad - size > 1:
                mid = (size + bad) // 2
                if fits(mid):
                    size = mid
                else:
                    bad = mid
            return size
        bad, size, step = size, size - step, step * 2 if tried >= _FIT_NEAR else 1  # 자리 바로 아래는 하나씩 본다. 가장 긴 것이 거의 언제나 거기에 있다
    return sure


_UNSEEN_SHARE = 0.3  # 넘치는 글에서 주소, 표 칸막이처럼 보이지 않는 것에 쓸 수 있는 자리의 몫


def cut_text(markdown: str, limit: int) -> str:
    """limit 글자 안에 드는 앞부분. 출력을 줄이는 하나뿐인 함수다.

    맨 위 덩어리(문단, 표, 목록, 코드, 제목) 사이에서만 자른다. 남은 자리보다 큰 덩어리는 마크다운을 자르지 않고, 그 덩어리의 보이는 글을
    자리만큼 잘라 escape로 다시 넣는다. 보이는 글은 자르기 전의 글 전체를 분석해 얻는다. 뒤에 있던 링크 정의가 잘려 모양이 달라지는
    덩어리도 보이는 글로 넣는다. 지키는 성질은 둘이다.
    (가) 자른 것의 보이는 글은 언제나 자르기 전의 보이는 글의 앞부분이다. 숨어 있던 링크 제목이나 주소가 드러나지 않는다.
    (나) 보이는 글이 충분히 남는다. 모두 보이는 글로 넣어 한도에 들면 하나도 빠지지 않고, 넘치면 한도의 절반 이상이 보이는 글이다.
    그래서 주소와 표 모양은 자리가 남을 때만 그대로 둔다.
    """
    limit = max(limit, 0)
    if len(markdown) <= limit:
        return markdown
    if _parser() is None:  # 경계를 알 수 없으면 빈 줄에서 자른다
        return markdown[:max(markdown.rfind("\n\n", 0, limit + 1), 0)]
    begins = [0, *(m.end() for m in _LINE_BREAK_RE.finditer(markdown)), len(markdown)]
    blocks = [(begins[a], begins[min(b, len(begins) - 1)], lines) for a, b, lines in _blocks(markdown)]
    sizes = [sum(_shown_size(line) for line in lines) for _, _, lines in blocks]
    rest = None  # 덩어리마다, 그 뒤를 모두 보이는 글로 넣을 때 드는 자리. 한도를 넘으면 None
    if sum(sizes) <= limit:
        rest = list(itertools.accumulate((sum(len(escape(line)) + 2 for line in lines) for _, _, lines in reversed(blocks)), initial=0))[::-1]
        rest = rest[1:] if rest[0] <= limit + 2 else None

    def fill(as_text: set[int], spare: float) -> list[tuple[int, str, str]]:
        """(덩어리 번호, 넣을 글, 보여야 하는 글)의 목록. as_text의 덩어리는 보이는 글로 넣는다. spare는 보이지 않는 것에 쓸 수 있는 자리다."""
        pieces: list[tuple[int, str, str]] = []
        room, last, finished, seen = limit, 0, True, 0
        for n, (begin, end, lines) in enumerate(blocks):
            raw = markdown[last if finished else begin:end].rstrip()  # 앞 덩어리를 그대로 넣었으면 사이의 빈 줄도 그대로 둔다
            gap = "" if finished else "\n\n"
            left = room - len(gap + raw)
            seen += sizes[n]
            if n not in as_text and left >= (rest[n] if rest else 0) and (rest or seen * 2 >= limit - left or limit - left - seen <= spare):
                pieces.append((n, gap + raw, "".join(lines)))
                room, last, finished = left, begin + len(markdown[begin:end].rstrip()), True
                continue
            finished = False
            for line in lines:
                gap = "\n\n" if pieces else ""
                size = _fit(line, room - len(gap))
                if size > 0:
                    pieces.append((n, gap + escape(line[:size]), line[:size]))
                    room -= len(pieces[-1][1])
                if size < len(line):
                    return pieces
        return pieces

    def changed(pieces: list[tuple[int, str, str]]) -> set[int]:
        """이어 놓았을 때 보이는 글이 달라진 덩어리들."""
        text = "".join(piece for _, piece, _ in pieces)
        starts = [0, *(m.end() for m in _LINE_BREAK_RE.finditer(text))]
        ends = list(itertools.accumulate(len(piece) for _, piece, _ in pieces))
        shown = [""] * len(pieces)
        for a, _, lines in _blocks(text):
            shown[bisect.bisect_right(ends, starts[a])] += "".join(lines)
        return {n for (n, _, want), got in zip(pieces, shown) if _letters(want) != _letters(got)}

    as_text: set[int] = set()
    for spare in (_UNSEEN_SHARE * limit, 0):  # 기호가 많아 이스케이프로 늘어난 글은 절반에 못 미칠 수 있다. 그때는 아껴서 다시 채운다
        pieces = fill(as_text, spare)
        rounds = 0
        while (wrong := changed(pieces)) and len(as_text) < len(blocks):
            # 보이는 글로 넣은 「[q]」가 함께 남은 링크 정의와 만나 링크가 됐으면, 정의가 남지 않게 모두 보이는 글로 넣는다
            rounds += 1
            as_text |= (wrong - as_text if rounds < _CUT_ROUNDS else set()) or set(range(len(blocks)))  # 되풀이에 한도를 둔다. 넘으면 모두 보이는 글로 넣는다
            pieces = fill(as_text, spare)
        if rest or sum(_shown_size(want) for _, _, want in pieces) * 2 >= limit:
            break
    whole = _letters(seen_text(markdown) or "")
    step = 1
    while pieces and not whole.startswith(_letters(seen_text("".join(piece for _, piece, _ in pieces)) or "")):  # 그래도 달라지면 뒤에서부터 물러난다
        del pieces[-step:]
        step *= 2
    return "".join(piece for _, piece, _ in pieces)


_HEADING_MARK_RE = re.compile(r"#{1,6} ")


def _restore(markdown: str, source: dict[str, int]) -> tuple[str, list[str]]:
    """원본 화면에서 한 줄로 보이던 글이 마크다운 문법으로 읽혀 사라진 덩어리를 보이는 글로 다시 넣은 글과, 다시 넣은 줄들.

    source는 원본 화면의 보이는 줄들(빈칸을 뺀 글자)과 그 줄이 나온 횟수다. 덩어리의 적힌 글자(이스케이프를 푼 것)가 원본의 한 줄과
    똑같은데 보이는 글이 그와 다르면, 원본의 글자를 문법으로 읽은 것이다. 링크 정의처럼 아예 보이지 않게 읽힌 줄도 같다. 그런 덩어리만
    문장부호를 모두 이스케이프해 다시 넣는다. 원본의 줄과 똑같지 않은 덩어리는 건드리지 않는다(변환기가 붙인 제목·목록 표시는 원본의
    글자가 아니다). 원본에 그 줄이 나온 횟수만큼만 되살린다(원본의 가로줄과 「---」라고 적힌 글을 가르기 위해서다. 앞에 나온 것부터 센다).
    """
    put: list[str] = []
    if _parser() is None or not source:
        return markdown, put
    plain = lambda line: " ".join(_MD_ESCAPE_RE.sub(r"\1", line).replace("\0", "").split())
    left = dict(source)

    def literal(raws: list[str]) -> list[tuple[str, str]] | None:
        """줄마다 (남길 앞머리 표시, 원본의 글자). 원본의 줄과 맞지 않으면 None."""
        whole = [plain(raw) for raw in raws if raw.strip()]
        if not whole:
            return None
        fits = lambda lines: all(left.get(_letters(line), 0) > 0 for line in lines) or left.get(_letters("".join(lines)), 0) > 0
        if fits(whole):
            return [("", line) for line in whole]
        out = []
        for raw in raws:
            if not raw.strip():
                continue
            mark = _LINE_MARK_RE.match(raw.lstrip())
            if not mark:
                return None
            out.append((raw[:len(raw) - len(raw.lstrip())] + mark[0], plain(raw.lstrip()[mark.end():])))
        return out if fits([line for _, line in out]) else None

    def spend(lines: list[str]) -> None:
        keys = [_letters(line) for line in lines]
        for key in keys if all(left.get(k, 0) > 0 for k in keys) else [_letters("".join(lines))]:
            left[key] = left.get(key, 0) - 1

    for round_ in range(3):  # 링크 정의를 글자로 되돌리면 그것을 가리키던 대괄호는 저절로 글자가 된다. 그 뒤에 남은 것을 다시 본다
        rows = _LINE_BREAK_RE.split(markdown)
        spans = [(a, min(b, len(rows)), "".join(lines)) for a, b, lines in _blocks(markdown)]
        covered = {n for a, b, _ in spans for n in range(a, b)}
        gaps, run = [], []  # 어느 덩어리에도 들지 않은 줄들: 링크 정의처럼 보이지 않게 읽힌 것
        for n in range(len(rows) + 1):
            if n < len(rows) and n not in covered and rows[n].strip():
                run.append(n)
            elif run:
                gaps.append((run[0], run[-1] + 1, ""))
                run = []
        changes = []
        for a, b, shown in sorted(gaps + spans):
            found = literal(rows[a:b])
            # 목록 번호는 보이는 글에 들어가고 글머리표는 들어가지 않는다. 앞머리 표시를 뗀 줄은 두 모양 가운데 하나와 같으면 그대로 보이는 것이다
            if found and _letters(shown) not in (_letters("".join(line for _, line in found)), _letters("".join(mark + line for mark, line in found))):
                spend([line for _, line in found])
                changes.append((a, b, found))
            elif round_ == 0 and left.get(_letters(shown), 0) > 0:
                left[_letters(shown)] -= 1  # 이미 그대로 보이는 줄은 원본의 그 줄이다. 그만큼은 되살릴 몫에서 뺀다(일부만 보이는 덩어리는 빼지 않는다)
        if not changes:
            break
        for a, b, found in reversed(changes):
            # 앞머리 표시를 남긴 줄은 제자리에(목록이 이어지게), 통째로 글자가 된 줄은 빈 줄로 띄워 넣는다. 덩어리 끝에 있던 빈 줄은 남긴다
            rows[a:b] = ["", *(x for mark, line in found for x in (mark + escape_all(line), ""))] if not found[0][0] else [*(mark + escape_all(line) for mark, line in found), ""]
            put[:0] = [line for _, line in found]
        markdown = re.sub(r"\n{3,}", "\n\n", "\n".join(rows)).strip("\n")
    return markdown, put


def restore_shown(markdown: str, source_lines) -> tuple[str, list[str]]:
    """한 화면을 글로 바꾼 결과에서, 원본 화면의 줄이 문법으로 읽혀 사라진 곳을 되살린다. 추출기 종류와 무관하게 이것 하나를 쓴다.

    되살리기는 할 수 있는 만큼만 한다. 되살리지 못한 것이 있어도 여기서는 알리지 않는다. 밖으로 나갈 말은 마지막에 shown_gap 하나가 정한다.
    """
    source: dict[str, int] = {}
    for line in source_lines:
        if line and line.strip():
            source[_letters(line)] = source.get(_letters(line), 0) + 1
    return _restore(markdown, source)


JOIN_SECONDS = 8.0  # 구역을 잇고 줄이는 데 쓰는 시간의 한도. 넘으면 문법을 살리지 않고 화면의 글자만 적는다
GAP_SECONDS = 8.0  # 끝난 글을 원본 화면과 견주는 데 쓰는 시간의 한도. 넘으면 「미확인」이다
_ONE_PUNCTUATION_RE = re.compile(r"[!-/:-@\[-`{-~]")


class Joined(NamedTuple):
    """따로 만든 구역들을 한 문서로 이은 결과."""
    parts: list[str]  # "\n\n"으로 이어 내보낼 구역들
    cut: set[int]  # 끝이 줄어든 구역의 번호
    plain: set[int]  # 문법을 버리고 화면의 글자만 적은 구역의 번호
    late: bool  # 시간 한도를 넘겨 모든 구역을 글자만 적었다


def _plain_cut(line: str, room: int) -> str:
    """문장부호를 모두 이스케이프했을 때 room 글자에 드는 line의 앞부분. 길이는 한 번 훑어 더해 가며 센다(글자마다 다시 이스케이프하지 않는다)."""
    size = 0
    for n, char in enumerate(line):
        size += 2 if _ONE_PUNCTUATION_RE.match(char) else 1
        if size > room:
            return line[:n].rstrip()
    return line


def _same_until(one: str, two: str) -> int:
    """두 글이 처음으로 달라지는 자리."""
    low, high = 0, min(len(one), len(two))
    while low < high:
        mid = (low + high + 1) // 2
        if one.startswith(two[:mid]):
            low = mid
        else:
            high = mid - 1
    return low


def join_sections(parts: list[str], limit: int | None = None, until: float | None = None) -> Joined:
    """따로 만든 마크다운 구역들을 빈 줄로 이어 한 문서로 낼 때, 구역이 서로 물리지 않게 한다. 구역을 잇는 하나뿐인 함수다.

    지키는 성질: 돌려준 구역들을 "\n\n"으로 이은 문서의 보이는 글 = 구역마다 혼자일 때의 보이는 글을 이은 것(줄인 구역은 그 앞부분).
    잇기 전에 구역마다 따로 화면 글로 바꿔 둔다. 이은 문서의 화면 글이 그것들을 이은 것과 다르면, 어긋남이 시작된 구역을 통째로
    「그 구역의 화면 글을 그대로 적은 평문」(줄마다 문장부호를 모두 이스케이프한 것)으로 바꾸고 다시 견준다. 조각만 고치지 않는다.
    그 구역이 이미 평문이면 앞 구역이 뒤를 물고 있는 것이므로(닫히지 않은 주석 따위) 앞 구역을 평문으로 바꾼다. 평문은 어떤 문법과도
    만나지 않으므로 구역 수만큼 되풀이하면 끝난다. 손대지 않은 구역은 한 글자도 바꾸지 않는다.
    limit를 주면, 이스케이프로 늘어난 문서가 limit와 처음 길이 가운데 큰 쪽을 넘을 때 평문 구역을 뒤에서부터 그만큼 줄인다.
    until(time.monotonic 값)을 넘기면 남은 구역을 모두 평문으로 적고 late로 알린다. 어떤 입력에도 끝난다.
    """
    parts = list(parts)
    cut: set[int] = set()
    plain: set[int] = set()
    if _parser() is None or not parts:
        return Joined(parts, cut, plain, False)
    one_line = lambda line: " ".join(line.replace("\0", "").split())
    late = lambda: until is not None and time.monotonic() > until
    room = None if limit is None else max(limit, len("\n\n".join(parts)))
    shown: list[list[str]] = []  # 구역마다, 혼자일 때 보이는 줄들
    for part in parts:
        shown.append([] if late() else [line for line in (one_line(line) for line, _ in _lines_of(_parser().parse(part))) if line])
    was_late = late()

    def write(n: int) -> None:
        plain.add(n)
        parts[n] = "\n\n".join(escape_all(line) for line in shown[n])

    if not was_late and len(parts) > 1:
        want = [_letters("".join(lines)) for lines in shown]
        ends = list(itertools.accumulate(map(len, want)))
        for _ in range(len(parts) + 1):
            if late():
                was_late = True
                break
            seen = _letters(seen_text("\n\n".join(parts)) or "")
            if seen == "".join(want):
                break
            at = min(bisect.bisect_right(ends, _same_until(seen, "".join(want))), len(parts) - 1)
            turn = next((n for n in range(at, -1, -1) if n not in plain), None)
            if turn is None:
                turn = next((n for n in range(len(parts)) if n not in plain), None)
            if turn is None:
                break
            write(turn)
    if was_late:
        for n in range(len(parts)):
            if n not in plain:
                if not shown[n]:  # 혼자일 때의 화면 글도 구하지 못했다. 적힌 글자를 줄마다 그대로 글자로 적는다
                    shown[n] = [line for line in (one_line(line) for line in _LINE_BREAK_RE.split(parts[n])) if line]
                write(n)
    over = 0 if room is None else len("\n\n".join(parts)) - room
    for n in sorted(plain, reverse=True):  # 이스케이프로 늘어난 만큼, 평문 구역을 뒤에서부터 줄인다
        if over <= 0:
            break
        before = len(parts[n])
        keep = max(before - over, 0)
        lines, size = [], 0
        for line in shown[n]:
            gap = 2 if lines else 0
            full = len(escape_all(line))
            if size + gap + full <= keep:
                lines.append(line)
                size += gap + full
                continue
            head = _plain_cut(line, keep - size - gap)
            if head:
                lines.append(head)
            break
        shown[n] = lines
        write(n)
        cut.add(n)
        over -= before - len(parts[n])
    return Joined(parts, cut, plain, was_late)


def join_parts(parts: list[str], limit: int | None = None) -> tuple[list[str], set[int]]:
    """join_sections의 구역들과 줄어든 구역만 받는 짧은 문."""
    joined = join_sections(parts, limit)
    return joined.parts, joined.cut


def closing_note(text: str, lines: list[str]) -> tuple[str, bool]:
    """도구가 붙이는 안내를 본문과 떨어진 평문으로 붙이고, 붙인 뒤 화면에 보이는지 확인한다.

    lines는 이미 escape를 지난 줄들이다. 본문 끝에 붙였는데 화면에 그대로 보이지 않으면(본문의 닫히지 않은 주석이나 코드가 뒤를 물었다)
    맨 앞에 붙인다. 안내가 화면에서 사라진 채 나가는 일이 없게 한다. 돌려주는 것: 글, 맨 앞에 붙였는가.
    """
    note = "\n".join(lines)
    wanted = _letters(seen_text(note) or "")
    at_end = f"{text}\n\n---\n{note}"
    if _parser() is None or _letters(seen_text(at_end) or "").endswith(wanted) and wanted:
        return at_end, False
    return f"{note}\n\n---\n\n{text}", True


class Captions(NamedTuple):
    """원본 화면에서 찾은 그림·표 설명. 글과 함께 마지막 단계까지 넘긴다."""
    ours: list[str]  # 본문의 설명. 글에 없으면 덧붙인다
    left: list[str]  # 본문 상자 밖, 마지막 본문 문단 뒤, 메뉴·머리말·꼬리말·곁글 안의 설명. 넣지 않고 알림으로 센다
    boxed: bool  # 본문 상자를 정했는가. 아니면 메뉴류 밖의 설명이 모두 ours에 있고, 덧붙이지 않는다


NO_CAPTIONS = Captions([], [], False)


def find_captions(body: str, raw_body: bytes, content_type: str) -> Captions:
    """원본 화면의 그림·표 설명 목록. body는 추출한 본문만이다(덧붙인 글을 넣지 않는다)."""
    if (content_type or "").lower().startswith(("text/plain", "application/pdf", "application/json")):
        return NO_CAPTIONS
    from .adapters import extractors
    return extractors.shown_captions(extractors._decode(raw_body, content_type), body)


class CaptionCount(NamedTuple):
    lost: int  # 본문의 설명인데 처음부터 글에 없는 것
    left: int  # 본문 구역 밖이라 넣지 않은 것
    cut: int  # 글에 있었는데 글자 한도로 잘려 나간 것


def count_captions(text: str, captions: Captions, before: str | None = None) -> CaptionCount:
    """나가는 글 text에 없는 설명의 수. 알림에 적는 수는 모두 여기서 정한다.

    text는 자르고 합친 뒤의 마지막 글(또는 그 글에서 이 화면이 차지한 부분)이다. 잘랐으면 before에 자르기 전의 글을 준다.
    """
    lost, left = lost_captions(text, captions.ours), lost_captions(text, captions.left)
    if before is None or before == text:
        return CaptionCount(len(lost), len(left), 0)
    lost_before, left_before = lost_captions(before, lost), lost_captions(before, left)
    return CaptionCount(len(lost_before), len(left_before), len(lost) + len(left) - len(lost_before) - len(left_before))


def _references_lost(markdown: str, raw_body: bytes, content_type: str) -> bool:
    """화면에 보이는 참고문헌 구역이 원본에 있는데 그 항목이 추출한 글에 남아 있지 않은가. 추출한 글의 제목은 보지 않는다."""
    from .adapters import extractors
    has_section, items = extractors.html_references(extractors._decode(raw_body, content_type))
    return has_section and not references_kept(markdown, items)


def _classify_json(text: str) -> Verdict:
    """끝까지 읽힌 JSON만 온다. 쓸 내용이 있는지를 본다."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return Verdict(STATUS_ORIGIN_ERROR, "json_invalid", stop_retrying=False)
    if data in (None, "") or data == {} or data == []:
        return Verdict(STATUS_UNVERIFIED, "json_empty", notice="내용이 비어 있음")
    if isinstance(data, dict) and (data.get("error") or data.get("errors") or data.get("success") is False or data.get("ok") is False):
        return Verdict(STATUS_UNVERIFIED, "json_error_body", notice="오류 응답일 수 있음")
    return Verdict(STATUS_RECEIVED, "plain_json")


_CAPTIONS_LOST_NOTICE = "그림·표 설명 일부가 생략됨"


def captions_left_notice(count: int) -> str | None:
    return f"본문 구역 밖 그림·표 설명 {count}개는 넣지 않음" if count else None


def captions_cut_notice(count: int) -> str | None:
    return f"글자 한도로 잘려 나간 그림·표 설명 {count}개" if count else None


def with_notice(v: Verdict, *more: str | None) -> Verdict:
    """판정은 그대로 두고 알림만 잇는다."""
    return dataclasses.replace(v, notice=" · ".join(filter(None, (v.notice, *more))) or None)


def classify(
    *,
    markdown: str,
    raw_body: bytes = b"",
    http_status: int = 200,
    url: str = "",
    content_type: str = "",
    min_chars: int = 200,
    truncated: bool = False,
    appendix: str = "",
) -> Verdict:
    """HTTP 상태·HTML 구조·추출 텍스트·잘림 여부를 종합해 6상태 중 하나로 확정한다.

    markdown은 추출한 본문만이다. 도구가 덧붙인 글(appendix)은 참고문헌과 그림·표 설명이 빠졌는지 볼 때만 쓰고,
    길이와 문구 판정에는 쓰지 않는다.
    화면에 보이는 그림·표 설명은 어느 것도 말없이 빠지지 않는다. 글에 있거나, 덧붙였거나, 알림에 적힌다.
    """
    captions = functools.cache(lambda: find_captions(markdown, raw_body or b"", content_type))
    count = functools.cache(lambda: count_captions(with_appendix(markdown, appendix), captions()))
    v = _classify(markdown, raw_body, http_status, url, content_type, min_chars, truncated, appendix, count)
    if v.status in FAILURE_STATUSES:
        return v
    lost, left, _ = count()
    v = dataclasses.replace(v, page_notice=v.notice, captions=captions())
    return with_notice(v, _CAPTIONS_LOST_NOTICE if lost and v.reason != "missing_captions" else None, captions_left_notice(left))


def _classify(markdown, raw_body, http_status, url, content_type, min_chars, truncated, appendix, count_captions) -> Verdict:
    # 1. HTTP 4xx/5xx 우선 분류
    if http_status in (401, 402, 403, 429):
        return Verdict(STATUS_BLOCKED, f"http_{http_status}", stop_retrying=True)
    if 400 <= http_status < 500:
        return Verdict(STATUS_ORIGIN_ERROR, f"http_{http_status}", stop_retrying=True)
    if http_status >= 500:
        return Verdict(STATUS_ORIGIN_ERROR, f"http_{http_status}", stop_retrying=False)

    vis = visible_text(markdown)
    n = len(vis)
    if n == 0:
        if (content_type or "").lower().startswith("application/json") and (raw_body or b"").strip():
            # 구조를 끝까지 읽지 못한 JSON은 안전하게 가릴 수 없어 본문을 싣지 않는다
            if truncated:
                return Verdict(STATUS_TOOL_ERROR, "json_truncated", stop_retrying=False)
            return Verdict(STATUS_ORIGIN_ERROR, "json_invalid", stop_retrying=False)
        return Verdict(STATUS_TOOL_ERROR, "empty_body", stop_retrying=False)

    low = vis.lower()
    raw_html = (raw_body or b"").decode("utf-8", errors="replace")
    raw_low = raw_html.lower()
    heading = _extract_heading_text(raw_html)
    prose_chars = _article_prose_chars(raw_html)
    has_article = bool(_ARTICLE_OR_MAIN_RE.search(raw_html))
    has_pw_input = ('type="password"' in raw_low) or ("type='password'" in raw_low)
    has_form = bool(_FORM_RE.search(raw_html))

    # 2. 명시적 차단 / 봇 거절 문구 (stop_retrying=True)
    if n < 2500:
        for m in SOFT_BLOCK_MARKERS:
            if m in low and not _is_quoted_in_prose(vis, m, raw_html):
                return Verdict(STATUS_BLOCKED, f"soft_block:{m}", stop_retrying=True)

    # 3. 로그인 벽 (비밀번호 입력 폼 또는 로그인 폼 + 실제 기사 본문 부족)
    if has_pw_input and not (has_article and prose_chars >= 600):
        return Verdict(STATUS_BLOCKED, "login_wall", stop_retrying=True)
    if (has_form or any(m in heading for m in ("sign in", "log in", "login", "로그인"))) and any(
        m in low for m in LOGIN_WALL_MARKERS
    ) and not (has_article and prose_chars >= 600):
        return Verdict(STATUS_BLOCKED, "login_wall", stop_retrying=True)

    # 4. 쿠키/동의 벽 (동의 문구 + 실제 기사 본문 부족)
    if any(m in low for m in CONSENT_WALL_MARKERS) and not (has_article and prose_chars >= 600):
        if not any(_is_quoted_in_prose(vis, m, raw_html) for m in CONSENT_WALL_MARKERS if m in low):
            return Verdict(STATUS_BLOCKED, "consent_wall", stop_retrying=True)

    # 5. HTTP 200 긴 404 안내 화면 (<title> 또는 <h1>에 404/Not Found가 명시되고 기사 본문 아님, 또는 짧은 404 본문)
    if heading and any(m in heading for m in SOFT_404_HEADING_MARKERS):
        if not (has_article and prose_chars >= 800):
            return Verdict(STATUS_ORIGIN_ERROR, "soft_404", stop_retrying=True)
    if n < 200 and any(m in low for m in ("404 page not found", "404 not found", "page not found", "페이지를 찾을 수 없", "존재하지 않는 페이지")):
        return Verdict(STATUS_ORIGIN_ERROR, "soft_404", stop_retrying=True)

    # 6. 도메인 주차·판매 화면 (길이와 무관하게 잡되, 인용 기사는 통과!)
    for m in PARKED_DOMAIN_MARKERS:
        if m in low:
            if not _is_quoted_in_prose(vis, m, raw_html):
                has_bp = any(c in low for c in PARKED_BOILERPLATE_CUES) or (m in heading) or (n < 400)
                if has_bp:
                    return Verdict(STATUS_ORIGIN_ERROR, f"domain_parked:{m}", stop_retrying=True)

    # 7. 로딩 껍데기 (짧은 텍스트)
    if n < 800:
        for m in LOADING_SHELL_MARKERS:
            if m in low and not _is_quoted_in_prose(vis, m, raw_html):
                return Verdict(STATUS_TOOL_ERROR, f"loading_shell:{m}", stop_retrying=False)

    # 8. 미리보기 / 유료 장벽 요약 (길이와 무관하게 잡되, 인용 기사는 통과!)
    for m in PREVIEW_CTA_MARKERS:
        if m in low and not _is_quoted_in_prose(vis, m, raw_html):
            return Verdict(STATUS_PARTIAL, "preview_only", notice="일부만 읽음 가능")

    # 9. DART 공시 목차 전용 뷰어
    if "dart.fss.or.kr" in (url or "").lower():
        if any(m in vis for m in DART_TOC_MARKERS) and n < 4000:
            return Verdict(STATUS_PARTIAL, "toc_only_dart", notice="일부만 읽음 가능", hint=DART_HINT)

    # 10. 일반 목차 전용 뷰어 + iframe
    if "<iframe" in raw_low and n < 2500:
        if any(m in low for m in ("현재목차", "전체문서", "문서목차", "table of contents")):
            return Verdict(STATUS_PARTIAL, "toc_only_viewer", notice="일부만 읽음 가능")

    # 11. 바이트 상한 잘림 -> 무조건 「일부」
    if truncated:
        return Verdict(STATUS_PARTIAL, "truncated_max_bytes", notice="일부만 읽음 가능")

    ct_low = (content_type or "").lower()
    if ct_low.startswith("application/json"):
        return _classify_json(markdown)

    # 12. iframe + 짧은 본문 또는 min_chars 미만 -> 「일부」
    if "<iframe" in raw_low and n < 500:
        return Verdict(STATUS_PARTIAL, "iframe_short_body", notice="일부만 읽음 가능")
    if n < min_chars:
        return Verdict(STATUS_PARTIAL, "short_body", notice="일부만 읽음 가능")

    # 13. 받음 vs 미확인: 구조적·문장 근거가 있으면 받은 것으로 보고 마지막 견줌에 넘긴다. 근거가 부족하면 「미확인」
    if ct_low.startswith(("text/plain", "application/pdf")):
        return Verdict(STATUS_RECEIVED, "plain_or_pdf")
    if has_article or prose_chars >= min_chars or n >= 400:
        # 줄 평균 길이가 지나치게 짧아 메뉴 나열만 의심되는 경우(article 태그 없고 400~1200자) 미확인으로 낮춘다
        lines = [ln.strip() for ln in vis.splitlines() if ln.strip()]
        avg_len = (sum(len(ln) for ln in lines) / len(lines)) if lines else 0
        if (not has_article) and prose_chars < min_chars and n < 1200 and len(lines) >= 12 and avg_len < 16:
            return Verdict(STATUS_UNVERIFIED, "menu_heavy_unverified", notice="본문 완전성 미확인")
        if _references_lost(with_appendix(markdown, appendix), raw_body or b"", content_type):
            return Verdict(STATUS_PARTIAL, "missing_references", notice="참고문헌 등 뒤쪽 일부 섹션이 생략됨")
        if count_captions().lost:
            return Verdict(STATUS_PARTIAL, "missing_captions", notice=_CAPTIONS_LOST_NOTICE)
        link_verdict = _check_incomplete_links(markdown, url)
        if link_verdict is not None:
            return link_verdict
        return Verdict(STATUS_RECEIVED, "body_received")

    return Verdict(STATUS_UNVERIFIED, "insufficient_structure_evidence", notice="본문 완전성 미확인")
