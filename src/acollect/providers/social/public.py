"""SNS 공급자 6개(계정·열쇠 없음). 공개 글만 읽는다. 글쓰기·로그인·차단 우회는 없다.

Bluesky 글 찾기와 Mastodon 글 찾기는 로그인이 필요해 넣지 않았다. Mastodon과 Lemmy는 서버를 부르는 사람이 고르므로
그 서버의 robots.txt를 확인하고, 자료 요청은 그 서버로만 나간다.
"""
from __future__ import annotations

import re
import urllib.parse

from ...adapters import RefusedStop
from .._gate import fetch_json, html_to_text, limit_in, need, reading, text_in
from .._http import ProviderHTTPError

BSKY_HOST = "public.api.bsky.app"
BSKY = f"https://{BSKY_HOST}/xrpc"
_SERVER = {"hosts": ("부르는 사람이 고른 서버 하나",), "robots_checked": ("고른 서버",), "robots": "확인함. 막혀 있으면 읽지 않음"}
POLICY = {
    "bluesky": {"auth": "열쇠·계정 없음(공개 AppView)", "rate": "IP당 5분에 3,000건(공식 안내)", "min_interval": 0.2,
                "hosts": (BSKY_HOST,), "robots_checked": (), "robots": "확인하지 않음(설명서가 있는 공식 API)",
                "data_license": "글은 작성자 몫. 공개 글만", "fulltext": "글 본문(짧은 글)",
                "source": "https://docs.bsky.app/docs/advanced-guides/rate-limits"},
    "mastodon": {"auth": "열쇠·계정 없음(공개 타임라인). 서버가 공개 접근을 끄면 거절됨", "rate": "IP당 5분에 300건(기본값)",
                 "min_interval": 1.0, **_SERVER, "data_license": "글은 작성자 몫. 공개(public) 글만", "fulltext": "글 본문(HTML → 글자)",
                 "source": "https://docs.joinmastodon.org/api/rate-limits/"},
    "lemmy": {"auth": "열쇠·계정 없음", "rate": "서버마다 다름", "min_interval": 1.0, **_SERVER,
              "data_license": "글은 작성자 몫", "fulltext": "글 제목·링크·본문 앞 1,000자", "source": "https://join-lemmy.org/docs/"},
}
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST = rf"(?=.{{1,253}}$)({_LABEL}\.)+[a-z]{{2,63}}"
_ACTOR = rf"did:plc:[a-z2-7]{{24}}|did:web:[a-z0-9.\-]+|({_LABEL}\.)+[a-z]{{2,63}}"
SORTS = "New|Hot|Active|TopDay|TopWeek|TopMonth|TopYear|TopAll"


def _server(o: dict, default: str) -> str:
    host = text_in(o, "instance", _HOST, "공개 서버 이름(예: mastodon.social)", default=default, clean=str.lower)
    if host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("instance 형식이 아닙니다: 공개 서버 이름(예: mastodon.social)")
    return host


# ── Bluesky ─────────────────────────────────────────────────────────
def _actor(o: dict) -> str:
    return text_in(o, "actor", _ACTOR, "핸들(예: bsky.app) 또는 did", clean=lambda a: a.lstrip("@").lower())


def _bsky(method: str, params: dict) -> dict:
    return fetch_json(POLICY["bluesky"], f"{BSKY}/{method}", params)


def pick_bsky_post(p: dict) -> dict:
    record, author = need(p, "record", dict), need(p, "author", dict)
    who = author["handle"] if author["handle"] != "handle.invalid" else author["did"]
    return {"uri": p["uri"], "url": f"https://bsky.app/profile/{who}/post/{p['uri'].rsplit('/', 1)[-1]}",
            "author": author["handle"], "name": author.get("displayName"), "text": record.get("text"), "created": record.get("createdAt"),
            "likes": p.get("likeCount"), "reposts": p.get("repostCount"), "replies": p.get("replyCount"), "quotes": p.get("quoteCount")}


def _bsky_profile(o):
    p = _bsky("app.bsky.actor.getProfile", {"actor": _actor(o)})
    with reading():
        return {"did": need(p, "did", str), "handle": need(p, "handle", str), "name": p.get("displayName"), "bio": p.get("description"),
                "followers": p.get("followersCount"), "follows": p.get("followsCount"), "posts": p.get("postsCount"), "created": p.get("createdAt")}


def _bsky_posts(o):
    r = _bsky("app.bsky.feed.getAuthorFeed", {"actor": _actor(o), "limit": limit_in(o, 20, 100), "filter": "posts_no_replies"})
    with reading():  # repost: 이 계정이 남의 글을 다시 올린 것
        return {"results": [pick_bsky_post(x["post"]) | {"repost": (x.get("reason") or {}).get("$type") == "app.bsky.feed.defs#reasonRepost"}
                            for x in need(r, "feed")]}


