"""위키데이터·위키백과 회사 정보 공급자 3개(열쇠 없음). 공식 API만 부르고 일반 화면은 긁지 않는다.

위키미디어는 이름표에 연락 방법을 적어 달라고 한다. 우리는 연락처를 보내지 않으므로 거절되면 그 까닭을 그대로 낸다.
"""
from __future__ import annotations

import urllib.parse

from ...adapters import RefusedStop
from .._gate import fetch_json, limit_in, need, reading, text_in
from .._http import ProviderHTTPError

WD_HOST = "www.wikidata.org"
WD_API = f"https://{WD_HOST}/w/api.php"
POLICY = {
    "auth": "열쇠 없음. 이름표에 연락 방법을 권하지만 보내지 않음(거절되면 까닭을 냄)", "rate": "한 번에 하나씩, 1초 간격",
    "min_interval": 1.0, "hosts": (WD_HOST, "{언어}.wikipedia.org"), "robots_checked": (),
    "robots": "확인하지 않음(설명서가 있는 공식 API). robots.txt는 일반 수집기에 /w/와 /api/를 막지만 공식 API 안내는 프로그램 호출을 허용",
    "data_license": "위키데이터 CC0, 위키백과 글 CC BY-SA 4.0(옮겨 쓰면 출처·라이선스 표기)", "fulltext": "위키백과는 첫 문단 요약만",
    "source": "https://www.mediawiki.org/wiki/API:Etiquette",
}
# 회사 프로필에 쓰는 속성. links는 공식 누리집 주소(주소가 그대로 남는 칸 이름)
PROPS = {"P31": "instance_of", "P17": "country", "P159": "headquarters", "P571": "founded", "P452": "industry",
         "P856": "links", "P414": "exchange", "P946": "isin", "P1278": "lei", "P112": "founders", "P169": "ceo",
         "P1128": "employees", "P2139": "revenue", "P749": "parent", "P355": "subsidiaries"}
MULTI = {"P31", "P452", "P414", "P112", "P355", "P856"}


def _lang(o: dict) -> str:
    return text_in(o, "lang", r"[A-Za-z]{2,3}(-[A-Za-z]{2,4})?", "언어 코드(예: en, ko)", default="en").lower()


def _wd(params: dict) -> dict:
    r = fetch_json(POLICY, WD_API, {**params, "format": "json", "formatversion": "2"})
    if "error" in r:
        code = str((r["error"] or {}).get("code") if isinstance(r["error"], dict) else "")[:60]
        if code == "ratelimited":
            raise RefusedStop(f"{WD_HOST}: 호출 제한(ratelimited)")
        raise ProviderHTTPError("server" if code == "maxlag" else "bad_request", f"위키데이터 오류 {code}", 200)
    return r


def _search(o):
    lang = _lang(o)
    r = _wd({"action": "wbsearchentities", "search": text_in(o, "query"), "language": lang, "uselang": lang, "type": "item",
             "limit": limit_in(o, 7, 50)})
    with reading():
        return {"results": [{"qid": x["id"], "label": x.get("label"), "description": x.get("description"),
                             "url": f"https://{WD_HOST}/wiki/{x['id']}"} for x in need(r, "search")]}


def _best(statements: list) -> list:
    live = [s for s in statements if s.get("rank") != "deprecated"]
    return [s for s in live if s.get("rank") == "preferred"] or live


def _value(snak: dict | None):
    dv = (snak or {}).get("datavalue") or {}
    v, t = dv.get("value"), dv.get("type")
    if t == "wikibase-entityid":
        return {"qid": v["id"]}
    if t == "time":  # 정밀도 11=날, 10=달, 그 밖은 해까지만
        return v["time"].lstrip("+")[:{11: 10, 10: 7}.get(v.get("precision"), 4)]
    if t == "quantity":
        unit = v.get("unit", "1")
        return {"amount": v["amount"].lstrip("+"), "unit": None if unit == "1" else {"qid": unit.rsplit("/", 1)[-1]}}
    if t == "monolingualtext":
        return v["text"]
    return v


def _qualifier(s: dict, pid: str):
    q = (s.get("qualifiers") or {}).get(pid) or []
    return _value(q[0]) if q else None


def pick_claims(claims: dict) -> dict:
    out = {}
    for pid, name in PROPS.items():
        st = _best(claims.get(pid) or [])
        if not st:
            continue
        if pid == "P169":  # 대표자: 끝난 임기(P582)가 없는 것만, 없으면 전부
            st = [s for s in st if not (s.get("qualifiers") or {}).get("P582")] or st
        if pid in ("P1128", "P2139"):  # 직원 수·매출: 시점(P585)이 가장 늦은 값
            last = max(st, key=lambda s: str(_qualifier(s, "P585") or ""))
            out[name] = (_value(last["mainsnak"]) or {}) | {"as_of": _qualifier(last, "P585")}
            continue
        vals = [_value(s.get("mainsnak")) for s in st]
        if pid == "P414":
            vals = [(v or {}) | {"ticker": _qualifier(s, "P249")} for s, v in zip(st, vals)]
        out[name] = vals if pid in MULTI or len(vals) > 1 else vals[0]
    return out


