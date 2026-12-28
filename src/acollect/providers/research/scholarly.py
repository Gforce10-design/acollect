"""논문 서지·공개본 위치 공급자 4개(키 없는 공개 API).

호출은 공통 층(providers/_http.py: 오류 구분·재시도·호출 간격)을 거친다. 요청에는 정직한 도구 이름만 붙인다. Unpaywall이 요구하는 연락처는 ACOLLECT_OA_EMAIL 또는 일반 주소.
결과는 원천 응답에서 쓸 칸만 골라 돌려준다(원천 주소는 source에 남는다).
"""
from __future__ import annotations

import os
import urllib.parse

from .._http import ProviderHTTPError, answered, get_json

DEFAULT_EMAIL = "acollect-tool@example.org"

# 공급원별 정책(2026-12-19 공식 안내 확인). 무료 호출·공개 열람·본문 저장/재배포는 따로 판단한다.
POLICY = {
    "openalex": {"auth": "키 없음(네트워크당 하루 $0.10 예산, 단건 조회 0원). 무료 키는 예산 10배",
                 "rate": "키 없이 초당 10건(IP 기준), 429면 다시 묻지 않음", "min_interval": 0.15,
                 "data_license": "CC0(메타데이터)", "fulltext": "본문 없음. 위치별 license는 원문 이용 조건",
                 "source": "https://help.openalex.org/api/authentication/"},
    "unpaywall": {"auth": "키 없음, email 변수 필수(ACOLLECT_OA_EMAIL, 없으면 예시 주소)",
                  "rate": "하루 10만 건 이하 권장", "min_interval": 0.2,
                  "data_license": "메타데이터 무료 제공", "fulltext": "위치만 알려 줌. 본문 이용은 각 위치의 license·version",
                  "source": "https://unpaywall.org/products/api"},
    "crossref": {"auth": "키 없음(공개 풀). mailto를 주면 정중 풀(이 도구는 보내지 않아 공개 풀)",
                 "rate": "공개 풀 DOI 조회 초당 5건·동시 1건, 검색 초당 1건", "min_interval": 0.25,
                 "data_license": "메타데이터는 대부분 저작권 없음(초록은 예외 있음)", "fulltext": "본문 없음",
                 "source": "https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/"},
    "europepmc": {"auth": "키 없음", "rate": "공식 수치 없음. 운영진 2020년 글: 초당 10건·분당 500건 제한",
                  "min_interval": 0.2, "data_license": "검색 메타데이터",
                  "fulltext": "공개(OA) 부분집합만 본문 XML. 저작권은 남고 CC 등 license를 따른다. 비OA 내용 자동 대량 내려받기 금지",
                  "source": "https://europepmc.org/RestfulWebService"},
}


def _get_json(key: str, url: str, params: dict | None = None) -> dict:
    return get_json(url, params, min_interval=POLICY[key]["min_interval"])


def _doi(options: dict) -> str:
    d = options["doi"].strip()
    for pre in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if d.lower().startswith(pre):
            d = d[len(pre):]
    if not d.startswith("10."):
        raise ValueError(f"DOI 형식 아님: {options['doi']}")
    return d


def pick_openalex(w: dict) -> dict:
    oa = w.get("open_access") or {}
    return {
        "title": w.get("title"), "year": w.get("publication_year"), "type": w.get("type"),
        "doi": w.get("doi"), "ids": w.get("ids"), "cited_by": w.get("cited_by_count"),
        "authors": [((a.get("author") or {}).get("display_name")) for a in (w.get("authorships") or [])][:20],
        "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
        "is_oa": oa.get("is_oa"), "oa_status": oa.get("oa_status"), "oa_url": oa.get("oa_url"),
        "locations": [{"source": (l.get("source") or {}).get("display_name"), "is_oa": l.get("is_oa"),
                       "pdf_url": l.get("pdf_url"), "landing": l.get("landing_page_url"),
                       "license": l.get("license"), "version": l.get("version")}
                      for l in (w.get("locations") or [])],
    }


