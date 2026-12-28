"""SEC EDGAR 공급자 4개(열쇠 없음): 전문 검색, 회사 최근 공시, XBRL 수치, 문서 본문.

SEC는 자동 요청의 이름표에 연락처를 적어 달라고 한다. 우리는 연락처를 보내지 않으므로 거절되면 그 까닭을 그대로 낸다.
"""
from __future__ import annotations

from ... import netguard
from .._gate import fetch, fetch_json, html_to_text, limit_in, need, reading, text_in
from .._http import ProviderHTTPError

WEB, API, SEARCH = "www.sec.gov", "data.sec.gov", "efts.sec.gov"
POLICY = {
    "auth": "열쇠 없음. 이름표에 연락처를 권하지만 보내지 않음(거절되면 까닭을 냄)", "rate": "초당 10건 이하(넘으면 한동안 막힘)",
    "min_interval": 0.12, "hosts": (WEB, API, SEARCH), "robots_checked": (WEB, SEARCH),
    "robots": "www.sec.gov(문서·목록 파일)와 efts.sec.gov(전문 검색 화면의 뒷문)는 확인함. data.sec.gov는 설명서가 있는 공식 API라 확인하지 않음",
    "data_license": "EDGAR 색인·메타데이터는 공개 자료. 공시 본문 저작권은 제출 회사 몫",
    "fulltext": "전문 검색은 2001년 이후 전자 공시", "source": "https://www.sec.gov/os/accessing-edgar-data",
}
MAX_TEXT = 2_000_000
_FORMS = r"[A-Za-z0-9 /.\-]+(,[A-Za-z0-9 /.\-]+)*"
_DAY = r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])"


def _cik(o: dict) -> str:
    """cik(숫자) 또는 ticker → 10자리 CIK. ticker면 SEC 목록을 한 번 더 받는다."""
    if o.get("cik"):
        return text_in(o, "cik", r"[0-9]{1,10}", "숫자 10자리까지").zfill(10)
    if not o.get("ticker"):
        raise ValueError("cik 또는 ticker 가운데 하나가 필요합니다")
    ticker = text_in(o, "ticker", r"[A-Za-z0-9.\-]{1,12}", "예: AAPL").upper()
    table = fetch_json(POLICY, f"https://{WEB}/files/company_tickers.json")
    with reading():
        if not table:
            raise ProviderHTTPError("bad_response", "SEC 티커 목록이 비어 있음", 200)
        for row in table.values():
            if str(row["ticker"]).upper() == ticker:
                return str(int(row["cik_str"])).zfill(10)
    raise ProviderHTTPError("not_found", f"SEC 목록에 없는 티커: {ticker}", 200)


def _forms(o: dict) -> list[str]:
    return [f.strip() for f in text_in(o, "forms", _FORMS, "예: 10-K,10-Q").split(",")] if o.get("forms") else []


def _filing_url(cik: str, accession: str, document: str) -> str | None:
    cik = cik.lstrip("0")
    return f"https://{WEB}/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}" if cik and accession and document else None


def pick_fulltext(r: dict, limit: int) -> dict:
    hits = need(r, "hits", dict)
    rows = []
    for h, _ in zip(need(hits, "hits"), range(limit)):
        s, document = need(h, "_source", dict), h["_id"].split(":", 1)[-1]
        rows.append({"form": s.get("form") or s.get("file_type"), "filed": s.get("file_date"), "period": s.get("period_ending"),
                     "names": s.get("display_names"), "accession": s.get("adsh"), "document": document,
                     "url": _filing_url((s.get("ciks") or [""])[0], s.get("adsh") or "", document)})
    return {"total": (hits.get("total") or {}).get("value"), "results": rows}