def _qids(obj, found: set) -> set:
    if isinstance(obj, dict):
        if isinstance(obj.get("qid"), str):
            found.add(obj["qid"])
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            _qids(v, found)
    return found


def _named(obj, names: dict):
    if isinstance(obj, dict):
        out = {k: _named(v, names) for k, v in obj.items()}
        return out | {"label": names.get(obj["qid"])} if isinstance(obj.get("qid"), str) else out
    return [_named(v, names) for v in obj] if isinstance(obj, list) else obj


def _entity(o):
    qid, lang = text_in(o, "qid", r"[Qq][1-9][0-9]{0,11}", "위키데이터 번호(예: Q20718)").upper(), _lang(o)

    def word(d: dict | None):
        return ((d or {}).get(lang) or (d or {}).get("en") or {}).get("value")

    r = _wd({"action": "wbgetentities", "ids": qid, "props": "labels|descriptions|claims|sitelinks",
             "languages": f"{lang}|en", "sitefilter": f"{lang}wiki|enwiki"})
    with reading():
        found = need(r, "entities", dict)
        ent = found.get(qid) or next(iter(found.values()), {})  # 합쳐진 항목은 새 번호로 온다
        if not ent or "missing" in ent:
            raise ProviderHTTPError("not_found", f"위키데이터 항목 없음: {qid}", 200)
        profile = pick_claims(need(ent, "claims", dict))
        ids, names = sorted(_qids(profile, set())), {}
        for i in range(0, len(ids), 50):
            part = _wd({"action": "wbgetentities", "ids": "|".join(ids[i:i + 50]), "props": "labels", "languages": f"{lang}|en"})
            names |= {k: word(e.get("labels")) for k, e in need(part, "entities", dict).items()}
        links = ent.get("sitelinks") or {}
        wiki = links.get(f"{lang}wiki") or links.get("enwiki") or {}
        now = ent.get("id") or qid
        return {"qid": now, "label": word(ent.get("labels")), "description": word(ent.get("descriptions")),
                "url": f"https://{WD_HOST}/wiki/{now}", "wikipedia_title": wiki.get("title"), "wikipedia_site": wiki.get("site"),
                **_named(profile, names)}


def _summary(o):
    lang = _lang(o)
    title = text_in(o, "title", r"[^/\\#?|<>\[\]{}\x00-\x1f]+", "문서 제목 하나").replace(" ", "_")
    if title.strip(".") == "" or title.startswith(("Special:", "특수:")):
        raise ValueError("title 형식이 아닙니다: 문서 제목 하나")
    server = f"{lang}.wikipedia.org"
    r = fetch_json(POLICY | {"hosts": (server,)}, f"https://{server}/api/rest_v1/page/summary/{urllib.parse.quote(title, safe='')}")
    with reading():
        return {"title": need(r, "title", str), "type": r.get("type"), "description": r.get("description"), "extract": need(r, "extract", str),
                "qid": r.get("wikibase_item"), "url": ((r.get("content_urls") or {}).get("desktop") or {}).get("page"),
                "timestamp": r.get("timestamp"), "license": "CC BY-SA 4.0"}


LANG_IN = {"lang": {"type": "string", "required": False, "description": "언어 코드(기본 en, 예: ko)"}}

PROVIDERS = [
    {"id": "companies.wikidata.search", "category": "companies", "cost": "free", "policy": POLICY,
     "title": "위키데이터 항목 찾기", "description": "회사 이름으로 위키데이터 항목 번호(Q…)와 설명 찾기(공식 API)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 이름"}, **LANG_IN,
                "limit": {"type": "integer", "required": False, "description": "결과 수(1~50, 기본 7)"}},
     "outputs": "항목 번호·이름·설명 목록", "source": WD_API, "run": _search, "example": {"query": "Samsung Electronics", "limit": 3}},
    {"id": "companies.wikidata.entity", "category": "companies", "cost": "free", "policy": POLICY,
     "title": "위키데이터 회사 프로필", "description": "항목 번호로 나라·본사·설립일·업종·누리집·거래소와 티커·ISIN·LEI·창업자·대표·직원 수·매출·모회사",
     "inputs": {"qid": {"type": "string", "required": True, "description": "위키데이터 번호(예: Q20718)"}, **LANG_IN},
     "outputs": "회사 프로필(값마다 이름 붙임, 누리집 주소는 links)", "source": WD_API, "run": _entity, "example": {"qid": "Q20718", "lang": "ko"}},
    {"id": "companies.wikipedia.summary", "category": "companies", "cost": "free", "policy": POLICY,
     "title": "위키백과 첫 문단 요약", "description": "문서 제목으로 위키백과 첫 문단 요약과 한 줄 설명(공식 REST API, CC BY-SA)",
     "inputs": {"title": {"type": "string", "required": True, "description": "문서 제목(예: 삼성전자)"}, **LANG_IN},
     "outputs": "제목·한 줄 설명·첫 문단·주소", "source": "https://en.wikipedia.org/api/rest_v1/page/summary/",
     "run": _summary, "example": {"title": "삼성전자", "lang": "ko"}},
]