def pick_unpaywall(d: dict) -> dict:
    return {
        "title": d.get("title"), "year": d.get("year"), "journal": d.get("journal_name"),
        "is_oa": d.get("is_oa"), "oa_status": d.get("oa_status"),
        "locations": [{"host_type": l.get("host_type"), "version": l.get("version"), "license": l.get("license"),
                       "pdf_url": l.get("url_for_pdf"), "landing": l.get("url_for_landing_page")}
                      for l in (d.get("oa_locations") or [])],
    }


def pick_crossref(m: dict) -> dict:
    msg = m.get("message") or {}
    issued = ((msg.get("issued") or {}).get("date-parts") or [[None]])[0]
    return {
        "title": (msg.get("title") or [None])[0], "container": (msg.get("container-title") or [None])[0],
        "publisher": msg.get("publisher"), "type": msg.get("type"), "issued": issued,
        "authors": [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in (msg.get("author") or [])][:20],
        "license": [l.get("URL") for l in (msg.get("license") or [])],
        "references": msg.get("references-count"), "cited_by": msg.get("is-referenced-by-count"),
    }


def pick_europepmc(r: dict) -> dict:
    hits = (r.get("resultList") or {}).get("result") or []
    return {"count": r.get("hitCount"), "results": [
        {"id": h.get("id"), "source": h.get("source"), "pmid": h.get("pmid"), "pmcid": h.get("pmcid"),
         "doi": h.get("doi"), "title": h.get("title"), "year": h.get("pubYear"),
         "journal": h.get("journalTitle"), "is_open_access": h.get("isOpenAccess") == "Y"} for h in hits]}


def _openalex(o):
    return pick_openalex(_get_json("openalex", f"https://api.openalex.org/works/doi:{urllib.parse.quote(_doi(o))}"))


def _unpaywall(o):
    email = os.environ.get("ACOLLECT_OA_EMAIL") or DEFAULT_EMAIL
    return pick_unpaywall(_get_json("unpaywall", f"https://api.unpaywall.org/v2/{urllib.parse.quote(_doi(o))}", {"email": email}))


def _crossref(o):
    return pick_crossref(_get_json("crossref", f"https://api.crossref.org/works/{urllib.parse.quote(_doi(o))}"))


def _openalex_search(o):
    """OpenAlex 논문 키워드 검색."""
    size = max(1, min(int(o.get("limit", 10)), 50))
    raw = _get_json("openalex", "https://api.openalex.org/works", {"search": o["query"], "per-page": size})
    hits = raw.get("results") or []
    return {
        "count": (raw.get("meta") or {}).get("count", len(hits)),
        "results": [
            {
                "id": w.get("id"),
                "source": "openalex",
                "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
                "title": w.get("title"),
                "year": str(w.get("publication_year") or ""),
                "journal": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
                "cited_by": w.get("cited_by_count"),
                "is_open_access": bool((w.get("open_access") or {}).get("is_oa")),
            }
            for w in hits
        ],
    }


