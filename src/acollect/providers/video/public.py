"""유튜브 공개 영상 정보 공급자(열쇠·계정 없음).

- 먼저 정식 oembed에 묻고, 되면 영상 쪽에서 공개로 적힌 구조화 자료(meta, 마이크로데이터, JSON-LD)만 더 읽는다.
  oembed가 거절하거나 실패하면 영상 쪽을 묻지 않는다.
- robots.txt를 확인한다. 막힌 경로(/youtubei/, /api/timedtext 등)는 부르지 않고, 쪽에 자막이나 영상 파일 주소가 있어도
  읽지 않으므로 결과에 나오지 않는다. 스크립트 속 자료도 읽지 않는다.
- 동의·로그인·봇 확인 화면이면 우회하지 않고 까닭을 적는다. 받지 못한 칸은 비우고 missing에 칸마다 까닭을 적는다.
  받은 칸이 하나도 없으면 빈 결과가 아니라 실패다.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl

from ... import netguard, policy
from ...adapters import RefusedStop
from ...adapters.extractors import _decode
from .._gate import as_json, fetch, html_to_text, reading, text_in
from .._http import ProviderHTTPError, answered

YT = "www.youtube.com"
POLICY = {
    "auth": "열쇠·계정 없음", "rate": "공식 수치 없음. 1초 간격", "min_interval": 1.0, "hosts": (YT,), "robots_checked": (YT,),
    "robots": "확인함. 막혀 있으면 읽지 않음", "data_license": "제목·설명은 올린 사람 몫",
    "fulltext": "영상·소리·자막은 받지 않음. 제목·채널과 쪽에 공개로 적힌 날짜·길이·설명만", "source": "https://oembed.com/",
}
_YT_ID = r"[A-Za-z0-9_-]{11}"
_WALLS = (  # 화면에 보이는 글에서만 찾는다. 구조화 자료가 없을 때 그 까닭을 가리는 데 쓴다
    ("동의 화면", re.compile(r"before you continue to|동의하기 전에|계속하기 전에|consent\.youtube", re.I)),
    ("봇 확인 화면", re.compile(r"not a (?:ro)?bot|unusual traffic|verify (?:to continue|you are human)|captcha|please wait|로봇이 아님|비정상적인 트래픽", re.I)),
    ("로그인 화면", re.compile(r"\b(?:log|sign) in to\b|로그인하여|로그인하세요", re.I)),
)


# ── 주소 ────────────────────────────────────────────────────────────
def youtube_id(o: dict) -> str:
    kinds = "유튜브 영상 번호 11자, 또는 watch·youtu.be·shorts·live 주소"
    text = text_in(o, "url")
    if re.fullmatch(_YT_ID, text):
        return text
    p, found = netguard.parse_http_url(text), None
    if p is None or "@" in p.netloc or p.port not in (80, 443):
        pass
    elif p.host == "youtu.be":
        found = re.fullmatch(rf"/({_YT_ID})/?", p.path)
    elif p.host in ("youtube.com", YT, "m.youtube.com"):
        if p.path.rstrip("/") == "/watch":
            ids = [v for k, v in parse_qsl(p.query) if k == "v"]
            found = re.fullmatch(f"({_YT_ID})", ids[0]) if len(ids) == 1 else None
        else:
            found = re.fullmatch(rf"/(?:shorts|live)/({_YT_ID})/?", p.path)
    if not found:
        raise ValueError(f"url 형식이 아닙니다: {kinds}")
    return found[1]


# ── 받기 ────────────────────────────────────────────────────────────
def _wall(raw: bytes) -> str | None:
    text = html_to_text(_decode(raw, "")[:400_000])
    title = re.search(rb"<title[^>]*>(.{0,300}?)</title>", raw, re.I | re.S)
    text = (title[1].decode("utf-8", "replace") if title else "") + "\n" + text
    return next((name for name, sign in _WALLS if sign.search(text)), None)


def _said(e: ProviderHTTPError) -> str:
    """원천이 준 상태와 글을 그대로 붙인다."""
    answer = getattr(e, "answer", None)
    return f"{e}" + (f", 원천의 글: {answer}" if answer else "")


def _oembed(page: str, video: str) -> dict:
    try:
        raw = fetch(POLICY, f"https://{YT}/oembed", {"url": page, "format": "json"})
    except ProviderHTTPError as e:
        raise ProviderHTTPError(e.kind, _said(e).removeprefix(f"{e.kind}: "), e.status, e.attempts, e.retry_after) from None
    if raw.lstrip()[:1] == b"<" and (wall := _wall(raw)):
        raise RefusedStop(f"{YT}: 자료 대신 {wall}", reason="wall")
    data = as_json(raw)
    if not isinstance(data, dict):
        raise ProviderHTTPError("bad_response", "oembed 답이 JSON 묶음이 아님", 200)
    if video not in raw.decode("utf-8", "replace"):
        raise ProviderHTTPError("bad_response", "oembed 답이 이 영상의 것인지 확인되지 않음", 200)
    return data


class _Page(HTMLParser):
    """meta, 마이크로데이터의 VideoObject, JSON-LD만 모은다. 다른 스크립트는 버린다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.item: dict[str, str] = {}
        self.ld: list[str] = []
        self._in_video = self._in_ld = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if a.get("itemtype", "").rstrip("/").endswith("schema.org/VideoObject"):
            self._in_video = True
        value = a.get("content") if tag == "meta" else a.get("href") if tag == "link" else None
        if value:
            for name in (a.get("property"), a.get("name"), "canonical" if tag == "link" and a.get("rel") == "canonical" else None):
                if name:
                    self.meta.setdefault(name.lower(), value)
            if self._in_video and a.get("itemprop"):
                self.item.setdefault(a["itemprop"], value)
        if tag == "script":
            self._in_ld = a.get("type", "").lower() == "application/ld+json"
            if self._in_ld:
                self.ld.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_ld = False

    def handle_data(self, data):
        if self._in_ld:
            self.ld[-1] += data