def _post_uri(o: dict) -> str:
    v = text_in(o, "post")
    m = (re.fullmatch(r"https://bsky\.app/profile/([^/]+)/post/([a-z0-9]+)/?", v)
         or re.fullmatch(r"at://([^/]+)/app\.bsky\.feed\.post/([a-z0-9]+)", v))
    if m is None:
        raise ValueError("post 형식이 아닙니다: bsky.app 글 주소 또는 at:// 주소")
    return "at://" + _actor({"actor": m[1]}) + "/app.bsky.feed.post/" + m[2]


def _replies(node: dict, depth: int, out: list) -> list:
    for child in node.get("replies") or []:
        if child.get("post"):  # 지워졌거나 막힌 답글은 글이 오지 않는다
            out.append(pick_bsky_post(child["post"]) | {"depth": depth})
            _replies(child, depth + 1, out)
    return out


def _bsky_thread(o):
    params, limit = {"uri": _post_uri(o), "depth": limit_in(o, 2, 6, "depth")}, limit_in(o, 50, 200)
    r = _bsky("app.bsky.feed.getPostThread", params)
    with reading():
        thread = need(r, "thread", dict)
        if thread.get("blocked"):
            raise RefusedStop(f"{BSKY_HOST}: 작성자가 막아 볼 수 없는 글")
        if not thread.get("post"):
            raise ProviderHTTPError("not_found", "글을 찾지 못함(지워졌거나 비공개)", 200)
        replies = _replies(thread, 1, [])
        return {"post": pick_bsky_post(thread["post"]), "replies_received": len(replies), "replies": [x for x, _ in zip(replies, range(limit))]}


# ── Mastodon ────────────────────────────────────────────────────────
def pick_toots(rows: list) -> dict:
    """공개(public) 글만. 걸러 낸 수를 함께 낸다."""
    shown = [s for s in rows if s["visibility"] == "public"]
    return {"not_public": len(rows) - len(shown), "results": [
        {"id": s["id"], "url": s.get("url") or s.get("uri"), "author": s["account"]["acct"], "name": s["account"].get("display_name"),
         "text": html_to_text(s["content"]), "created": s["created_at"], "language": s.get("language"),
         "replies": s.get("replies_count"), "boosts": s.get("reblogs_count"), "favourites": s.get("favourites_count"),
         "tags": [t["name"] for t in s.get("tags") or []]} for s in shown]}


def _mastodon(server: str, path: str, params: dict, kind: type = list):
    return fetch_json(POLICY["mastodon"], f"https://{server}/api/v1/{path}", params, server=server, kind=kind)


def _mastodon_tag(o):
    server = _server(o, "mastodon.social")
    tag = text_in(o, "tag", r"\w{1,100}", "글자·숫자·밑줄", clean=lambda t: t.lstrip("#"))
    rows = _mastodon(server, f"timelines/tag/{urllib.parse.quote(tag)}", {"limit": limit_in(o, 20, 40)})
    with reading():
        return {"instance": server, "tag": tag} | pick_toots(rows)


def _mastodon_account(o):
    server, limit = _server(o, "mastodon.social"), limit_in(o, 20, 40)
    account = text_in(o, "account", r"[A-Za-z0-9_.\-]{1,64}(@[A-Za-z0-9.\-]{1,253})?", "사용자명 또는 사용자명@서버", clean=lambda a: a.lstrip("@"))
    a = _mastodon(server, "accounts/lookup", {"acct": account}, dict)
    if not re.fullmatch(r"[A-Za-z0-9]{1,64}", str(a.get("id") or "")):
        raise ProviderHTTPError("bad_response", "계정 번호가 없는 응답", 200)
    rows = _mastodon(server, f"accounts/{a['id']}/statuses", {"limit": limit, "exclude_replies": "true", "exclude_reblogs": "true"})
    with reading():
        return {"instance": server, "account": a.get("acct"), "name": a.get("display_name"), "followers": a.get("followers_count")} | pick_toots(rows)


# ── Lemmy ───────────────────────────────────────────────────────────
def pick_lemmy(r: dict) -> list[dict]:
    out = []
    for x in need(r, "posts"):
        p, counts = need(x, "post", dict), x.get("counts") or {}
        out.append({"id": p["id"], "title": p["name"], "url": p.get("url"), "text": (p.get("body") or "")[:1000], "self": p.get("ap_id"),
                    "community": (x.get("community") or {}).get("name"), "author": (x.get("creator") or {}).get("name"),
                    "created": p.get("published"), "score": counts.get("score"), "comments": counts.get("comments")})
    return out


