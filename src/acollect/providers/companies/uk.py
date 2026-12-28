"""영국 회사 등기(Companies House) 공급자 2개. 무료 열쇠가 있어야 한다.

열쇠는 환경 변수 COMPANIES_HOUSE_API_KEY 또는 COMPANIES_HOUSE_API_KEY_FILE(열쇠가 든 파일 경로)로만 받는다.
없으면 요청을 보내지 않고 「열쇠 필요」로 거절한다. 값은 기록하거나 내보내지 않는다.
"""
from __future__ import annotations

import base64
import os

from ... import netguard
from ...adapters import RefusedStop
from .._gate import as_json, fetch, limit_in, need, reading, text_in
from .._http import ProviderHTTPError

HOST = "api.company-information.service.gov.uk"
API = f"https://{HOST}"
POLICY = {"auth": "무료 API 열쇠(가입 필요). 환경 변수 COMPANIES_HOUSE_API_KEY로만 받음", "rate": "열쇠당 5분에 600건(공식 안내)",
          "min_interval": 0.6, "hosts": (HOST,), "robots_checked": (), "robots": "확인하지 않음(설명서가 있는 공식 API)",
          "data_license": "Open Government Licence v3.0(공개 등록 정보)", "fulltext": "해당 없음(등록 정보)",
          "source": "https://developer.company-information.service.gov.uk/"}


def _key() -> str:
    key, path = os.environ.get("COMPANIES_HOUSE_API_KEY", ""), os.environ.get("COMPANIES_HOUSE_API_KEY_FILE")
    if not key.strip() and path:
        try:
            with open(path, encoding="utf-8") as f:
                key = f.read()
        except (OSError, ValueError):
            key = ""
    if not key.strip():
        raise RefusedStop("열쇠 필요: 영국 회사 등기는 무료 API 열쇠(COMPANIES_HOUSE_API_KEY)가 있어야 읽습니다", reason="key_required")
    return key.strip()


def _get(path: str, params: dict | None = None) -> dict:
    key = _key()
    raw = fetch(POLICY, API + path, params, headers={"Authorization": "Basic " + base64.b64encode(f"{key}:".encode()).decode()})
    if netguard.contains_secret(key, raw):
        raise ProviderHTTPError("bad_response", "응답에 열쇠가 되돌아와 버림", 200)
    data = as_json(raw)
    if not isinstance(data, dict):
        raise ProviderHTTPError("bad_response", "JSON 객체 아님", 200)
    return data


def _optional(path: str) -> dict | None:
    """등기에 그 목록이 없으면(404) None. 다른 실패는 그대로 올린다."""
    try:
        return _get(path, {"items_per_page": 50})
    except ProviderHTTPError as e:
        if e.kind == "not_found" and not e.retry_after:
            return None
        raise


def _number(o: dict) -> str:
    return text_in(o, "company_number", r"[A-Z0-9]{8}", "8자리(예: 00445790, SC123456)",
                   clean=lambda n: n.upper().replace(" ", "").zfill(8) if n.replace(" ", "").isdecimal() else n.upper().replace(" ", ""))


def _address(a: dict | None) -> str | None:
    keys = ("premises", "address_line_1", "address_line_2", "locality", "region", "postal_code", "country")
    return ", ".join(str(a[k]) for k in keys if a.get(k)) if a else None


def pick_search(r: dict) -> dict:
    return {"total": r.get("total_results"), "results": [
        {"company_number": x.get("company_number"), "name": x.get("title"), "status": x.get("company_status"),
         "type": x.get("company_type"), "created": x.get("date_of_creation"), "address": x.get("address_snippet")}
        for x in need(r, "items")]}


def _people(out: dict, name: str, listing: dict | None, ended: str, pick) -> None:
    """지금 맡고 있는 사람만. 등기에 목록이 없거나 원천이 준 한 쪽(50명)이 전부가 아니면 그렇다고 적는다."""
    if listing is None:
        out |= {name: None, f"{name}_note": "등기에 이 목록이 없음"}
        return
    items = need(listing, "items")
    total = listing.get("total_results")
    out |= {name: [pick(x) for x in items if not x.get(ended)], f"{name}_active": listing.get("active_count")}
    if isinstance(total, int) and total > len(items):
        out[f"{name}_note"] = f"전체 {total}명 가운데 {len(items)}명까지만 봄"


def pick_company(c: dict, officers: dict | None, control: dict | None) -> dict:
    accounts = c.get("accounts") or {}
    out = {"company_number": need(c, "company_number", str), "name": c.get("company_name"), "status": c.get("company_status"),
           "type": c.get("type"), "created": c.get("date_of_creation"), "jurisdiction": c.get("jurisdiction"),
           "address": _address(c.get("registered_office_address")), "sic_codes": c.get("sic_codes"),
           "previous_names": [p.get("name") for p in c.get("previous_company_names") or []],
           "last_accounts": (accounts.get("last_accounts") or {}).get("made_up_to"),
           "next_accounts_due": (accounts.get("next_accounts") or {}).get("due_on"),
           "url": f"https://find-and-update.company-information.service.gov.uk/company/{c['company_number']}"}
    _people(out, "officers", officers, "resigned_on", lambda x: {
        "name": x.get("name"), "role": x.get("officer_role"), "appointed": x.get("appointed_on")})
    _people(out, "significant_control", control, "ceased_on", lambda x: {
        "name": x.get("name"), "kind": x.get("kind"), "natures": x.get("natures_of_control")})
    return out


def _search(o):
    params = {"q": text_in(o, "query"), "items_per_page": limit_in(o, 10, 50)}
    r = _get("/search/companies", params)
    with reading():
        return pick_search(r)


def _company(o):
    path = f"/company/{_number(o)}"
    company = _get(path)
    officers, control = _optional(path + "/officers"), _optional(path + "/persons-with-significant-control")
    with reading():
        return pick_company(company, officers, control)


PROVIDERS = [
    {"id": "companies.uk.search", "category": "companies", "cost": "free", "policy": POLICY,
     "title": "영국 회사 찾기(Companies House)", "description": "이름으로 영국 등기 회사 찾기(번호·상태·설립일·주소). 무료 열쇠 필요",
     "inputs": {"query": {"type": "string", "required": True, "description": "회사 이름"},
                "limit": {"type": "integer", "required": False, "description": "결과 수(1~50, 기본 10)"}},
     "outputs": "총 건수·회사 목록", "source": API + "/search/companies", "run": _search,
     "example": {"query": "Arm Holdings", "limit": 3}},
    {"id": "companies.uk.company", "category": "companies", "cost": "free", "policy": POLICY,
     "title": "영국 회사 상세(Companies House)", "description": "회사 번호로 등기 정보·업종 코드·이전 이름·결산·현직 임원·실질 지배자. 무료 열쇠 필요",
     "inputs": {"company_number": {"type": "string", "required": True, "description": "회사 번호 8자리"}},
     "outputs": "회사 상세·임원·실질 지배자", "source": API + "/company/", "run": _company,
     "example": {"company_number": "02557590"}},
]