def pick_submissions(d: dict, forms: list[str], limit: int) -> dict:
    """원천이 준 최근 목록만 본다. 거기까지의 가장 오래된 제출일과 더 옛 목록이 있는지를 함께 낸다."""
    filings = need(d, "filings", dict)
    recent = need(filings, "recent", dict)
    columns = [need(recent, k) for k in ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument")]
    if len({len(c) for c in columns}) != 1:
        raise ProviderHTTPError("bad_response", "SEC 공시 목록의 칸 길이가 서로 다름", 200)
    found = [row for row in zip(*columns) if not forms or row[0] in forms]
    return {"cik": d.get("cik"), "name": d.get("name"), "tickers": d.get("tickers"), "sic": d.get("sicDescription"),
            "fiscal_year_end": d.get("fiscalYearEnd"), "searched_back_to": min(columns[1], default=None),
            "older_filings_not_searched": bool(filings.get("files")),
            "filings": [{"form": form, "filed": filed, "period": period or None, "accession": accession, "document": document,
                         "url": _filing_url(str(d["cik"]), accession, document)}
                        for (form, filed, period, accession, document), _ in zip(found, range(limit))]}


def pick_concept(d: dict, name: str, unit: str | None, forms: list[str]) -> dict:
    units = need(d, "units", dict)
    if not units:
        raise ProviderHTTPError("bad_response", "단위가 하나도 없음", 200)
    unit = unit or next(iter(units))
    if unit not in units:
        raise ProviderHTTPError("not_found", f"단위 {unit} 없음(있는 단위: {', '.join(sorted(units))})", 200)
    return {"entity": d.get("entityName"), "concept": name, "label": d.get("label"), "unit": unit, "units_available": sorted(units),
            "observations": [{"end": x["end"], "start": x.get("start"), "value": x["val"], "fy": x.get("fy"), "fp": x.get("fp"),
                              "form": x.get("form"), "filed": x.get("filed"), "accession": x.get("accn")}
                             for x in units[unit] if not forms or x.get("form") in forms]}


def _fulltext(o):
    params, limit = {"q": text_in(o, "query")}, limit_in(o, 20, 100)
    if o.get("forms"):
        params["forms"] = ",".join(_forms(o))
    if o.get("start") or o.get("end"):
        params |= {"dateRange": "custom", "startdt": text_in(o, "start", _DAY, "YYYY-MM-DD", default="2001-01-01"),
                   "enddt": text_in(o, "end", _DAY, "YYYY-MM-DD", default="2100-01-01")}
    if o.get("ticker") or o.get("cik"):
        params["ciks"] = _cik(o)
    r = fetch_json(POLICY, f"https://{SEARCH}/LATEST/search-index", params)
    with reading():
        return pick_fulltext(r, limit)


def _company(o):
    limit, forms = limit_in(o, 20, 200), _forms(o)
    d = fetch_json(POLICY, f"https://{API}/submissions/CIK{_cik(o)}.json")
    with reading():
        return pick_submissions(d, forms, limit)


def _facts(o):
    taxonomy = text_in(o, "taxonomy", r"[A-Za-z0-9_\-]+", "예: us-gaap", default="us-gaap")
    concept = text_in(o, "concept", r"[A-Za-z0-9_]+", "예: NetIncomeLoss")
    unit, forms = text_in(o, "unit") if o.get("unit") else None, _forms(o)
    d = fetch_json(POLICY, f"https://{API}/api/xbrl/companyconcept/CIK{_cik(o)}/{taxonomy}/{concept}.json")
    with reading():
        return pick_concept(d, f"{taxonomy}:{concept}", unit, forms)


def _document(o):
    url = text_in(o, "url")
    target = netguard.parse_http_url(url)
    if target is None or target.scheme != "https" or target.port != 443 or target.host not in POLICY["hosts"] or "@" in target.netloc:
        raise ValueError("url 형식이 아닙니다: https://www.sec.gov/Archives/… 주소")
    raw = fetch(POLICY, url, accept="text/html, text/plain;q=0.9, */*;q=0.5")
    if raw.startswith(b"%PDF") or b"\x00" in raw[:4096]:
        raise ProviderHTTPError("bad_response", "글이 아닌 파일(PDF·압축·그림)이라 읽지 않음", 200)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    if target.path.lower().endswith((".htm", ".html")) or "<html" in text[:4000].lower():
        text = html_to_text(text)
    if not text.strip():
        raise ProviderHTTPError("bad_response", "문서에서 글자를 얻지 못함", 200)
    return {"url": url, "chars": len(text), "truncated": len(text) > MAX_TEXT, "text": text[:MAX_TEXT]}


ID_IN = {"ticker": {"type": "string", "required": False, "description": "티커(예: AAPL). cik와 둘 가운데 하나"},
         "cik": {"type": "string", "required": False, "description": "SEC CIK 숫자"}}
FORMS_IN = {"forms": {"type": "string", "required": False, "description": "양식 거르기(예: 10-K,10-Q,8-K)"}}

PROVIDERS = [
    {"id": "finance.sec.fulltext", "category": "finance", "cost": "free", "policy": POLICY,
     "title": "SEC 공시 전문 검색", "description": "2001년 이후 EDGAR 공시 본문에서 낱말·문구 찾기",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말(문구는 \"...\")"}, **FORMS_IN, **ID_IN,
                "start": {"type": "string", "required": False, "description": "제출일 시작 YYYY-MM-DD"},
                "end": {"type": "string", "required": False, "description": "제출일 끝 YYYY-MM-DD"},
                "limit": {"type": "integer", "required": False, "description": "결과 수(1~100, 기본 20)"}},
     "outputs": "총 건수·공시 목록(양식·제출일·회사·문서 주소)", "source": f"https://{SEARCH}/LATEST/search-index", "run": _fulltext,
     "example": {"query": "\"liquidity risk\"", "forms": "10-K", "start": "2025-01-01", "end": "2025-03-01", "limit": 5}},
    {"id": "finance.sec.company", "category": "finance", "cost": "free", "policy": POLICY,
     "title": "SEC 회사 최근 공시", "description": "티커·CIK로 회사 정보와 최근 공시 목록",
     "inputs": {**ID_IN, **FORMS_IN, "limit": {"type": "integer", "required": False, "description": "공시 수(1~200, 기본 20)"}},
     "outputs": "회사명·업종·결산월·공시 목록(문서 주소)·살펴본 가장 오래된 제출일", "source": f"https://{API}/submissions/",
     "run": _company, "example": {"ticker": "AAPL", "forms": "10-K", "limit": 3}},
    {"id": "finance.sec.facts", "category": "finance", "cost": "free", "policy": POLICY,
     "title": "SEC XBRL 재무 수치", "description": "회사·계정(예: us-gaap Revenues)의 보고 수치 이력",
     "inputs": {**ID_IN, "concept": {"type": "string", "required": True, "description": "계정 이름(예: NetIncomeLoss)"},
                "taxonomy": {"type": "string", "required": False, "description": "기본 us-gaap(dei·ifrs-full 등)"},
                "unit": {"type": "string", "required": False, "description": "단위(기본 첫 단위, 예: USD)"}, **FORMS_IN},
     "outputs": "기간별 값·회계연도·양식·제출일·접수번호", "source": f"https://{API}/api/xbrl/companyconcept/",
     "run": _facts, "example": {"ticker": "AAPL", "concept": "NetIncomeLoss", "forms": "10-K"}},
    {"id": "finance.sec.document", "category": "finance", "cost": "free", "policy": POLICY,
     "title": "SEC 공시 문서 본문", "description": "sec.gov 공시 문서 주소를 받아 본문 글자로(HTML 태그·인라인 XBRL 머리 제거)",
     "inputs": {"url": {"type": "string", "required": True, "description": "www.sec.gov/Archives/… 의 https 주소"}},
     "outputs": "본문 글자(최대 200만 자)·글자 수", "source": f"https://{WEB}/Archives/edgar/data/", "run": _document,
     "example": {"url": "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm"}},
]