def _ld_videos(texts: list[str]):
    """JSON-LD의 VideoObject들. 깨진 덩어리는 건너뛴다."""
    for text in texts:
        try:
            todo = [json.loads(text)]
        except (ValueError, RecursionError):
            continue
        while todo:
            x = todo.pop()
            if isinstance(x, list):
                todo += x
            elif isinstance(x, dict):
                if x.get("@type") == "VideoObject" or isinstance(x.get("@type"), list) and "VideoObject" in x["@type"]:
                    yield {k: v for k, v in x.items() if isinstance(v, str)}
                todo += [x[k] for k in ("@graph", "mainEntity", "video") if k in x]


def _seconds(text: str | None) -> int | None:
    """ISO 8601 길이(PT1H2M3S) → 초. 0이거나 읽을 수 없으면 None."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?)?", text or "")
    return sum(int(n or 0) * k for n, k in zip(m.groups(), (86400, 3600, 60, 1))) or None if m else None


def _day(text: str | None) -> str | None:
    text = (text or "").strip()
    return text if re.fullmatch(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?", text) else None


def read_page(raw: bytes, video: str) -> tuple[dict, str | None]:
    """영상 쪽에 공개로 적힌 (올린 날짜·길이·설명, 통째로 못 읽은 까닭)."""
    p = _Page()
    p.feed(_decode(raw, ""))
    p.close()
    named = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(video)}(?![A-Za-z0-9_-])")
    # 같은 영상의 자료만 쓴다. 쪽이 다른 영상으로 옮겨 갔거나 추천 영상의 자료가 섞일 수 있다
    pieces = [x for x in (p.item, *_ld_videos(p.ld))
              if any(named.search(x.get(k, "")) for k in ("identifier", "videoId", "@id", "url", "embedUrl", "embedURL", "contentUrl", "mainEntityOfPage"))]
    if any(named.search(p.meta.get(k, "")) for k in ("og:url", "canonical", "og:video:url", "al:web:url")):
        pieces.append({"uploadDate": p.meta.get("video:release_date") or p.meta.get("og:video:release_date", ""),
                       "description": p.meta.get("og:description") or p.meta.get("description", ""),
                       "duration": f"PT{s}S" if (s := p.meta.get("video:duration") or p.meta.get("og:video:duration", "")).isdecimal() else ""})
    if not pieces:
        wall = _wall(raw)
        return {}, f"영상 쪽 대신 {wall}. 우회하지 않음" if wall else "영상 쪽에 이 영상의 구조화 자료가 없음"
    first = lambda *found: next((x for x in found if x), None)  # noqa: E731
    return {"uploaded": first(*(_day(x.get(k)) for k in ("uploadDate", "datePublished") for x in pieces)),
            "duration_seconds": first(*(_seconds(x.get("duration")) for x in pieces)),
            "description": first(*(x.get("description", "").strip() for x in pieces))}, None


def _details(page: str, video: str) -> tuple[dict, dict]:
    """영상 쪽에서 더 읽는다. 못 읽어도 oembed로 받은 것은 살리고, 빈 칸마다 까닭을 적는다. 둘째는 원천이 오류로 답했을 때의 상태와 대기 헤더."""
    got, why, told = {}, None, {}
    try:
        raw = fetch(POLICY, page, accept="text/html")
        with reading():
            got, why = read_page(raw, video)
    except (RefusedStop, policy.Denied) as e:
        why, told = f"영상 쪽을 읽지 못함(거절): {e}", answered(e)
    except ProviderHTTPError as e:
        why, told = f"영상 쪽을 읽지 못함: {_said(e)}", answered(e)
    blank = {"uploaded": "영상 쪽의 구조화 자료에 올린 날짜가 없음", "duration_seconds": "영상 쪽의 구조화 자료에 길이가 없거나 0(생방송 따위)",
             "description": "영상 쪽의 구조화 자료에 설명이 없거나 비어 있음"}
    out = {k: got.get(k) for k in blank}
    return out | {"missing": {k: why or blank[k] for k in blank if out[k] is None}}, told


def _thumbnail(d: dict) -> dict | None:
    url = d.get("thumbnail_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    return {"url": url, "width": d.get("thumbnail_width"), "height": d.get("thumbnail_height")}


def _name(d: dict) -> dict | None:
    name, url = d.get("author_name"), d.get("author_url")
    return {"name": name, "url": url if isinstance(url, str) else None} if isinstance(name, str) and name else None


def _title(d: dict) -> str | None:
    return d["title"] if isinstance(d.get("title"), str) and d["title"].strip() else None


def _basic(d: dict, details: dict, **fields) -> dict:
    """oembed의 칸과 영상 쪽의 칸을 합친다. oembed에서 비어 온 칸에도 까닭을 적는다. 받은 칸이 하나도 없으면 실패다."""
    out = fields | {"thumbnail": _thumbnail(d)} | details
    if not any(v for k, v in out.items() if k not in ("id", "url", "missing")):
        raise ProviderHTTPError("bad_response", "원천이 이 영상의 정보를 하나도 주지 않음. oembed 답에 제목과 채널이 없고, " + details["missing"]["uploaded"], 200)
    out["missing"] = {k: "oembed 답에 없음" for k, v in out.items() if k != "missing" and k not in details and v in (None, "")} | details["missing"]
    return out


def _youtube(o):
    video = youtube_id(o)
    page = f"https://{YT}/watch?v={video}"
    d = _oembed(page, video)
    more, told = _details(page, video)
    if more["description"]:
        more["description_note"] = "쪽의 요약 칸에 적힌 글이라 뒤가 잘렸을 수 있음"
    return _basic(d, more, id=video, url=page, title=_title(d), channel=_name(d)) | ({"not_received": {"what": "영상 쪽"} | told} if told else {})


PROVIDERS = [
    {"id": "video.youtube.info", "category": "video", "cost": "free", "policy": POLICY,
     "title": "유튜브 영상 기본 정보", "description": "영상 하나의 제목·채널·썸네일 주소와 올린 날짜·길이·설명 앞부분(youtube). 자막과 영상 파일은 받지 않음",
     "inputs": {"url": {"type": "string", "required": True, "description": "영상 번호 11자, 또는 watch·youtu.be·shorts·live 주소"}},
     "outputs": "제목·채널·썸네일·올린 날짜·길이(초)·설명. 못 받은 칸은 missing에 까닭", "source": f"https://{YT}/oembed",
     "run": _youtube, "example": {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}},
]
