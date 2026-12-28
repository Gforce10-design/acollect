"""자료 공급자들이 함께 쓰는 받는 문. 요청은 모두 여기서 transport.request()로 나간다.

- 호스트: 공급자 policy의 hosts(또는 부르는 사람이 고른 서버 하나)로만, https로만 나간다. 옮겨 가기가 다른 호스트를
  가리키면 멈춘다. 설정의 금지 사이트와 언론사 사이트(feeds.NEWS_SITES)는 언제나 막는다.
- robots.txt: policy의 robots_checked에 적힌 호스트와 사람이 고른 서버는 확인한다. 설명서가 있는 공식 API는 robots.py의 규칙대로
  확인하지 않는다.
- 거절(401·402·403·407·429)은 그 자리에서 끝난다. 다시 묻는 것은 서버 오류와 통신 실패뿐이다(3번, 60초).
  그 가운데 503과 Retry-After가 온 응답은 다시 묻지 않고, 상태와 헤더 글자를 실패에 남긴다.
- 이름표는 지금 판의 일반 이름표 하나다. 연락처를 넣지 않는다.
"""
from __future__ import annotations

import contextlib
import csv
import json
import random
import re
import time
from contextvars import ContextVar
from html.parser import HTMLParser

from .. import config, feeds, netguard, policy, robots, transport
from ..adapters import RefusedStop
from ._http import ProviderHTTPError, _pace, classify

ATTEMPTS = 3
DEADLINE = 60.0
NETWORK_ERRORS = (OSError, transport.http.client.HTTPException)
_cfg: ContextVar = ContextVar("acollect_provider_cfg", default=None)


@contextlib.contextmanager
def using(cfg):
    """이 안에서 부른 공급자는 이 설정의 금지 사이트·시간·크기 한도를 쓴다."""
    token = _cfg.set(cfg)
    try:
        yield
    finally:
        _cfg.reset(token)


def settings():
    return _cfg.get() or config.load()


def fetch(source: dict, url: str, params: dict | None = None, *, server: str | None = None,
          accept: str = "application/json", headers: dict | None = None) -> bytes:
    """원천 응답 바이트. source는 공급자의 policy 칸, server는 사람이 고른 서버 이름(있으면 그 호스트 하나만)."""
    cfg = settings()
    target = netguard.parse_http_url(url)
    allowed = (server,) if server else source["hosts"]
    if target is None or target.port != 443 or target.host not in allowed:
        raise policy.Denied(f"이 공급자가 나갈 수 있는 주소가 아닙니다: {netguard.sanitize_url(url)}")
    start = time.monotonic()
    for attempt in range(1, ATTEMPTS + 1):
        _pace(target.host, source["min_interval"])
        try:
            r = transport.request(
                url, params=params, timeout=cfg.timeout, max_bytes=cfg.max_bytes,
                deny_hosts=(*cfg.deny_hosts, *feeds.NEWS_SITES),
                headers={"User-Agent": robots.DEFAULT_USER_AGENT, "Accept": accept, **(headers or {})},
                require_https=True, allowed_exact_host=target.host,
                check_robots=bool(server) or target.host in source["robots_checked"], engine_tag=target.host,
            )
            failed = _problem(r, cfg.max_bytes, attempt)
            if failed is None:
                return r.body
        except RefusedStop as e:
            e.hint = e.hint or robots.local_hint_for(url)
            raise
        except NETWORK_ERRORS as e:
            failed = ProviderHTTPError("network", type(e).__name__, None, attempt)
        delay = min(2 ** (attempt - 1), 8) + random.uniform(0, 0.5)
        if not failed.may_ask_again or attempt == ATTEMPTS or time.monotonic() - start + delay > DEADLINE:
            raise failed
        time.sleep(delay)
    raise AssertionError("도달하지 않음")


def _problem(r, max_bytes: int, attempt: int) -> ProviderHTTPError | None:
    if r.status >= 400:
        failed = ProviderHTTPError(classify(r.status), f"HTTP {r.status}", r.status, attempt, r.retry_after)
        failed.answer = excerpt(r.body) if r.body.strip() else None  # 원천이 준 글. 내보낼지는 공급자가 정한다(영상 공급자만 씀)
        return failed
    if r.status != 200:
        return ProviderHTTPError("bad_response", f"자료 대신 HTTP {r.status}", r.status, attempt)
    if r.truncated:
        return ProviderHTTPError("bad_response", f"응답이 {max_bytes}바이트를 넘음", r.status, attempt)
    length = next((v for k, v in r.headers.items() if k.lower() == "content-length"), "")
    if length.isdigit() and int(length) != len(r.body):
        return ProviderHTTPError("network", f"응답이 도중에 끊김({len(r.body)}/{length}바이트)", r.status, attempt)
    return None


def fetch_json(source: dict, url: str, params: dict | None = None, *, kind: type = dict, **kw):
    """JSON 묶음 하나. 바깥 모양이 kind가 아니면 실패다."""
    data = as_json(fetch(source, url, params, **kw))
    if not isinstance(data, kind):
        raise ProviderHTTPError("bad_response", f"JSON의 바깥 모양이 다름({type(data).__name__})", 200)
    return data


def as_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ProviderHTTPError("bad_response", f"JSON 아님({excerpt(raw)})" if raw.strip() else "빈 응답", 200) from None


def excerpt(raw: bytes) -> str:
    """원천이 자료 대신 준 글의 앞머리 한 줄."""
    return re.sub(r"\s+", " ", html_to_text(raw[:2000].decode("utf-8", "replace"))).strip()[:160] or "글 없음"


@contextlib.contextmanager
def reading():
    """받은 자료를 고르는 구간. 모양이 달라 읽지 못한 것을 틀린 입력이나 빈 결과로 보이지 않게 한다."""
    try:
        yield
    except (LookupError, TypeError, AttributeError, ValueError, RecursionError, csv.Error) as e:
        raise ProviderHTTPError("bad_response", f"응답의 짜임이 달라 읽지 못함({type(e).__name__})", 200) from None


def need(data: dict, key: str, kind: type = list):
    """꼭 있어야 하는 칸. 없거나 형이 다르면 0건이 아니라 실패다."""
    value = data.get(key)
    if not isinstance(value, kind):
        raise ProviderHTTPError("bad_response", f"응답에 있어야 할 칸이 없음: {key}", 200)
    return value


# ── 입력 ────────────────────────────────────────────────────────────
def text_in(o: dict, name: str, pattern: str | None = None, hint: str = "", default: str | None = None, clean=str) -> str:
    """글 입력 하나. clean으로 다듬은 뒤 pattern에 맞지 않으면 거절한다. 골라 쓰는 입력은 default를 주거나, 있을 때만 부른다."""
    value = o.get(name)
    value = default if value is None else value
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
        raise ValueError(f"{name}은(는) 비어 있지 않은 글이어야 합니다")
    value = clean(str(value).strip())
    if pattern and not re.fullmatch(pattern, value):
        raise ValueError(f"{name} 형식이 아닙니다: {hint}")
    return value


def limit_in(o: dict, default: int, top: int, name: str = "limit") -> int:
    return max(1, min(int(o.get(name, default)), top))


# ── HTML → 글자 ─────────────────────────────────────────────────────
class _Text(HTMLParser):
    SKIP = {"script", "style", "head", "ix:header"}
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag == "body":  # 머리를 닫지 않은 문서도 본문은 읽는다
            self.skip = 0
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    p = _Text()
    p.feed(raw)
    p.close()
    text = re.sub(r"[ \t\r\f\v\xa0]+", " ", "".join(p.parts))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()
