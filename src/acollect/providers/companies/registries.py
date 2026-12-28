"""회사 등록부 공급자 5개: GLEIF(LEI) 둘, SEC 상장사 목록, 프랑스 기업 검색, EU 부가세 번호 확인. 모두 열쇠 없음."""
from __future__ import annotations

import re

from .._gate import fetch_json, limit_in, need, reading, text_in
from .._http import ProviderHTTPError
from ..finance.sec import POLICY as SEC

_API_ROBOTS = "확인하지 않음(설명서가 있는 공식 API)"
POLICY = {
    "gleif": {"auth": "열쇠 없음", "rate": "분당 60건(GLEIF API 안내)", "min_interval": 1.0, "hosts": ("api.gleif.org",),
              "robots_checked": (), "robots": _API_ROBOTS, "data_license": "LEI 데이터 CC0(공개 무료)",
              "fulltext": "해당 없음(등록 정보)", "source": "https://www.gleif.org/en/lei-data/gleif-api"},
    "fr": {"auth": "열쇠 없음", "rate": "초당 7건(API 안내)", "min_interval": 0.2, "hosts": ("recherche-entreprises.api.gouv.fr",),
           "robots_checked": (), "robots": _API_ROBOTS,
           "data_license": "Licence Ouverte 2.0(Etalab), 개인 사업자 일부는 비공개 처리",
           "fulltext": "해당 없음(등록 정보)", "source": "https://recherche-entreprises.api.gouv.fr/docs/"},
    "vies": {"auth": "열쇠 없음", "rate": "공식 수치 없음(대량 조회 용도 아님)", "min_interval": 1.0, "hosts": ("ec.europa.eu",),
             "robots_checked": (), "robots": _API_ROBOTS,
             "data_license": "확인 결과는 각 회원국 세무 당국 자료. 나라에 따라 이름·주소 비공개",
             "fulltext": "해당 없음(등록 정보)", "source": "https://ec.europa.eu/taxation_customs/vies/"},
}
GLEIF = "https://api.gleif.org/api/v1/lei-records"
SEC_LIST = "https://www.sec.gov/files/company_tickers_exchange.json"
FR = "https://recherche-entreprises.api.gouv.fr/search"
VIES = "https://ec.europa.eu/taxation_customs/vies/rest-api/ms"
EU_STATES = frozenset("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK XI".split())


# ── GLEIF ───────────────────────────────────────────────────────────
def _address(a: dict | None) -> str | None:
    if not a:
        return None
    return ", ".join(p for p in (*(a.get("addressLines") or []), a.get("city"), a.get("region"), a.get("postalCode"), a.get("country")) if p)


def pick_lei(rec: dict) -> dict:
    a = need(rec, "attributes", dict)
    e, reg = need(a, "entity", dict), a.get("registration") or {}
    return {"lei": rec.get("id") or a.get("lei"), "name": (e.get("legalName") or {}).get("name"),
            "other_names": [n.get("name") for n in e.get("otherNames") or []],
            "jurisdiction": e.get("jurisdiction"), "status": e.get("status"), "category": e.get("category"),
            "legal_form": (e.get("legalForm") or {}).get("id"), "registered_as": e.get("registeredAs"),
            "legal_address": _address(e.get("legalAddress")), "hq_address": _address(e.get("headquartersAddress")),
            "created": e.get("creationDate"), "lei_status": reg.get("status"), "lei_updated": reg.get("lastUpdateDate")}


def _gleif(url: str, params: dict | None = None) -> dict:
    return fetch_json(POLICY["gleif"], url, params, accept="application/vnd.api+json")


def _gleif_search(o):
    params = {"filter[fulltext]": text_in(o, "query"), "page[size]": limit_in(o, 10, 50)}
    if o.get("country"):
        params["filter[entity.legalAddress.country]"] = text_in(o, "country", r"[A-Za-z]{2}", "두 글자 나라 코드").upper()
    r = _gleif(GLEIF, params)
    with reading():
        return {"total": ((r.get("meta") or {}).get("pagination") or {}).get("total"), "results": [pick_lei(x) for x in need(r, "data")]}


