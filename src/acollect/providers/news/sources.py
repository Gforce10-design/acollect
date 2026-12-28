"""뉴스 공급자 5개(열쇠 없음): Hacker News 둘, GDELT 기사 목록, 공개 피드 읽기, 공식 기관 보도자료.

피드 둘은 통합 피드(feeds.py)의 받는 문과 읽는 함수를 그대로 쓴다: https만, robots.txt 확인, 언론사 사이트 막음, 5MB 상한.
기사 본문은 가져오지 않는다. 본문은 read로 한 건씩 읽는다.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from ... import feeds, netguard
from .._gate import NETWORK_ERRORS, as_json, excerpt, fetch, fetch_json, html_to_text, limit_in, need, reading, settings, text_in
from .._http import ProviderHTTPError, _pace, classify

ALGOLIA, FIREBASE, GDELT_HOST = "hn.algolia.com", "hacker-news.firebaseio.com", "api.gdeltproject.org"
OFFICIAL = {
    "fed-press": ("미국 연준 보도자료", feeds.RSS["fed"]["fed"]),
    "sec-press": ("미국 SEC 보도자료", feeds.RSS["sec"]["sec"]),
    "ecb-press": ("유럽중앙은행 보도자료", feeds.RSS["ecb"]["ecb"]),
    "bok-news": ("한국은행 보도자료", "https://www.bok.or.kr/portal/bbs/P0000559/news.rss"),
    "bls-latest": ("미국 노동통계국 최신 발표", feeds.RSS["bls"]["bls/bls_latest"]),
}
_API_ROBOTS = {"robots_checked": (), "robots": "확인하지 않음(설명서가 있는 공식 API)"}
_FEED = {"auth": "열쇠 없음", "rate": "호스트마다 1초 간격", "min_interval": 1.0,
         "data_license": "피드 글은 각 발행처 몫. 제목·링크·요약만 받음", "fulltext": "본문 없음",
         "source": "https://www.rfc-editor.org/rfc/rfc9309"}
POLICY = {
    "hn": {"auth": "열쇠 없음", "rate": "Firebase는 제한 없음 명시, Algolia는 IP당 시간당 10,000건", "min_interval": 0.2,
           "hosts": (ALGOLIA, FIREBASE), **_API_ROBOTS, "data_license": "글은 작성자 몫, API는 공개 제공(YC 이용 약관)",
           "fulltext": "글 본문 없음(제목·링크만)", "source": "https://github.com/HackerNews/API"},
    "gdelt": {"auth": "열쇠 없음", "rate": "5초에 한 번(원천 안내). 넘으면 429로 거절하고, 다시 묻지 않음", "min_interval": 5.5,
              "hosts": (GDELT_HOST,), **_API_ROBOTS,
              "data_license": "GDELT 자료는 출처를 적으면 쓸 수 있음. 기사는 각 언론사 몫",
              "fulltext": "기사 목록(제목·주소·언론사·언어·시각)만", "source": "https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/"},
    "official": {**_FEED, "hosts": tuple(netguard.parse_http_url(u).host for _, u in OFFICIAL.values()), "robots_checked": ("모든 호스트",),
                 "robots": "확인함. 막혀 있으면 읽지 않음"},
    "feed": {**_FEED, "hosts": ("부르는 사람이 준 주소",), "robots_checked": ("모든 호스트",),
             "robots": "확인함. 막혀 있으면 읽지 않음. 언론사 사이트와 설정의 금지 사이트는 열지 않음"},
}
HN_LISTS = {"top": "topstories", "new": "newstories", "best": "beststories", "ask": "askstories", "show": "showstories"}


# ── Hacker News ─────────────────────────────────────────────────────
def _hn_page(item_id) -> str:
    return f"https://news.ycombinator.com/item?id={item_id}"


def pick_hn_search(r: dict) -> dict:
    return {"total": r.get("nbHits"), "results": [
        {"id": h["objectID"], "title": h.get("title") or h.get("story_title"), "url": h.get("url") or h.get("story_url"),
         "points": h.get("points"), "comments": h.get("num_comments"), "author": h.get("author"),
         "created": h.get("created_at"), "self": _hn_page(h["objectID"])} for h in need(r, "hits")]}


def _hn_search(o):
    sort = text_in(o, "sort", r"date|relevance", "date면 최신순", default="relevance")
    params = {"query": text_in(o, "query"), "tags": text_in(o, "tags", r"[A-Za-z0-9_,()]+", "story·comment·ask_hn·show_hn", default="story"),
              "hitsPerPage": limit_in(o, 20, 100)}
    r = fetch_json(POLICY["hn"], f"https://{ALGOLIA}/api/v1/{'search_by_date' if sort == 'date' else 'search'}", params)
    with reading():
        return pick_hn_search(r)


def _hn_stories(o):
    kind, limit = text_in(o, "list", "|".join(HN_LISTS), "·".join(HN_LISTS), default="top"), limit_in(o, 10, 30)
    ids = fetch_json(POLICY["hn"], f"https://{FIREBASE}/v0/{HN_LISTS[kind]}.json", kind=list)
    if not ids:
        raise ProviderHTTPError("bad_response", "글 번호 목록이 비어 있음", 200)
    out, gone = [], 0
    with reading():
        for n, _ in zip(ids, range(limit)):
            it = as_json(fetch(POLICY["hn"] | {"min_interval": 0.05}, f"https://{FIREBASE}/v0/item/{int(n)}.json"))
            if it is None or it.get("deleted") or it.get("dead"):
                gone += 1
                continue
            out.append({"id": it["id"], "title": it.get("title"), "url": it.get("url"), "points": it.get("score"),
                        "comments": it.get("descendants"), "author": it.get("by"),
                        "created": feeds.iso(datetime.fromtimestamp(it["time"], timezone.utc)), "self": _hn_page(it["id"])})
    return {"list": kind, "results": out, "deleted": gone}


# ── GDELT ───────────────────────────────────────────────────────────
def pick_gdelt(raw: bytes) -> dict:
    """0건이면 GDELT는 빈 묶음({})을 준다. 질의가 틀리면 200으로 안내 글을 주는데, 그것은 0건이 아니라 실패다."""
    try:
        r = as_json(raw)
    except ProviderHTTPError:
        raise ProviderHTTPError("bad_request", f"GDELT가 목록 대신 준 글: {excerpt(raw)}", 200) from None
    return {"results": [{"title": a["title"], "url": a["url"], "domain": a.get("domain"), "language": a.get("language"),
                         "country": a.get("sourcecountry"), "seen": a.get("seendate")} for a in (need(r, "articles") if r != {} else [])]}


def _gdelt(o):
    params = {"query": text_in(o, "query"), "mode": "artlist", "format": "json", "maxrecords": limit_in(o, 20, 250),
              "timespan": text_in(o, "timespan", r"[1-9]\d{0,2}(min|h|d|w|m)", "예: 15min, 6h, 1d, 2w, 3m", default="1d"), "sort": "datedesc"}
    raw = fetch(POLICY["gdelt"], f"https://{GDELT_HOST}/api/v2/doc/doc", params)
    with reading():
        return pick_gdelt(raw)


# ── 피드 ────────────────────────────────────────────────────────────
def _feed_title(raw: bytes) -> str | None:
    for el in ET.fromstring(raw).iter():
        if el.tag.rsplit("}", 1)[-1] in ("channel", "feed"):
            return next(((c.text or "").strip() for c in el if c.tag.rsplit("}", 1)[-1] == "title"), None)
    return None


def read_feed(url: str, limit: int) -> dict:
    target = netguard.parse_http_url(url)
    if target is None or target.scheme != "https":
        raise ValueError("url 형식이 아닙니다: https로 시작하는 RSS·Atom 주소")
    _pace(target.host, _FEED["min_interval"])
    try:
        raw = feeds._get(url, settings(), target.host)
        items = feeds.parse_xml(raw, "feed", url, untitled=True)
    except feeds.FeedError as e:
        status = re.fullmatch(r"HTTP (\d+)", str(e))
        code = int(status[1]) if status else None
        raise ProviderHTTPError(classify(code) if code and code >= 400 else "bad_response", str(e), code, retry_after=getattr(e, "retry_after", ())) from None
    except NETWORK_ERRORS as e:
        raise ProviderHTTPError("network", type(e).__name__) from None
    items.sort(key=lambda i: i["_time"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)  # 시각 없는 글은 뒤
    return {"url": url, "feed_title": _feed_title(raw), "received": len(items), "results": [
        {"title": i["title"], "url": i["url"], "published": i["published"], "summary": html_to_text(i["_summary"])[:500]}
        for i, _ in zip(items, range(limit))]}


def _feed(o):
    return read_feed(text_in(o, "url"), limit_in(o, 30, 200))


def _official(o):
    name = text_in(o, "name", "|".join(OFFICIAL), ", ".join(OFFICIAL))
    return {"name": OFFICIAL[name][0]} | read_feed(OFFICIAL[name][1], limit_in(o, 30, 200))


def _n(top: int, default: int) -> dict:
    return {"limit": {"type": "integer", "required": False, "description": f"결과 수(1~{top}, 기본 {default})"}}


PROVIDERS = [
    {"id": "news.hn.search", "category": "news", "cost": "free", "policy": POLICY["hn"],
     "title": "Hacker News 찾기", "description": "낱말로 Hacker News 글·댓글 찾기(Algolia 공식 API)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말"},
                "tags": {"type": "string", "required": False, "description": "story(기본)·comment·ask_hn·show_hn"},
                "sort": {"type": "string", "required": False, "description": "date면 최신순"}, **_n(100, 20)},
     "outputs": "총 건수·글 목록(제목·링크·점수·댓글 수, self는 Hacker News 글 주소)", "source": f"https://{ALGOLIA}/api/v1/search",
     "run": _hn_search, "example": {"query": "nvidia", "limit": 3}},
    {"id": "news.hn.stories", "category": "news", "cost": "free", "policy": POLICY["hn"],
     "title": "Hacker News 첫 화면 목록", "description": "top·new·best·ask·show 목록(Firebase 공식 API)",
     "inputs": {"list": {"type": "string", "required": False, "description": "top(기본)·new·best·ask·show"}, **_n(30, 10)},
     "outputs": "글 목록(제목·링크·시각, self는 Hacker News 글 주소)", "source": f"https://{FIREBASE}/v0/",
     "run": _hn_stories, "example": {"list": "top", "limit": 3}},
    {"id": "news.gdelt.search", "category": "news", "cost": "free", "policy": POLICY["gdelt"],
     "title": "GDELT 세계 뉴스 기사 찾기", "description": "전 세계 언론 기사 목록을 낱말·기간으로(65개 언어, 5초에 한 번)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말(문구는 \"...\", sourcelang:korean 등)"},
                "timespan": {"type": "string", "required": False, "description": "기간(15min·6h·1d·2w·3m, 기본 1d)"}, **_n(250, 20)},
     "outputs": "기사 목록(제목·주소·언론사·언어·나라·시각)", "source": f"https://{GDELT_HOST}/api/v2/doc/doc",
     "run": _gdelt, "example": {"query": "\"export controls\"", "timespan": "3d", "limit": 3}},
    {"id": "news.feed.read", "category": "news", "cost": "free", "policy": POLICY["feed"],
     "title": "공개 피드 읽기(RSS·Atom)", "description": "피드 주소 하나의 최근 글 제목·링크·시각(robots.txt가 막으면 안 읽음)",
     "inputs": {"url": {"type": "string", "required": True, "description": "RSS·Atom 주소(https)"}, **_n(200, 30)},
     "outputs": "피드 제목·글 목록", "source": "각 피드 발행처",
     "run": _feed, "example": {"url": "https://www.federalreserve.gov/feeds/press_all.xml", "limit": 3}},
    {"id": "news.feed.official", "category": "news", "cost": "free", "policy": POLICY["official"],
     "title": "공식 기관 보도자료", "description": f"연준·SEC·ECB·한국은행·미국 노동통계국 보도자료 피드({', '.join(OFFICIAL)})",
     "inputs": {"name": {"type": "string", "required": True, "description": f"이름: {', '.join(OFFICIAL)}"}, **_n(200, 30)},
     "outputs": "기관 이름·글 목록", "source": "각 기관 공식 피드", "run": _official, "example": {"name": "bok-news", "limit": 3}},
]
