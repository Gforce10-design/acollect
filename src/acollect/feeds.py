"""통합 피드: 연준·SEC·ECB·BLS 보도자료 RSS와 로이터·블룸버그·야후 공식 Bluesky를 한 목록으로 낸다.

- 요청은 모두 transport.py를 지나고 robots.txt를 확인한다. 언론사 사이트는 열지 않는다(NEWS_SITES는 어떤 요청에서도 막는다).
- 「알림」은 새 글 결과를 만들어 이력(store의 feed_seen)에 적는 그 순간이다. 명령줄과 MCP 도구가 같은 이력을 쓴다.
- 지연은 앞 확인 뒤에 발행된 글에만 낸다. 앞 확인 때 이미 있었을 글까지 재면 지연이 부푼다.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import netguard, policy, robots, transport, verdict
from .adapters import RefusedStop

PRIMARY = ("fed", "sec", "ecb", "bls")
WIRE = ("reuters", "bloomberg", "yahoo")
GROUPS = {"all": PRIMARY + WIRE, "primary": PRIMARY, "wire": WIRE}
RSS = {
    "fed": {"fed": "https://www.federalreserve.gov/feeds/press_all.xml"},
    "sec": {"sec": "https://www.sec.gov/news/pressreleases.rss"},
    "ecb": {"ecb": "https://www.ecb.europa.eu/rss/press.html"},
    "bls": {f"bls/{n}": f"https://www.bls.gov/feed/{n}.rss" for n in ("cpi", "empsit", "ppi", "bls_latest")},
}
BSKY = {"reuters": "reuters.com", "bloomberg": "bloomberg.com", "yahoo": "yahoofinance.com"}
BSKY_API = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
SHORT_HOSTS = ("reut.rs", "bloom.bg", "yhoo.it")
NEWS_SITES = ("reuters.com", "bloomberg.com", "yahoo.com", "yahoofinance.com")

MAX_BYTES = 5_000_000
MAX_PAGES = 10
PAGE_SIZE = 100
PAUSE_SECONDS = 0.3
EXPAND_SECONDS = 60.0  # 짧은 링크를 푸는 데 쓰는 전체 시간. 넘으면 남은 것은 짧은 주소 그대로 낸다
HISTORY = "feed:unified"

_WINDOW = re.compile(r"([1-9]\d{0,3})([mhd])")
_DOCTYPE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.I)
_SHORT_TAIL = re.compile(r"\s*(?:https?://)?(?:reut\.rs|bloom\.bg|yhoo\.it)/\S+\s*$")
_TRACKING = re.compile(r"utm_[a-z]+|link_source|taid")
_ATOM = "{http://www.w3.org/2005/Atom}"
_RSS1 = "{http://purl.org/rss/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF"
_DC_DATE = "{http://purl.org/dc/elements/1.1/}date"


class FeedError(Exception):
    """원천이 준 것을 쓸 수 없음(응답 상태, 깨진 글)."""


# ── 입력 ────────────────────────────────────────────────────────────
def resolve_sources(text: str) -> list[str]:
    out: list[str] = []
    for name in (s.strip().lower() for s in text.split(",")):
        if name not in GROUPS and name not in RSS and name not in BSKY:
            raise ValueError(f"모르는 피드 원천: {name!r} (가능: all, primary, wire, {', '.join(GROUPS['all'])})")
        out += [s for s in GROUPS.get(name, (name,)) if s not in out]
    return out


def window_delta(text: str) -> timedelta:
    m = _WINDOW.fullmatch(text.strip().lower())
    if not m:
        raise ValueError(f"틀린 기간: {text!r} (예: 30m, 1h, 7d)")
    return timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m[2]]: int(m[1])})


# ── 시각 ────────────────────────────────────────────────────────────
def parse_time(raw) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip()
    for read in (lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")), parsedate_to_datetime):
        try:
            t = read(raw)
            return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if t else None


def _day_only(raw: str) -> bool:
    """시·분 없이 날짜만 적은 발행 시각(자정으로만 적은 것 포함). 실제로 언제 나왔는지 모른다."""
    return re.search(r"\d:\d\d", raw) is None or re.search(r"(?:^|[T ])00:00(?::00(?:\.0+)?)?(?![\d:])", raw) is not None


# ── 원천이 준 글 읽기 ───────────────────────────────────────────────
def _item(source: str, feed: str, guid: str, title: str, url: str | None, raw_time, post: str | None = None, summary: str = "") -> dict:
    t = parse_time(raw_time)
    return {"_guid": guid, "_time": t, "_day_only": bool(t) and _day_only(raw_time), "_feed": feed, "_summary": summary,
            "source": source, "title": re.sub(r"\s+", " ", title).strip(), "url": url, "self": post, "published": iso(t)}


def _clean(url: str) -> str:
    """추적용 꼬리표를 뗀다. 주소로 읽히지 않으면 그대로 둔다."""
    p = netguard.parse_http_url(url)
    if p is None:
        return url
    query = [kv for kv in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.fullmatch(kv[0])]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(query), ""))


def parse_xml(raw: bytes, source: str, feed: str, *, untitled: bool = False) -> list[dict]:
    """RSS 2.0·RSS 1.0(RDF)·Atom. untitled이면 제목 없는 글도 낸다(news.feed.read)."""
    # UTF-16처럼 글자 사이에 0이 끼는 부호로 적은 선언도 잡는다.
    if _DOCTYPE.search(raw.replace(b"\x00", b"").decode("latin-1")):
        raise FeedError("XML에 DOCTYPE 또는 ENTITY 선언이 있어 거부함")
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError, LookupError) as e:
        raise FeedError(f"XML을 읽지 못함: {e}") from None
    out = []
    for ns, it in [(ns, it) for ns in ("", _RSS1) for it in root.iter(ns + "item")]:
        title, link = it.findtext(ns + "title") or "", (it.findtext(ns + "link") or "").strip()
        when = it.findtext("pubDate") or it.findtext(_DC_DATE)
        guid = (it.findtext("guid") or link or title).strip()
        if title.strip() or untitled:
            out.append(_item(source, feed, f"{source}:{guid}", title, _clean(link) if link else None, when, summary=it.findtext(ns + "description") or ""))
    for it in root.iter(_ATOM + "entry"):
        title = it.findtext(_ATOM + "title") or ""
        links = {e.get("rel", "alternate"): (e.get("href") or "").strip() for e in it.iter(_ATOM + "link")}
        link = links.get("alternate") or next(iter(links.values()), "")
        when = it.findtext(_ATOM + "published") or it.findtext(_ATOM + "updated")
        guid = (it.findtext(_ATOM + "id") or link or title).strip()
        if title.strip() or untitled:
            out.append(_item(source, feed, f"{source}:{guid}", title, _clean(link) if link else None, when, summary=it.findtext(_ATOM + "summary") or it.findtext(_ATOM + "content") or ""))
    if root.tag not in ("rss", _RDF, _ATOM + "feed") and not out:
        raise FeedError("RSS나 Atom이 아닌 응답")
    return out


def _post_link(record: dict) -> str | None:
    uri = ((record.get("embed") or {}).get("external") or {}).get("uri")
    if uri:
        return uri
    for facet in record.get("facets") or []:
        for f in facet.get("features") or []:
            if f.get("$type") == "app.bsky.richtext.facet#link" and f.get("uri"):
                return f["uri"]
    return None


def parse_posts(entries: list, source: str) -> list[dict]:
    """그 계정이 직접 쓴 글만. 재게시는 원문 알림이 아니다."""
    out, actor = [], BSKY[source]
    for e in entries:
        post = e.get("post") or {}
        if e.get("reason") or (post.get("author") or {}).get("handle", "").lower() != actor or not post.get("uri"):
            continue
        rec = post.get("record") or {}
        text = (rec.get("text") or "").strip()
        out.append(_item(source, source, post["uri"], _SHORT_TAIL.sub("", text) or text, _post_link(rec), rec.get("createdAt"),
                         f"https://bsky.app/profile/{actor}/post/{post['uri'].rsplit('/', 1)[-1]}"))
    return out


def _listed_at(entry: dict) -> datetime | None:
    """목록에서 이 글이 놓인 시각. 재게시는 원문이 아니라 재게시된 시각이다."""
    if entry.get("reason"):
        return parse_time(entry["reason"].get("indexedAt"))
    post = entry.get("post") or {}
    times = [t for t in (parse_time((post.get("record") or {}).get("createdAt")), parse_time(post.get("indexedAt"))) if t]
    return min(times, default=None)


# ── 받기 ────────────────────────────────────────────────────────────
def _get(url: str, cfg, only_host: str | None = None) -> bytes:
    """only_host를 주면 다른 호스트로 옮겨 가지 않는다(news.feed.*)."""
    r = transport.request(url, timeout=cfg.timeout, max_bytes=MAX_BYTES, deny_hosts=(*cfg.deny_hosts, *NEWS_SITES),
                          headers={"User-Agent": robots.DEFAULT_USER_AGENT, "Accept": "*/*"},
                          require_https=True, check_robots=True, allowed_exact_host=only_host, engine_tag="feed")
    if r.status != 200:
        failed = FeedError(f"HTTP {r.status}")
        failed.retry_after = r.retry_after
        raise failed
    if r.truncated:
        raise FeedError(f"응답이 {MAX_BYTES}바이트를 넘어 잘림")
    return r.body


def _read_rss(source: str, feed: str, cutoff: datetime, cfg) -> tuple[list[dict], dict]:
    items = parse_xml(_get(RSS[source][feed], cfg), source, feed)
    oldest = min((i["_time"] for i in items if i["_time"]), default=None)
    done = oldest is not None and oldest <= cutoff
    why = None if done else "피드에 실린 가장 오래된 글이 기간 안쪽" if oldest else "발행 시각이 적힌 글이 없음"
    return items, {"window_covered": done, "read_back_to": iso(oldest), "not_covered_reason": why, "pages": 1}


def _read_bsky(source: str, cutoff: datetime, cfg) -> tuple[list[dict], dict]:
    items, cursor, used, back_to, pages, why = [], None, set(), None, 0, None
    while True:
        if pages == MAX_PAGES:
            why = f"쪽 수 상한({MAX_PAGES}쪽)"
            break
        if pages:
            time.sleep(PAUSE_SECONDS)
        query = {"actor": BSKY[source], "filter": "posts_no_replies", "limit": PAGE_SIZE} | ({"cursor": cursor} if cursor else {})
        try:
            page = json.loads(_get(BSKY_API + "?" + urllib.parse.urlencode(query), cfg))
            entries = page["feed"]
            items += parse_posts(entries, source)
            listed = [t for t in map(_listed_at, entries) if t]
            cursor = page.get("cursor")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise FeedError(f"Bluesky 응답을 읽지 못함: {type(e).__name__}") from None
        pages += 1
        if listed:
            back_to = listed[-1]
            if back_to <= cutoff:
                break
        if not cursor or not entries:
            why = "다음 쪽 표시가 없어짐"
            break
        if cursor in used:
            why = "다음 쪽 표시가 되풀이됨"
            break
        used.add(cursor)
    return items, {"window_covered": why is None, "read_back_to": iso(back_to), "not_covered_reason": why, "pages": pages}


def _failure(e: Exception) -> dict:
    if isinstance(e, RefusedStop):
        return {"kind": "refused", "reason": str(e)} | ({"hint": e.hint} if e.hint else {})
    if isinstance(e, policy.Denied):
        return {"kind": "denied", "reason": str(e)}
    return {"kind": "failed", "reason": str(e) if isinstance(e, FeedError) else f"{type(e).__name__}: {e}"[:300]}


def _expand(items: list[dict], cfg) -> int:
    """짧은 링크가 가리키는 주소로 url을 바꾼다. 못 푼 것은 짧은 주소 그대로 두고 그 수를 낸다."""
    left, stopped, end = 0, set(), time.monotonic() + EXPAND_SECONDS
    for i in items:
        parsed = netguard.parse_http_url(i["url"] or "")
        if parsed is None or parsed.host not in SHORT_HOSTS:
            continue
        target = None
        if parsed.host not in stopped and time.monotonic() < end:
            try:
                target = transport.head_location(i["url"], allowed_hosts=SHORT_HOSTS, timeout=min(cfg.timeout, 15),
                                                 deny_hosts=(*cfg.deny_hosts, *NEWS_SITES),
                                                 user_agent=robots.DEFAULT_USER_AGENT)
            except RefusedStop:
                stopped.add(parsed.host)
            except Exception:  # 링크 하나를 못 풀어도 글은 알린다
                pass
            time.sleep(PAUSE_SECONDS / 3)
        if target:
            i["url"] = _clean(target)
        else:
            left += 1
    return left


# ── 한 번 부르기 ────────────────────────────────────────────────────
def watch(cfg, store=None, *, query: str = "", window: str = "1h", sources: str = "all", new_only: bool = False, clock=None) -> dict:
    names, delta = resolve_sources(sources), window_delta(window)
    if new_only and store is None:
        raise ValueError("이력을 쓰지 않으면 새 글을 가릴 수 없습니다(--no-store와 --new-only를 같이 쓸 수 없음)")
    clock = clock or (lambda: datetime.now(timezone.utc))
    cutoff = clock() - delta
    items, feeds, checked = {}, [], {}
    for source in names:
        refused = None
        for feed in RSS.get(source, {source: None}):
            row = {"source": source, "feed": feed}
            feeds.append(row)
            if refused:
                row |= {"ok": False, "kind": "refused", "reason": f"같은 원천의 앞 요청이 거절되어 보내지 않음({refused})"}
                continue
            try:
                got, cover = _read_rss(source, feed, cutoff, cfg) if source in RSS else _read_bsky(source, cutoff, cfg)
            except Exception as e:  # 한 원천의 실패가 나머지를 막지 않는다
                row |= {"ok": False} | _failure(e)
                if isinstance(e, RefusedStop) and e.reason == "refused":
                    refused = feed
                continue
            checked[feed] = clock()
            recent = [i for i in got if i["_time"] is None or i["_time"] >= cutoff]
            row |= {"ok": True, "received": len(got), "in_window": len(recent)} | cover
            if not recent:
                row["reason"] = "기간 안 새 글 0건"
            for i in recent:
                items.setdefault(i["_guid"], i)
            time.sleep(PAUSE_SECONDS)

    words = query.lower().split()
    found = [i for i in items.values() if all(w in i["title"].lower() for w in words)]
    found.sort(key=lambda i: i["_time"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    for i in found:
        i["new"] = None
        if i["_time"] is None:
            i["published_note"] = "원천이 발행 시각을 적지 않았거나 읽을 수 없어 기간을 가리지 못함"

    if store is None:
        left = _expand(found, cfg)
    else:
        known = store.feed_known(HISTORY, [i["_guid"] for i in found])
        left = _expand([i for i in found if i["_guid"] not in known], cfg)
        before = store.feed_checks()
        now = clock()
        fresh = store.feed_mark(HISTORY, [i["_guid"] for i in found], now.isoformat(), {f: t.isoformat() for f, t in checked.items()})
        for i in found:
            i["new"] = i["_guid"] in fresh
            if i["new"]:
                i["notified"] = iso(now)
                i["delay_seconds"], i["delay_note"] = _delay(i, before.get(i["_feed"]), now)
        news = [_shown(i) for i in found if i["new"]]
        if news:
            store.save(kind="feed", source=",".join(names), engine="feed", status=f"결과 {len(news)}건", text=news,
                       title=f"feed {','.join(names)} {query}".strip(), meta={"window": window, "new": len(news)})
        store.db.commit()  # 알림 기록과 보관을 한 번에 확정한다. 앞에서 실패하면 둘 다 남지 않아 다음에 다시 새 글이다

    shown = [_shown(i) for i in found if i["new"] or not new_only]
    failed = [f for f in feeds if not f["ok"]]
    out = {"ok": len(failed) < len(feeds), "query": query, "window": window, "sources": names, "count": len(shown),
           "new": sum(i["new"] for i in found) if store else None,
           "window_covered": all(f.get("window_covered") for f in feeds),
           "short_links_left": left, "feeds": feeds, "errors": failed, "items": shown,
           "lines": [f"{i['published'] or '시각 없음'} [{i['source']}] {i['title']}" for i in shown]}
    if not out["ok"]:
        blocked = all(f["kind"] != "failed" for f in failed)
        out |= {"error": "all_feeds_failed", "result_status": verdict.STATUS_BLOCKED if blocked else verdict.STATUS_ORIGIN_ERROR}
    else:
        out["result_status"] = f"결과 {len(shown)}건" if shown else verdict.STATUS_EMPTY
    return out


def _shown(i: dict) -> dict:
    return {k: v for k, v in i.items() if not k.startswith("_")}


def _delay(i: dict, before: str | None, now: datetime) -> tuple[int | None, str | None]:
    t = i["_time"]
    if t is None:
        return None, "발행 시각이 없음"
    if before is None:
        return None, "이 원천을 처음 읽음"
    if i["_day_only"]:
        return None, "발행 시각이 날짜로만 적힘"
    if t <= datetime.fromisoformat(before):
        return None, "앞 확인 때 이미 있었을 수 있음"
    if t > now:
        return None, "발행 시각이 알린 시각보다 뒤로 적힘"
    return int((now - t).total_seconds()), None