def _parent(lei: str, kind: str) -> dict | None:
    try:
        r = _gleif(f"{GLEIF}/{lei}/{kind}")
    except ProviderHTTPError as e:
        if e.kind == "not_found" and not e.retry_after:  # 모회사가 없거나 보고하지 않음
            return None
        raise
    with reading():
        return pick_lei(need(r, "data", dict))


def _gleif_record(o):
    lei = text_in(o, "lei", r"[A-Za-z0-9]{18}[0-9]{2}", "20자리(영문·숫자, 끝 두 자리는 숫자)").upper()
    r = _gleif(f"{GLEIF}/{lei}")
    with reading():
        out = pick_lei(need(r, "data", dict))
    return out | {"direct_parent": _parent(lei, "direct-parent"), "ultimate_parent": _parent(lei, "ultimate-parent")}


# ── SEC 상장사 목록 ─────────────────────────────────────────────────
def pick_sec_lookup(d: dict, query: str, limit: int) -> list[dict]:
    """티커가 꼭 맞는 것 먼저, 그다음 이름에 든 것."""
    fields, rows = need(d, "fields"), need(d, "data")
    if not rows or not {"cik", "name", "ticker", "exchange"} <= set(fields):
        raise ProviderHTTPError("bad_response", "SEC 상장사 목록이 비었거나 칸이 다름", 200)
    q, exact, part = query.lower(), [], []
    for row in rows:
        it = dict(zip(fields, row))
        name, ticker = str(it["name"] or "").lower(), str(it["ticker"] or "").lower()
        if q == ticker:
            exact.append(it)
        elif q in name or q == ticker.split("-")[0]:
            part.append(it)
    return [{"cik": str(int(it["cik"])).zfill(10), "name": it["name"], "ticker": it["ticker"], "exchange": it["exchange"]}
            for it, _ in zip(exact + part, range(limit))]


def _sec_lookup(o):
    query, limit = text_in(o, "query"), limit_in(o, 10, 50)
    d = fetch_json(SEC, SEC_LIST)
    with reading():
        return {"results": pick_sec_lookup(d, query, limit)}


# ── 프랑스 ──────────────────────────────────────────────────────────
def pick_fr(r: dict) -> dict:
    out = []
    for x in need(r, "results"):
        officers = []
        for d in x.get("dirigeants") or []:
            name = " ".join(p for p in (d.get("prenoms"), d.get("nom"), d.get("denomination")) if p)
            officers.append(name + (f" ({d['qualite']})" if d.get("qualite") else ""))
        out.append({"siren": x.get("siren"), "name": x.get("nom_complet"), "activity": x.get("activite_principale"),
                    "legal_form": x.get("nature_juridique"), "created": x.get("date_creation"), "status": x.get("etat_administratif"),
                    "employees_band": x.get("tranche_effectif_salarie"), "category": x.get("categorie_entreprise"),
                    "hq_address": (x.get("siege") or {}).get("adresse"), "establishments_open": x.get("nombre_etablissements_ouverts"),
                    "officers": officers, "finances": x.get("finances")})
    return {"total": r.get("total_results"), "results": out}


def _fr_search(o):
    r = fetch_json(POLICY["fr"], FR, {"q": text_in(o, "query"), "per_page": limit_in(o, 10, 25)})
    with reading():
        return pick_fr(r)


# ── EU 부가세 번호 ──────────────────────────────────────────────────
def pick_vat(r: dict, vat: str) -> dict:
    said = r.get("userError")
    if said not in ("VALID", "INVALID") or r.get("isValid") is not (said == "VALID"):
        # MS_UNAVAILABLE·TIMEOUT 따위: 회원국이 답하지 못함. 「무효」로 보이지 않는다
        raise ProviderHTTPError("server", f"회원국 확인이 안 됨(VIES: {str(said)[:60]})", 200)

    def shown(v):  # 회원국이 비공개로 두면 「---」
        return None if not v or set(str(v).strip()) <= {"-"} else v
    return {"vat": vat, "valid": r["isValid"], "name": shown(r.get("name")), "address": shown(r.get("address")), "checked": r.get("requestDate")}