def _europepmc(o):
    size = max(1, min(int(o.get("limit", 10)), 50))
    epmc = pick_europepmc(_get_json("europepmc", "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                                    {"query": o["query"], "format": "json", "resultType": "lite", "pageSize": size}))
    # OpenAlex 병행 보강: EuropePMC 결과가 비었거나 질의 핵심어(대문자 약어 포함) 미적중 시 OpenAlex 합산
    if o.get("openalex_fallback", True):
        q_terms = [t.lower() for t in o["query"].split() if len(t) >= 4 and ":" not in t]
        top_titles = " ".join((r.get("title") or "").lower() for r in (epmc.get("results") or [])[:3])
        acronyms = [t.lower() for t in o["query"].split() if t.isupper() and len(t) >= 4]
        missing_acronym = any(a not in top_titles for a in acronyms)
        if not epmc.get("results") or missing_acronym:
            try:
                oa = _openalex_search({"query": o["query"], "limit": size})
                seen_dois = {(r.get("doi") or "").lower() for r in (epmc.get("results") or []) if r.get("doi")}
                merged = list(epmc.get("results") or [])
                for w in oa.get("results") or []:
                    d = (w.get("doi") or "").lower()
                    if d and d in seen_dois:
                        continue
                    if d:
                        seen_dois.add(d)
                    merged.append(w)
                # 질의 핵심어·약어가 제목에 들어간 논문을 앞으로 정렬
                def _score(item):
                    tl = (item.get("title") or "").lower()
                    return (
                        sum(5 for a in acronyms if a in tl)
                        + sum(1 for t in q_terms if t in tl)
                    )
                merged.sort(key=_score, reverse=True)
                epmc["results"] = merged[:size]
                epmc["openalex_merged"] = True
            except ProviderHTTPError as e:  # 곁들이는 검색이 실패해도 받은 것은 낸다
                epmc["not_received"] = {"what": "OpenAlex 검색", "reason": str(e)} | answered(e)
            except Exception:
                pass
    return epmc


DOI_IN = {"doi": {"type": "string", "required": True, "description": "DOI(10.… 또는 doi.org 주소)"}}

PROVIDERS = [
    {"id": "research.openalex.work", "category": "research", "cost": "free", "policy": POLICY["openalex"],
     "title": "OpenAlex 논문 서지·공개본 위치", "description": "DOI로 제목·저자·인용 수·공개 여부·저장소 사본 위치(openalex)",
     "inputs": DOI_IN, "outputs": "서지·공개 여부·위치 목록(이용 허락·판)", "source": "https://api.openalex.org/works",
     "run": _openalex, "example": {"doi": "10.1016/j.drudis.2024.104009"}},
    {"id": "research.unpaywall.doi", "category": "research", "cost": "free", "policy": POLICY["unpaywall"],
     "title": "Unpaywall 공개 PDF 위치", "description": "DOI로 합법 공개본(PDF·저장소) 위치와 이용 허락(unpaywall)",
     "inputs": DOI_IN, "outputs": "공개 여부·위치 목록", "source": "https://api.unpaywall.org/v2",
     "run": _unpaywall, "example": {"doi": "10.1016/j.drudis.2024.104009"}},
    {"id": "research.crossref.work", "category": "research", "cost": "free", "policy": POLICY["crossref"],
     "title": "Crossref 논문 서지", "description": "DOI로 출판사 등록 서지·이용 허락·참고문헌 수(crossref doi-org)",
     "inputs": DOI_IN, "outputs": "서지·이용 허락 주소", "source": "https://api.crossref.org/works",
     "run": _crossref, "example": {"doi": "10.1016/j.drudis.2024.104009"}},
    {"id": "research.openalex.search", "category": "research", "cost": "free", "policy": POLICY["openalex"],
     "title": "OpenAlex 논문 키워드 찾기", "description": "낱말·주제로 전 분야 논문 검색(openalex search)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말"},
                "limit": {"type": "integer", "required": False, "description": "결과 수(1~50, 기본 10)"}},
     "outputs": "논문 목록(DOI·제목·연도·인용수·공개 여부)", "source": "https://api.openalex.org/works",
     "run": _openalex_search, "example": {"query": "MELLODDY federated learning drug discovery"}},
    {"id": "research.europepmc.search", "category": "research", "cost": "free", "policy": POLICY["europepmc"],
     "title": "Europe PMC 생명과학 논문 찾기", "description": "낱말·DOI·PMID로 PubMed·PMC 논문 찾기(europepmc pubmed)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말(예: DOI:\"10.…\")"},
                "limit": {"type": "integer", "required": False, "description": "결과 수(1~50, 기본 10)"}},
     "outputs": "논문 목록(PMID·PMCID·공개 여부)", "source": "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
     "run": _europepmc, "example": {"query": "DOI:\"10.1016/j.drudis.2024.104009\""}},
]