def _lemmy(o):
    server = _server(o, "lemmy.world")
    r = fetch_json(POLICY["lemmy"], f"https://{server}/api/v3/search", {
        "q": text_in(o, "query"), "type_": "Posts", "sort": text_in(o, "sort", SORTS, SORTS.replace("|", "·"), default="TopMonth"),
        "limit": limit_in(o, 20, 50)}, server=server)
    with reading():
        return {"instance": server, "results": pick_lemmy(r)}


def _n(top: int, default: int = 20) -> dict:
    return {"limit": {"type": "integer", "required": False, "description": f"결과 수(1~{top}, 기본 {default})"}}


def _instance(default: str) -> dict:
    return {"instance": {"type": "string", "required": False, "description": f"서버(기본 {default})"}}


ACTOR_IN = {"actor": {"type": "string", "required": True, "description": "Bluesky 핸들(예: bsky.app) 또는 did"}}

PROVIDERS = [
    {"id": "social.bsky.profile", "category": "social", "cost": "free", "policy": POLICY["bluesky"],
     "title": "Bluesky 프로필", "description": "핸들로 Bluesky 계정 소개·팔로워·글 수(공개)",
     "inputs": ACTOR_IN, "outputs": "프로필", "source": f"{BSKY}/app.bsky.actor.getProfile", "run": _bsky_profile, "example": {"actor": "bsky.app"}},
    {"id": "social.bsky.posts", "category": "social", "cost": "free", "policy": POLICY["bluesky"],
     "title": "Bluesky 계정 최근 글", "description": "계정의 최근 공개 글(답글 제외)과 반응 수",
     "inputs": {**ACTOR_IN, **_n(100)}, "outputs": "글 목록(본문·시각·좋아요·재게시·답글 수)",
     "source": f"{BSKY}/app.bsky.feed.getAuthorFeed", "run": _bsky_posts, "example": {"actor": "bsky.app", "limit": 3}},
    {"id": "social.bsky.thread", "category": "social", "cost": "free", "policy": POLICY["bluesky"],
     "title": "Bluesky 글과 답글", "description": "글 주소 하나의 본문과 답글 대화(깊이 1~6)",
     "inputs": {"post": {"type": "string", "required": True, "description": "bsky.app 글 주소 또는 at:// 주소"},
                "depth": {"type": "integer", "required": False, "description": "답글 깊이(기본 2)"}, **_n(200, 50)},
     "outputs": "글·답글 목록", "source": f"{BSKY}/app.bsky.feed.getPostThread", "run": _bsky_thread,
     "example": {"post": "at://bsky.app/app.bsky.feed.post/3n4xmoj7k2c26", "depth": 1, "limit": 3}},
    {"id": "social.mastodon.tag", "category": "social", "cost": "free", "policy": POLICY["mastodon"],
     "title": "Mastodon 해시태그 글", "description": "서버 하나의 해시태그 공개 글(연합된 글 포함)",
     "inputs": {"tag": {"type": "string", "required": True, "description": "해시태그(# 없이)"}, **_instance("mastodon.social"), **_n(40)},
     "outputs": "글 목록(본문·시각·반응 수)", "source": "고른 서버의 /api/v1/timelines/tag/", "run": _mastodon_tag,
     "example": {"tag": "economics", "limit": 3}},
    {"id": "social.mastodon.account", "category": "social", "cost": "free", "policy": POLICY["mastodon"],
     "title": "Mastodon 계정 최근 글", "description": "계정의 최근 공개 글(답글·부스트 제외)",
     "inputs": {"account": {"type": "string", "required": True, "description": "사용자명 또는 사용자명@서버"}, **_instance("mastodon.social"), **_n(40)},
     "outputs": "계정 정보·글 목록", "source": "고른 서버의 /api/v1/accounts/", "run": _mastodon_account,
     "example": {"account": "Gargron", "limit": 3}},
    {"id": "social.lemmy.search", "category": "social", "cost": "free", "policy": POLICY["lemmy"],
     "title": "Lemmy 글 찾기", "description": "Lemmy 서버에서 낱말로 글 찾기(Reddit 비슷한 공개 게시판)",
     "inputs": {"query": {"type": "string", "required": True, "description": "찾을 말"},
                "sort": {"type": "string", "required": False, "description": "TopMonth(기본)·New·Hot 등"}, **_instance("lemmy.world"), **_n(50)},
     "outputs": "글 목록(제목·링크·게시판·점수·댓글 수, self는 글 주소)", "source": "고른 서버의 /api/v3/search", "run": _lemmy,
     "example": {"query": "semiconductor", "limit": 3}},
]
