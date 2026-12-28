"""공개 통계 계열 공급자 3개(열쇠 없음): ECB, 세계은행, DBnomics.

FRED 원천은 이름표를 밝힌 자동 요청을 막고 API는 열쇠가 필요해, 같은 계열을 다시 나눠 주는 DBnomics로 받는다.
결과 모양: {source, id, name, frequency, observations: [{period, value}], count}. 한 번에 계열이 여럿 오면(ECB의 빈 칸 열쇠,
세계은행의 나라 all) 관측값마다 series와 name이 붙고 last는 계열마다 센다.
"""
from __future__ import annotations

import csv
import io

from .._gate import fetch, fetch_json, limit_in, need, reading, text_in
from .._http import ProviderHTTPError

_ROBOTS = {"robots_checked": (), "robots": "확인하지 않음(설명서가 있는 공식 API)"}
POLICY = {
    "ecb": {"auth": "열쇠 없음", "rate": "공식 수치 없음(일반 공정 이용)", "min_interval": 0.3, "hosts": ("data-api.ecb.europa.eu",),
            **_ROBOTS, "data_license": "ECB 통계 재사용 허용, 출처 표기", "fulltext": "해당 없음(수치)",
            "source": "https://data.ecb.europa.eu/help/api/overview"},
    "worldbank": {"auth": "열쇠 없음", "rate": "공식 수치 없음", "min_interval": 0.3, "hosts": ("api.worldbank.org",),
                  **_ROBOTS, "data_license": "대부분 CC BY 4.0(지표별 확인)", "fulltext": "해당 없음(수치)",
                  "source": "https://datahelpdesk.worldbank.org/knowledgebase/articles/889392"},
    "dbnomics": {"auth": "열쇠 없음", "rate": "공식 수치 없음", "min_interval": 0.3, "hosts": ("api.db.nomics.world",),
                 **_ROBOTS, "data_license": "원 제공 기관의 이용 조건을 따름(FRED 계열은 연준·통계청 등 원 출처)",
                 "fulltext": "해당 없음(수치)", "source": "https://db.nomics.world/docs/"},
}
_CODE = r"(?!\.+$)[A-Za-z0-9_.+\-]+"  # 점만으로 된 경로 조각은 받지 않는다
_ECB_PERIOD = r"\d{4}(-(\d\d(-\d\d)?|Q[1-4]|S[12]|W\d\d))?"
_WB_PERIOD = r"\d{4}(M\d\d|Q[1-4])?"


def _shape(source: str, frequency: str | None, rows: list[tuple], last: int | None, **more) -> dict:
    """rows: (계열, 이름, 기간, 값)."""
    if not rows:
        raise ProviderHTTPError("not_found", "이 계열과 기간에 관측값 없음", 200)
    groups: dict = {}
    for series, name, period, value in rows:
        groups.setdefault(series, []).append({"period": period, "value": value, "series": series, "name": name})
    several = len(groups) > 1
    observations = []
    for group in groups.values():
        group.sort(key=lambda x: x["period"])
        observations += [x if several else {"period": x["period"], "value": x["value"]} for x in (group[-last:] if last else group)]
    first = rows[0]
    return {"source": source, "id": None if several else first[0], "name": None if several else first[1], "frequency": frequency,
            **({"series_count": len(groups)} if several else {}), **more, "observations": observations, "count": len(observations)}


def _last(o: dict) -> int | None:
    return limit_in(o, 1, 1_000_000, "last") if o.get("last") else None


def _number(x: str) -> float | None:
    return float(x) if x not in ("", "NaN", "NA") else None


def pick_ecb(text: str, last: int | None) -> dict:
    table = csv.DictReader(io.StringIO(text))
    if not {"KEY", "TIME_PERIOD", "OBS_VALUE"} <= set(table.fieldnames or ()):
        raise ProviderHTTPError("bad_response", "ECB 응답이 계열 표가 아님", 200)
    lines = list(table)
    rows = [(x["KEY"], x.get("TITLE") or x.get("TITLE_COMPL"), x["TIME_PERIOD"], _number(x["OBS_VALUE"])) for x in lines]
    return _shape("ecb", lines[0].get("FREQ") if lines else None, rows, last, unit=lines[0].get("UNIT") if lines else None)


def pick_worldbank(data: list, last: int | None) -> dict:
    head = data[0]
    if "message" in head:  # 틀린 지표·나라도 200으로 온다
        said = "; ".join(str(m.get("value") or m.get("key")) for m in head["message"])
        raise ProviderHTTPError("not_found", f"세계은행: {said[:200]}", 200)
    if head["pages"] > 1:
        raise ProviderHTTPError("bad_response", f"관측값이 한 번에 받는 수를 넘음({head['total']}개). 나라나 기간을 좁혀야 함", 200)
    rows = [(f"{x.get('countryiso3code') or x['country']['id']}:{x['indicator']['id']}",
             f"{x['country']['value']}, {x['indicator']['value']}", x["date"], x["value"]) for x in data[1] or []]
    return _shape("worldbank", None, rows, last)


