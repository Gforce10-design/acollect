"""공개된 정식 HTTP 경로 두 개: DART 전자공시 뷰어, PubMed 번호의 Europe PMC 공개 API.

- 모든 외부 요청은 transport.request()와 netguard를 거치고, 정해진 호스트의 https만 쓰며 다른 곳으로 옮겨 가지 않는다.
- 요청한 접수번호·논문 번호와 응답의 번호가 같을 때만 결과로 낸다.
- 브라우저나 차단 우회 장치를 쓰지 않는다. 거절 화면이 보이면 그 자리에서 멈춘다.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse

from .. import netguard, policy, transport, verdict
from . import Blocked, FetchResult, NotApplicable, RefusedStop, Unavailable, get, register

DART_HOST = "dart.fss.or.kr"
DART_MIN_INTERVAL = 0.25   # 모든 요청 사이에 쉬는 시간(초)
DART_MAX_SECTIONS = 12     # 부르는 구역 수의 한도. 실패한 것도 센다
DART_MAX_CHARS = 60_000
EPMC_HOST = "www.ebi.ac.uk"
UA = "acollect/0.1 (personal research tool)"  # 이름표가 없으면 DART가 연결을 끊는다

_NODE_SPLIT_RE = re.compile(r"var\s+node\d+\s*=\s*\{\s*\};")
_FIELD_RE = re.compile(r"""node\d+\[['"](text|rcpNo|dcmNo|eleId|offset|length|dtd)['"]\]\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_PMID_PATH_RE = re.compile(r"/(?:pubmed/)?(\d{1,9})/?")
_TAG_RE = re.compile(r"<[^>]+>")


def _ask(host: str, path: str, params: dict, tag: str, timeout: int, max_bytes: int, deny_hosts, requester):
    url = f"https://{host}{path}?{urllib.parse.urlencode(params)}"
    try:
        resp = (requester or transport.request)(
            url, timeout=timeout, max_bytes=max_bytes, deny_hosts=deny_hosts, headers={"User-Agent": UA},
            require_https=True, allowed_exact_host=host, allow_redirects=False, engine_tag=tag,
        )
    except (Blocked, Unavailable, policy.Denied):
        raise
    except Exception as e:
        raise Unavailable(f"{tag}: 연결 실패({type(e).__name__})") from None
    if resp.final_url != netguard.sanitize_url(url):  # 호스트만이 아니라 문서·구역 번호까지 같은 주소여야 한다
        raise Unavailable(f"{tag}: 답한 주소가 요청한 주소와 다름")
    return resp


def parse_dart_toc(html: str) -> tuple[list[dict], int]:
    """(구역 목록, 값이 모자라거나 이상해서 읽지 못한 구역 수)"""
    nodes, bad = [], 0
    for chunk in _NODE_SPLIT_RE.split(html or "")[1:]:
        f = {k: (a or b).strip() for k, a, b in _FIELD_RE.findall(chunk)}
        numbers = all(re.fullmatch(r"\d{1,14}", f.get(k, "")) for k in ("rcpNo", "dcmNo", "eleId", "offset", "length"))
        if not numbers or not f.get("dtd") or int(f["length"]) == 0:
            bad += 1
            continue
        nodes.append({**f, "text": f.get("text") or f"구역 {f['eleId']}", "offset": int(f["offset"]), "length": int(f["length"])})
    return nodes, bad


def dedupe_dart_sections(nodes: list[dict]) -> list[dict]:
    """같은 문서(dcmNo) 안에서 다른 구역의 범위에 통째로 들어가는 구역을 뺀다. 순서는 목차 그대로."""
    def inside(a: dict, b: dict) -> bool:
        return a["dcmNo"] == b["dcmNo"] and b["offset"] <= a["offset"] and a["offset"] + a["length"] <= b["offset"] + b["length"]
    return [n for i, n in enumerate(nodes)
            if not any(inside(n, o) and (not inside(o, n) or j < i) for j, o in enumerate(nodes) if j != i)]


def _section_text(resp, url: str, source: list | None = None) -> tuple[str, verdict.Verdict, list[str]]:
    """화면 하나를 글로 바꾸고 판정과, 추출기가 넣은 글자의 목록을 함께 준다. 거절 화면이면 전체를 멈추고, 오류 화면이나 빈 화면이면 빈 글.

    source를 주면 [원본 화면의 줄들, 화면을 통째로 바꿨는가]를 거기에 적는다. 마지막에 끝난 글과 견줄 원본이다."""
    ctype = resp.content_type or "text/html"
    md = appendix = ""
    inserted: list[str] = []
    for name in ("markdownify", "html_text"):
        try:
            doc = get("extract", name)(resp.body, url, ctype)
            md, appendix, inserted = (doc.get("markdown") or "").strip(), doc.get("appendix") or "", list(doc.get("inserted") or ())
            if source is not None:
                source[:] = [list(doc.get("source") or ()), bool(doc.get("whole"))]
        except Exception:
            continue
        if md:
            break
    v = verdict.classify(markdown=md, raw_body=resp.body, http_status=resp.status, content_type=ctype, min_chars=1,
                         appendix=appendix)
    if v.status == verdict.STATUS_BLOCKED:
        raise RefusedStop(f"dart_viewer: 화면이 접근 거절({v.reason})")
    return "" if v.status in verdict.FAILURE_STATUSES else verdict.with_appendix(md, appendix), v, inserted


@register("fetch", "dart_viewer")
def fetch_dart_viewer(url: str, timeout: int = 30, max_bytes: int = 20_000_000, deny_hosts=(), *, requester=None,
                      min_interval: float = DART_MIN_INTERVAL, max_sections: int = DART_MAX_SECTIONS,
                      max_chars: int = DART_MAX_CHARS) -> FetchResult:
    parsed = netguard.parse_http_url(url)
    if parsed is None or parsed.host != DART_HOST or parsed.path != "/dsaf001/main.do":
        raise NotApplicable("DART main.do 주소가 아님")
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    want = dict(pairs)
    rcp, dcm = want.get("rcpNo", ""), want.get("dcmNo")
    # 접수번호 하나와 문서 번호 하나까지만 안다. 그 밖의 지정이 붙은 주소를 넓혀 읽지 않는다.
    if len(want) != len(pairs) or set(want) - {"rcpNo", "dcmNo"} or not re.fullmatch(r"[0-9]{14}", rcp) \
            or (dcm is not None and not re.fullmatch(r"[0-9]{1,14}", dcm)):
        raise NotApplicable("DART 접수번호·문서 번호만 적힌 주소가 아님")

    def ask(path: str, params: dict):
        return _ask(DART_HOST, path, params, "dart_viewer", timeout, max_bytes, deny_hosts, requester)

    main = ask("/dsaf001/main.do", want)
    if main.status != 200 or not main.body:
        raise Unavailable(f"DART 목차 화면 수신 실패(HTTP {main.status})")
    _section_text(main, main.final_url)  # 목차가 보여도 거절 화면이면 여기서 전체를 멈춘다
    nodes, bad = parse_dart_toc(main.body.decode("utf-8", errors="replace"))
    if not nodes:
        raise Unavailable("DART 목차 구역 정보 없음")
    if any(n["rcpNo"] != rcp for n in nodes):
        raise Unavailable("DART 목차에 요청과 다른 접수번호가 있음")
    if dcm is not None and any(n["dcmNo"] != dcm for n in nodes):
        raise Unavailable("DART 목차에 요청과 다른 문서 번호가 있음")
    sections = dedupe_dart_sections(nodes)

    parts, room = [], max_chars
    cut, failed, left = [], [], []
    pages: list[tuple[str, str, verdict.Captions]] = []  # 넣은 구역마다 이름, 자르기 전의 글, 원본에서 찾은 설명
    put: list[list[str]] = []  # 넣은 구역마다, 도구가 넣은 글자(제목과 추출기가 넣은 것)를 넣은 순서대로
    said: dict[str, int] = {}  # 구역 판정의 알림과 그 구역 수
    screens: list[list] = []  # 넣은 구역마다 [원본 화면의 줄들, 화면을 통째로 바꿨는가]
    for i, sec in enumerate(sections):
        if i >= max_sections or room <= 0:
            left = [s["text"] for s in sections[i:]]
            break
        time.sleep(min_interval)
        try:
            resp = ask("/report/viewer.do", {k: sec[k] for k in ("rcpNo", "dcmNo", "eleId", "offset", "length", "dtd")})
        except Blocked:
            raise
        except Unavailable:
            failed.append(sec["text"])
            continue
        screen: list = []
        md, v, inserted = _section_text(resp, f"https://{DART_HOST}/report/viewer.do", screen)
        if not md:
            failed.append(sec["text"])
            continue
        names: list[str] = []
        block = f"## {verdict.put(sec['text'], names, md)}\n\n{md}"
        if resp.truncated or len(block) > room:
            cut.append(sec["text"])
        if v.page_notice:
            said[v.page_notice] = said.get(v.page_notice, 0) + 1
        parts.append(verdict.cut_text(block, room))
        pages.append((sec["text"], block, v.captions or verdict.NO_CAPTIONS))
        put.append(names + inserted)
        screens.append(screen or [[], False])
        room -= len(block)
    if not parts:
        raise Unavailable("DART 본문 구역을 하나도 받지 못함")

    # 구역은 따로 만든 글이다. 한 문서로 이어도 구역마다 보이는 글이 같도록 고친다(한 구역의 링크 정의가 다른 구역의 대괄호를 지우지 않게)
    # 넣은 글자는 조각이 아니라 합친 글에서 견준다. 자르기 전의 글과 자른 뒤의 글을 각각 본다
    # 잇고 줄이는 일 전체에 시간 한도를 둔다. 넘으면 문법을 살리지 않고 화면의 글자만 적어 내보낸다
    until = time.monotonic() + verdict.JOIN_SECONDS
    changed = 0
    late = False
    if cut:
        uncut = verdict.join_sections([before for _, before, _ in pages], until=until)
        late = uncut.late
        changed += verdict.inserted_lost("\n\n".join(uncut.parts), [x for items in put for x in items]) or 0
    joined = verdict.join_sections(parts, max_chars, until)
    parts, squeezed, late = joined.parts, joined.cut, late or joined.late
    cut += [name for n, (name, _, _) in enumerate(pages) if n in squeezed and name not in cut]
    inserted = [x for (name, _, _), items in zip(pages, put) if name not in cut for x in items]  # 잘린 구역의 글자는 자르기 전의 글에서 보았다
    changed += verdict.inserted_lost("\n\n".join(parts), inserted) or 0

    # 자르기가 모두 끝난 뒤, 실제로 나가는 글을 놓고 한 번 센다
    counts = [verdict.count_captions(part, captions, before) for part, (_, before, captions) in zip(parts, pages)]
    uncaptioned = [name for (name, _, _), n in zip(pages, counts) if n.lost]
    gaps = [f"{label}: {', '.join(names)}" for label, names in
            (("중간에 잘린 구역", cut), ("받지 못한 구역", failed), ("부르지 않은 구역", left),
             ("그림·표 설명이 빠진 구역", uncaptioned)) if names]
    if bad:
        gaps.append(f"목차에서 읽지 못한 구역: {bad}개")
    if main.truncated:
        gaps.append("목차 화면이 잘려 구역이 더 있을 수 있음")
    if changed:
        gaps.append(f"{verdict.INSERTED_CHANGED_NOTICE}: {changed}곳")  # 고치지 못했다. 말없이 내보내지 않는다
    if late:
        gaps.append(verdict.LATE_NOTICE)
    text = "\n\n".join(parts)
    if gaps:
        notes: list[str] = []
        lines = [verdict.put(f"[일부만 읽음: {len(sections)}개 구역 중 {len(parts)}개]", notes, text), *("- " + verdict.put(g, notes, text) for g in gaps)]
        text, at_front = verdict.closing_note(text, lines)  # 안내가 본문의 닫히지 않은 문법에 물려 화면에서 사라지지 않게 한다
        inserted = notes + inserted if at_front else inserted + notes
    # 끝난 글과 견줄 원본 화면: 넣은 구역들의 줄을 순서대로. 잘린 구역이 있으면 줄이 빠지는 것이 당연하므로 통째 견줌은 하지 않는다
    source = [line for lines, _ in screens for line in lines]
    return FetchResult(
        url=url, final_url=main.final_url, status=200, body=text.encode("utf-8"),
        content_type="text/plain; charset=utf-8", engine="dart_viewer", truncated=bool(gaps), final_partial=True, inserted=tuple(inserted),
        source=tuple(source), source_whole=not gaps and all(whole for _, whole in screens),
        notice=" · ".join(filter(None, [*(f"구역 {n}개: {text}" for text, n in said.items()), verdict.captions_left_notice(sum(n.left for n in counts)),
                                        verdict.captions_cut_notice(sum(n.cut for n in counts))])) or None,
        headers={"oa_source": "dart_viewer", "oa_rcp_no": rcp, "oa_dcm_no": dcm or "", "oa_sections_total": str(len(sections)),
                 "oa_sections_received": str(len(parts)), "oa_sections_cut": str(len(cut)),
                 "oa_sections_failed": str(len(failed)), "oa_sections_not_requested": str(len(left)),
                 "oa_sections_unreadable": str(bad)},
    )


def extract_pmid(url: str) -> str | None:
    parsed = netguard.parse_http_url(url)
    if parsed is None:
        return None
    old = parsed.host in ("www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov") and parsed.path.startswith("/pubmed/")
    if parsed.host != "pubmed.ncbi.nlm.nih.gov" and not old:
        return None
    m = _PMID_PATH_RE.fullmatch(parsed.path)
    return m.group(1).lstrip("0") or None if m else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", value)).strip() if isinstance(value, str) else ""


@register("fetch", "pubmed_epmc")
def fetch_pubmed_epmc(url: str, timeout: int = 30, max_bytes: int = 20_000_000, deny_hosts=(), *, requester=None) -> FetchResult:
    pmid = extract_pmid(url)
    if not pmid:
        raise NotApplicable("PubMed 번호 주소가 아님")
    params = {"query": f"EXT_ID:{pmid} AND SRC:MED", "format": "json", "resultType": "core", "pageSize": "1"}
    resp = _ask(EPMC_HOST, "/europepmc/webservices/rest/search", params, "pubmed_epmc", timeout, max_bytes, deny_hosts, requester)
    if resp.status != 200 or not resp.body or resp.truncated:
        raise Unavailable(f"Europe PMC 응답을 온전히 받지 못함(HTTP {resp.status})")
    try:
        data = json.loads(resp.body.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise Unavailable("Europe PMC 응답이 JSON이 아님") from None
    hits = _dict(_dict(data).get("resultList")).get("result")
    hit = _dict(hits[0]) if isinstance(hits, list) and hits else {}
    if hit.get("source") != "MED" or str(hit.get("id")) != pmid or str(hit.get("pmid", pmid)) != pmid:
        raise Unavailable(f"Europe PMC에 요청한 논문이 없거나 다른 논문이 옴(PMID:{pmid})")
    title, abstract = _text(hit.get("title")), _text(hit.get("abstractText"))
    if not title:
        raise Unavailable(f"Europe PMC 제목이 비어 있음(PMID:{pmid})")
    journal = _text(_dict(_dict(hit.get("journalInfo")).get("journal")).get("title"))
    facts = (("저자", _text(hit.get("authorString"))), ("학술지", journal), ("연도", _text(hit.get("pubYear"))), ("DOI", _text(hit.get("doi"))))
    inserted: list[str] = []
    lines = [f"# {verdict.put(title, inserted)}", "", f"- 받은 곳: Europe PMC 공개 API (PMID {pmid})"] + [f"- {k}: {verdict.put(v, inserted)}" for k, v in facts if v]
    lines += ["", "> 이 결과는 서지와 초록이며 논문 전문이 아닙니다.", "", "## 초록", "", verdict.put(abstract, inserted) or "(초록 없음)"]
    return FetchResult(
        url=url, final_url=resp.final_url, status=200, body="\n".join(lines).encode("utf-8"),
        content_type="text/plain; charset=utf-8", engine="pubmed_epmc", truncated=True, final_partial=True, inserted=tuple(inserted),
        headers={"oa_source": "europepmc_api", "oa_pmid": pmid, "oa_scope": "abstract_only" if abstract else "metadata_only"},
    )