def _eu_vat(o):
    raw = text_in(o, "vat", clean=lambda v: re.sub(r"[\s.\-]", "", v).upper())
    country, number = "EL" if raw[:2] == "GR" else raw[:2], raw[2:]
    if country not in EU_STATES or not re.fullmatch(r"[A-Z0-9]{2,13}", number):
        raise ValueError("vat 형식이 아닙니다: 나라 코드와 번호(예: IE6388047V)")
    r = fetch_json(POLICY["vies"], f"{VIES}/{country}/vat/{number}")
    with reading():
        return pick_vat(r, country + number)


def _n(top: int) -> dict:
    return {"limit": {"type": "integer", "required": False, "description": f"결과 수(1~{top}, 기본 10)"}}


PROVIDERS = [
    {"id": "companies.gleif.search", "category": "companies", "cost": "free", "policy": POLICY["gleif"],
     "title": "GLEIF 법인 찾기(LEI)", "description": "회사 이름으로 세계 법인식별번호 등록부 찾기(법적 이름·나라·주소·상태)",
     "inputs": {"query": {"type": "string", "required": True, "description": "회사 이름"},
                "country": {"type": "string", "required": False, "description": "법적 주소 나라(두 글자, 예: KR)"}, **_n(50)},
     "outputs": "총 건수·법인 목록(LEI·법적 이름·나라·주소·상태)", "source": GLEIF,
     "run": _gleif_search, "example": {"query": "Samsung Electronics", "country": "KR", "limit": 3}},
    {"id": "companies.gleif.record", "category": "companies", "cost": "free", "policy": POLICY["gleif"],
     "title": "GLEIF 법인 상세와 모회사", "description": "LEI 하나의 등록 정보와 직접·최종 모회사(보고된 경우)",
     "inputs": {"lei": {"type": "string", "required": True, "description": "LEI 20자리"}},
     "outputs": "등록 정보·직접 모회사·최종 모회사", "source": GLEIF,
     "run": _gleif_record, "example": {"lei": "549300G81RQKP7XW2N18"}},
    {"id": "companies.sec.lookup", "category": "companies", "cost": "free", "policy": SEC,
     "title": "미국 상장사 찾기(SEC 목록)", "description": "이름 일부·티커로 SEC 등록 상장사의 CIK·티커·거래소",
     "inputs": {"query": {"type": "string", "required": True, "description": "이름 일부 또는 티커"}, **_n(50)},
     "outputs": "CIK·이름·티커·거래소 목록", "source": SEC_LIST,
     "run": _sec_lookup, "example": {"query": "semiconductor", "limit": 3}},
    {"id": "companies.fr.search", "category": "companies", "cost": "free", "policy": POLICY["fr"],
     "title": "프랑스 기업 찾기", "description": "프랑스 정부 기업 검색(SIREN·업종·본점·대표자·임직원 규모·재무 일부)",
     "inputs": {"query": {"type": "string", "required": True, "description": "회사 이름·SIREN"}, **_n(25)},
     "outputs": "총 건수·기업 목록", "source": FR, "run": _fr_search, "example": {"query": "airbus", "limit": 2}},
    {"id": "companies.eu.vat", "category": "companies", "cost": "free", "policy": POLICY["vies"],
     "title": "EU 부가세 번호 확인(VIES)", "description": "EU 부가세 번호가 유효한지와 등록 이름·주소(나라에 따라 비공개)",
     "inputs": {"vat": {"type": "string", "required": True, "description": "나라 코드 + 번호(예: IE6388047V)"}},
     "outputs": "유효 여부·이름·주소·확인 시각", "source": VIES, "run": _eu_vat, "example": {"vat": "IE6388047V"}},
]