def pick_dbnomics(d: dict, last: int | None) -> dict:
    docs = need(need(d, "series", dict), "docs")
    if not docs:
        raise ProviderHTTPError("not_found", "DBnomics에 없는 계열", 200)
    s = docs[0]
    periods, values = need(s, "period"), need(s, "value")
    if len(periods) != len(values):
        raise ProviderHTTPError("bad_response", "기간과 값의 수가 다름", 200)
    name = f"{s['provider_code']}/{s['dataset_code']}/{s['series_code']}"
    return _shape("dbnomics", s.get("@frequency"),
                  [(name, s.get("series_name"), p, v if isinstance(v, (int, float)) else None) for p, v in zip(periods, values)], last)


def _ecb(o):
    path = f"{text_in(o, 'dataset', _CODE, '예: EXR')}/{text_in(o, 'key', _CODE, '예: D.USD.EUR.SP00.A')}"
    params, last = {"format": "csvdata"}, _last(o)
    for name, field in (("start", "startPeriod"), ("end", "endPeriod")):
        if o.get(name):
            params[field] = text_in(o, name, _ECB_PERIOD, "예: 2026, 2026-01, 2026-Q1, 2026-01-02")
    raw = fetch(POLICY["ecb"], f"https://data-api.ecb.europa.eu/service/data/{path}", params, accept="text/csv")
    with reading():
        return pick_ecb(raw.decode("utf-8-sig"), last)


def _worldbank(o):
    country = text_in(o, "country", r"[A-Za-z0-9]{2,3}(;[A-Za-z0-9]{2,3})*|all", "예: KR", default="all")
    indicator, last = text_in(o, "indicator", _CODE, "예: NY.GDP.MKTP.CD"), _last(o)
    params = {"format": "json", "per_page": 20000}
    if o.get("start") or o.get("end"):
        start, end = (text_in(o, n, _WB_PERIOD, "예: 2020, 2020Q1", default=d) for n, d in (("start", "1960"), ("end", "2100")))
        params["date"] = f"{start}:{end}"
    data = fetch_json(POLICY["worldbank"], f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}", params, kind=list)
    with reading():
        return pick_worldbank(data, last)


def _dbnomics(o):
    parts, last = text_in(o, "series").strip("/").split("/"), _last(o)
    if len(parts) != 3:
        raise ValueError("series 형식이 아닙니다: 제공기관/데이터셋/계열(예: FED/H15/RIFLGFCY10_N.B)")
    path = "/".join(text_in({"series": p}, "series", _CODE, "예: FED/H15/RIFLGFCY10_N.B") for p in parts)
    d = fetch_json(POLICY["dbnomics"], f"https://api.db.nomics.world/v22/series/{path}", {"observations": 1, "format": "json"})
    with reading():
        return pick_dbnomics(d, last)


LAST_IN = {"last": {"type": "integer", "required": False, "description": "마지막 N개만"}}
RANGE_IN = {"start": {"type": "string", "required": False, "description": "시작 기간"},
            "end": {"type": "string", "required": False, "description": "끝 기간"}}
OUT = "계열 이름·빈도·관측값 목록(기간·값)"

PROVIDERS = [
    {"id": "finance.ecb.series", "category": "finance", "cost": "free", "policy": POLICY["ecb"],
     "title": "ECB 통계 계열", "description": "유럽중앙은행 데이터 포털 계열(환율·금리·통화량 등)",
     "inputs": {"dataset": {"type": "string", "required": True, "description": "데이터셋(예: EXR)"},
                "key": {"type": "string", "required": True, "description": "계열 키(예: D.USD.EUR.SP00.A)"}, **RANGE_IN, **LAST_IN},
     "outputs": OUT, "source": "https://data-api.ecb.europa.eu/service/data/",
     "run": _ecb, "example": {"dataset": "EXR", "key": "D.USD.EUR.SP00.A", "last": 5}},
    {"id": "finance.worldbank.indicator", "category": "finance", "cost": "free", "policy": POLICY["worldbank"],
     "title": "세계은행 지표", "description": "나라별 세계은행 지표(GDP·물가·인구 등)",
     "inputs": {"indicator": {"type": "string", "required": True, "description": "지표 코드(예: NY.GDP.MKTP.CD)"},
                "country": {"type": "string", "required": False, "description": "나라 코드(예: KR, 기본 all)"}, **RANGE_IN, **LAST_IN},
     "outputs": OUT, "source": "https://api.worldbank.org/v2/",
     "run": _worldbank, "example": {"indicator": "NY.GDP.MKTP.CD", "country": "KR", "last": 5}},
    {"id": "finance.dbnomics.series", "category": "finance", "cost": "free", "policy": POLICY["dbnomics"],
     "title": "DBnomics 계열(FRED·IMF·OECD 등 재배포)", "description": "제공기관/데이터셋/계열 코드로 공개 통계 계열(fred·imf·oecd·bis 대신)",
     "inputs": {"series": {"type": "string", "required": True, "description": "예: FED/H15/RIFLGFCY10_N.B"}, **LAST_IN},
     "outputs": OUT, "source": "https://api.db.nomics.world/v22/series/",
     "run": _dbnomics, "example": {"series": "FED/H15/RIFLGFCY10_N.B", "last": 5}},
]
