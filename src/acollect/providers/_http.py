"""공급원 공통 HTTP 층: 기본 전송 경로는 단일 transport.request()만 사용한다.

- 오류 종류(kind): bad_request(400·422), auth(401·403), not_found(404·410), rate_limited(429),
  server(5xx), network(연결·시간 초과), bad_response(JSON 아님·형식 다름·한도 초과).
- 다시 묻기: 통신 실패와 서버 오류만. 429, 503, Retry-After가 온 응답은 다시 묻지 않고 상태와 헤더 글자를 실패에 남긴다(may_ask_again). 호출별 max_bytes를 전송 시점에 바로 적용한다.
"""
from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.parse

from .. import transport

UA = "acollect/0.1 (personal research tool)"
_last: dict[str, float] = {}
_lock = threading.Lock()


class ProviderHTTPError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None, attempts: int = 1, retry_after: tuple[str, ...] = ()):
        super().__init__(f"{kind}: {message}")
        self.kind, self.status, self.attempts, self.retry_after = kind, status, attempts, retry_after

    @property
    def may_ask_again(self) -> bool:
        """저절로 다시 물어도 되는 실패인가. 원천이 물러나라고 한 답(429, 503, Retry-After가 온 것)은 아니다. 헤더는 왔는지만 본다."""
        return self.kind in ("server", "network") and self.status != 503 and not self.retry_after


def answered(e: Exception) -> dict:
    """원천이 오류로 답한 실패에서 그 상태 번호와 Retry-After의 글자 그대로. 언제 다시 부를지는 부른 쪽이 정한다."""
    status, waits = getattr(e, "http_status", None) or getattr(e, "status", None), getattr(e, "retry_after", ())
    return ({"http_status": status} if status and status >= 400 else {}) | ({"retry_after": list(waits)} if waits else {})


def classify(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "auth"
    if status in (404, 410):
        return "not_found"
    if status >= 500:
        return "server"
    return "bad_request"


def _pace(host: str, min_interval: float, sleep=time.sleep, now=time.monotonic):
    with _lock:
        wait = (_last[host] + min_interval - now()) if host in _last else 0
        if wait > 0:
            sleep(wait)
        _last[host] = now()


def cut_short(r) -> str | None:
    """Content-Length보다 짧게(또는 다르게) 온 본문이면 그 사정을 적은 글. 일찍 끊겨도 읽기가 예외를 내지 않을 수 있다.
    길이가 여러 번 온 답(쉼표로 합쳐졌거나 이름의 대소문자만 다른 줄)은 모두 같은 수여야 한다. 긴 수도 있으므로 글자로 견준다."""
    values = [v for k, v in r.headers.items() if k.lower() == "content-length"]
    if not values:
        return None
    parts = [p.strip() for p in ",".join(values).split(",")] if len(values) > 1 or "," in values[0] else values
    digits = [p.isascii() and p.isdigit() for p in parts]
    if len(parts) == 1:
        if not digits[0]:
            return None
    elif not all(digits) or len({p.lstrip("0") for p in parts}) != 1:
        return "Content-Length가 서로 맞지 않음"
    length = parts[0].lstrip("0") or "0"
    if length != str(len(r.body)):
        return f"응답이 도중에 끊김({len(r.body)}/{length[:20]}바이트)"
    return None


class _SimpleReq:
    """단위 시험용 가짜 opener 호환 요청 객체(urllib.request 의존 없음)."""
    def __init__(self, full_url: str, headers: dict[str, str]):
        self.full_url = full_url
        self.headers = dict(headers)

    def header_items(self):
        return list(self.headers.items())


def get_bytes(url: str, params: dict | None = None, *, min_interval: float = 0.2, timeout: float = 30,
              attempts: int = 3, deadline: float = 60, opener=None, sleep=time.sleep, now=time.monotonic,
              headers: dict | None = None, max_bytes: int = 50 * 1024 * 1024, deny_hosts=()) -> bytes:
    """원천 응답 바이트. 호출별 max_bytes를 transport.request()에서 즉시 강제한다."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    from .. import netguard
    p_url = netguard.parse_http_url(url)
    host = p_url.host if p_url else ""
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    hdrs.update(headers or {})
    start = now()
    last_err = None
    for attempt in range(1, attempts + 1):
        _pace(host, min_interval, sleep, now)
        try:
            if opener is not None:
                req = _SimpleReq(url, hdrs)
                with opener(req, timeout=timeout) as r:
                    raw = r.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise ProviderHTTPError("bad_response", f"응답이 {max_bytes}바이트를 넘음", 200, attempt)
                return raw
            resp = transport.request(
                url,
                backend="http",
                timeout=timeout,
                max_bytes=max_bytes,
                deny_hosts=deny_hosts,
                headers=hdrs,
                allow_redirects=True,
                stop_on_refusal=False,
                engine_tag="provider",
            )
            if resp.status >= 400:
                kind = classify(resp.status)
                last_err = ProviderHTTPError(kind, f"HTTP {resp.status}", resp.status, attempt, resp.retry_after)
            elif resp.truncated:
                raise ProviderHTTPError("bad_response", f"응답이 {max_bytes}바이트를 넘음", resp.status, attempt)
            elif short := cut_short(resp):
                last_err = ProviderHTTPError("network", short, resp.status, attempt, resp.retry_after)
            else:
                return resp.body
        except urllib.error.HTTPError as e:
            kind = classify(e.code)
            last_err = ProviderHTTPError(kind, f"HTTP {e.code}", e.code, attempt, transport.retry_after((e.headers or {}).items()))
        except ProviderHTTPError:
            raise
        except (OSError, transport.http.client.HTTPException) as e:  # 받던 응답이 도중에 끊긴 것도 통신 실패다
            last_err = ProviderHTTPError("network", type(e).__name__, None, attempt, getattr(e, "retry_after", ()))
        if not last_err.may_ask_again or attempt == attempts:
            raise last_err
        delay = min(2 ** (attempt - 1), 8) + random.uniform(0, 0.5)
        if now() - start + delay > deadline:
            raise last_err
        sleep(delay)
    raise last_err  # 도달하지 않음


def get_json(url: str, params: dict | None = None, *, min_interval: float = 0.2, timeout: float = 30,
             attempts: int = 3, deadline: float = 60, opener=None, sleep=time.sleep, now=time.monotonic,
             headers: dict | None = None, allow_list: bool = False, max_bytes: int = 50 * 1024 * 1024):
    """JSON 객체(allow_list면 배열도). 형식이 다르면 bad_response."""
    hdrs = {"Accept": "application/json"}
    hdrs.update(headers or {})
    raw = get_bytes(url, params, min_interval=min_interval, timeout=timeout, attempts=attempts,
                    deadline=deadline, opener=opener, sleep=sleep, now=now, headers=hdrs, max_bytes=max_bytes)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProviderHTTPError("bad_response", "JSON 아님", 200) from None
    if not (isinstance(data, dict) or (allow_list and isinstance(data, list))):
        raise ProviderHTTPError("bad_response", "JSON 객체 아님", 200)
    return data


def get_text(url: str, params: dict | None = None, **kw) -> str:
    raw = get_bytes(url, params, **kw)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")
