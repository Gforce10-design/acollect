"""단일 나가는 길: 읽기·OA·Elsevier·검색·학술 공급자 모두 이 모듈의 request()만 사용한다.

보장 사항:
1. 환경·시스템 프록시(HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 대소문자 포함) 항상 무시.
2. 모든 외부 요청은 netguard.check_and_pin_url()로 DNS 전수 공인 확인 + TCP IP 고정 + deny_hosts 적용.
3. 로컬 검색 서버는 설정된 단일 (scheme, host, port) 출처 하나만 예외 허용(netguard.check_searxng_exact) + 리다이렉트 금지.
4. 자동 리다이렉트 금지, 리다이렉트 매 홉마다 동일 정책 재검사.
5. 양수 max_bytes를 전송 도중(streaming) 강제하고 truncated 여부를 그대로 전달.
6. 거절 응답(401·402·403·407·429)은 공통 RefusedStop(STATUS_BLOCKED)으로 즉시 중단.
"""
from __future__ import annotations

import email.message
import http.client
import http.cookiejar
import socket
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlencode, urljoin

from . import netguard, policy, robots, verdict
from .adapters import RefusedStop, Unavailable

DEFAULT_REFUSAL_STATUSES = (401, 402, 403, 407, 429)
STREAM_CHUNK = 65536
_ssl_ctx = None


@dataclass(frozen=True)
class TransportResponse:
    url: str
    final_url: str
    status: int
    body: bytes
    content_type: str
    headers: dict = field(default_factory=dict)
    truncated: bool = False
    retry_after: tuple[str, ...] = ()


def ssl_context() -> ssl.SSLContext:
    global _ssl_ctx
    if _ssl_ctx is None:
        try:
            import truststore
            _ssl_ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except ImportError:
            try:
                import certifi
                _ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            except ImportError:
                _ssl_ctx = ssl.create_default_context()
    return _ssl_ctx


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, pinned_ip: str, host: str, port: int, timeout: float):
        super().__init__(host, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, pinned_ip: str, host: str, port: int, timeout: float, context: ssl.SSLContext):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip

    def connect(self):
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)


def _read_curl_bounded(resp, max_bytes: int) -> tuple[bytes, bool]:
    """응답을 스트리밍으로 읽으며 max_bytes를 넘는 즉시 연결을 닫고 (body[:max_bytes], True)를 반환한다."""
    buf = bytearray()
    truncated = False
    try:
        for chunk in resp.iter_content(chunk_size=STREAM_CHUNK):
            if not chunk:
                continue
            rem = max_bytes - len(buf)
            if len(chunk) > rem:
                if rem > 0:
                    buf.extend(chunk[:rem])
                truncated = True
                break
            buf.extend(chunk)
    finally:
        try:
            resp.close()
        except Exception:
            pass
    return bytes(buf), truncated


def _append_params(url: str, params: dict | None) -> str:
    if not params:
        return url
    sep = "&" if "?" in url else "?"
    return url + sep + urlencode(params)


def _validate_hop(
    cur: str,
    *,
    deny_hosts=(),
    require_https: bool = False,
    allowed_exact_host: str | None = None,
    local_exact_base: str | None = None,
) -> netguard.PinnedTarget:
    if local_exact_base is not None:
        return netguard.check_searxng_exact(cur, local_exact_base)
    return netguard.check_and_pin_url(
        cur,
        deny_hosts,
        require_https=require_https,
        allowed_exact_host=allowed_exact_host,
    )


class _CookieResp:
    """http.cookiejar.extract_cookies()용 최소 응답 어댑터."""

    def __init__(self, msg: email.message.Message):
        self._msg = msg

    def info(self) -> email.message.Message:
        return self._msg


def _extract_cookies(jar: http.cookiejar.CookieJar, url: str, raw_hdr_pairs: list[tuple[str, str]]) -> None:
    if not raw_hdr_pairs:
        return
    msg = email.message.Message()
    has_set_cookie = False
    for k, v in raw_hdr_pairs:
        if k.lower() == "set-cookie":
            has_set_cookie = True
            msg.add_header("Set-Cookie", v)
    if has_set_cookie:
        jar.extract_cookies(_CookieResp(msg), urllib.request.Request(url))


def _apply_cookies(jar: http.cookiejar.CookieJar, url: str, headers: dict[str, str]) -> dict[str, str]:
    out = dict(headers)
    req = urllib.request.Request(url, headers=out)
    jar.add_cookie_header(req)
    cookie_val = req.get_header("Cookie")
    if cookie_val:
        out["Cookie"] = cookie_val
    return out


def retry_after(raw_pairs) -> tuple[str, ...]:
    """받은 Retry-After의 글자 그대로, 온 만큼 모두. 풀이하지 않는다. 언제 다시 물을지는 부른 쪽이 정한다."""
    return tuple(str(v) for k, v in raw_pairs if k.lower() == "retry-after")


def _cut(sock, over: threading.Event) -> None:
    """받던 연결을 끊는다. 조금씩 흘려 보내는 서버는 연결의 시간 제한만으로는 끝나지 않는다."""
    over.set()
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


def _request_http(
    cur: str,
    pinned: netguard.PinnedTarget,
    *,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
    stop_on_refusal: bool = True,
    refusal_statuses: tuple[int, ...] = DEFAULT_REFUSAL_STATUSES,
    deadline: float | None = None,
) -> tuple[int, dict[str, str], list[tuple[str, str]], str | None, bytes, bool]:
    if deadline is not None:
        timeout = min(timeout, max(deadline - time.monotonic(), 0.05))
    parsed = netguard.parse_http_url(cur)
    if parsed is None:
        raise policy.Denied(f"잘못된 요청 주소입니다: {netguard.INVALID_URL_PLACEHOLDER}")
    target_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    req_headers = dict(headers)
    req_headers["Connection"] = "close"
    conn = (
        _PinnedHTTPSConnection(pinned.pinned_ip, pinned.host, pinned.port, timeout, ssl_context())
        if pinned.scheme == "https"
        else _PinnedHTTPConnection(pinned.pinned_ip, pinned.host, pinned.port, timeout)
    )
    over, timer = threading.Event(), None
    try:
        conn.request("GET", target_path, headers=req_headers)
        if deadline is not None and conn.sock is not None:
            timer = threading.Timer(max(deadline - time.monotonic(), 0), _cut, (conn.sock, over))
            timer.daemon = True
            timer.start()
        resp = conn.getresponse()
        status = resp.status
        raw_pairs = list(resp.getheaders())
        hdrs = dict(raw_pairs)
        loc = resp.getheader("Location")
        # 리다이렉트·거절 상태는 헤더에서 확인하는 즉시 본문을 읽지 않고 닫는다.
        if status in netguard.REDIRECT_STATUSES or (stop_on_refusal and status in refusal_statuses):
            return status, hdrs, raw_pairs, loc, b"", False
        try:
            raw = resp.read(max_bytes + 1)
        except (OSError, http.client.HTTPException) as e:
            if status < 400 or over.is_set() or deadline is not None and time.monotonic() >= deadline:
                e.retry_after = retry_after(raw_pairs)  # 본문이 끊겨도 이미 받은 대기 지시는 남긴다
                raise
            return status, hdrs, raw_pairs, loc, b"", True  # 오류 응답은 본문이 끊겨도 이미 받은 상태와 헤더로 답한다
        if over.is_set():
            raise policy.TimeUp("응답을 받는 중에 전체 시간 상한에 닿음")
        truncated = len(raw) > max_bytes
        return status, hdrs, raw_pairs, loc, raw[:max_bytes], truncated
    except (OSError, http.client.HTTPException):
        if over.is_set() or deadline is not None and time.monotonic() >= deadline:
            raise policy.TimeUp("응답을 기다리다 전체 시간 상한에 닿음") from None
        raise
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()


def head_location(url: str, *, allowed_hosts: tuple[str, ...], timeout: float, deny_hosts=(), user_agent: str) -> str | None:
    """짧은 링크가 가리키는 https 주소만 돌려준다. HEAD 한 번이고 본문을 받지 않으며, 그 주소로는 아무 요청도 보내지 않는다.
    짧은 링크의 호스트에는 robots.txt를 확인한다. 언론사 주소를 deny_hosts에 넣어 두면 robots.txt가 그리로 옮겨 가도 막힌다."""
    parsed = netguard.parse_http_url(url)
    if parsed is None or parsed.host not in allowed_hosts:
        raise policy.Denied("짧은 링크로 허용한 호스트가 아닙니다")
    pinned = _validate_hop(url, deny_hosts=deny_hosts, require_https=True)
    robots.check_allowed(url, timeout=timeout, deny_hosts=deny_hosts, user_agent=user_agent)
    conn = _PinnedHTTPSConnection(pinned.pinned_ip, pinned.host, pinned.port, timeout, ssl_context())
    try:
        conn.request("HEAD", (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else ""),
                     headers={"User-Agent": user_agent, "Connection": "close"})
        resp = conn.getresponse()
        status, loc = resp.status, (resp.getheader("Location") or "").strip()
    finally:
        conn.close()
    if status in DEFAULT_REFUSAL_STATUSES:
        raise RefusedStop(f"short_link: HTTP {status} 접근 거절", verdict.STATUS_BLOCKED)
    target = netguard.parse_http_url(loc) if status in netguard.REDIRECT_STATUSES else None
    return loc if target is not None and target.scheme == "https" else None


def _curl_header_pairs(headers_obj) -> list[tuple[str, str]]:
    if headers_obj is None:
        return []
    if hasattr(headers_obj, "multi_items"):
        return [(str(k), str(v)) for k, v in headers_obj.multi_items()]
    return [(str(k), str(v)) for k, v in dict(headers_obj).items()]


def _request_curl(
    cur: str,
    pinned: netguard.PinnedTarget,
    *,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
    impersonate: str | None = None,
    stop_on_refusal: bool = True,
    refusal_statuses: tuple[int, ...] = DEFAULT_REFUSAL_STATUSES,
) -> tuple[int, dict[str, str], list[tuple[str, str]], str | None, bytes, bool]:
    try:
        from curl_cffi import CurlOpt, requests as creq
    except ImportError:
        raise Unavailable("curl_cffi 미설치") from None
    try:
        import certifi
        verify = certifi.where()
    except ImportError:
        verify = True

    resolve_ip = f"[{pinned.pinned_ip}]" if ":" in pinned.pinned_ip else pinned.pinned_ip
    resolve_entry = f"{pinned.host}:{pinned.port}:{resolve_ip}"
    with creq.Session(
        trust_env=False,
        proxies={"http": "", "https": "", "all": ""},
        curl_options={
            CurlOpt.RESOLVE: [resolve_entry],
            CurlOpt.PROXY: "",
            CurlOpt.NOPROXY: "*",
            # 4xx/5xx(특히 401·402·403·407·429) 헤더 수신 즉시 본문을 읽지 않고 중단
            CurlOpt.FAILONERROR: 1,
        },
    ) as sess:
        req_kw: dict = {
            "timeout": timeout,
            "allow_redirects": False,
            "verify": verify,
            "stream": True,
        }
        if headers:
            req_kw["headers"] = dict(headers)
        if impersonate:
            req_kw["impersonate"] = impersonate
        try:
            r = sess.get(cur, **req_kw)
        except Exception as e:
            err_resp = getattr(e, "response", None)
            if err_resp is not None and getattr(err_resp, "status_code", 0) >= 400:
                raw_pairs = _curl_header_pairs(getattr(err_resp, "headers", None))
                return err_resp.status_code, dict(raw_pairs), raw_pairs, None, b"", False
            raise
        status = r.status_code
        raw_pairs = _curl_header_pairs(r.headers)
        hdrs = dict(raw_pairs)
        loc = r.headers.get("location") or r.headers.get("Location")
        if status in netguard.REDIRECT_STATUSES or (stop_on_refusal and status in refusal_statuses):
            try:
                r.close()
            except Exception:
                pass
            return status, hdrs, raw_pairs, loc, b"", False
        body, truncated = _read_curl_bounded(r, max_bytes)
        return status, hdrs, raw_pairs, loc, body, truncated


def request(
    url: str,
    *,
    backend: str = "http",
    timeout: float = 30,
    max_bytes: int = 20_000_000,
    deny_hosts=(),
    headers: dict[str, str] | None = None,
    params: dict | None = None,
    allow_redirects: bool = True,
    max_redirects: int = netguard.MAX_REDIRECTS,
    require_https: bool = False,
    allowed_exact_host: str | None = None,
    local_exact_base: str | None = None,
    impersonate: str | None = None,
    stop_on_refusal: bool = True,
    refusal_statuses: tuple[int, ...] = DEFAULT_REFUSAL_STATUSES,
    check_robots: bool = False,
    use_cookies: bool = False,
    engine_tag: str = "http",
    before_hop=None,
    deadline: float | None = None,
) -> TransportResponse:
    """모든 나가는 HTTP/HTTPS 요청의 단일 진입점.
    before_hop(주소, 몇 번째)은 요청마다(옮겨 간 뒤도) 보내기 전에 불리고, 예외를 내면 보내지 않고 주소를 돌려주면 그 주소로 보낸다.
    deadline(time.monotonic 값)이 지나면 받던 응답도 끊고 policy.TimeUp을 낸다. backend http에만 쓴다."""
    if deadline is not None and backend != "http":
        raise ValueError("deadline은 backend http에만 쓸 수 있습니다")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError(f"max_bytes는 양의 정수여야 합니다: {max_bytes!r}")

    cur = _append_params(url, params)
    req_headers = dict(headers or {})
    hops = max_redirects if (allow_redirects and local_exact_base is None) else 0
    jar = http.cookiejar.CookieJar() if use_cookies else None
    robots_ua = req_headers.get("User-Agent") or robots.DEFAULT_USER_AGENT
    timed = {"deadline": deadline} if deadline is not None else {}

    for hop in range(hops + 1):
        if before_hop is not None:
            cur = before_hop(cur, hop) or cur
        pinned = _validate_hop(
            cur,
            deny_hosts=deny_hosts,
            require_https=require_https,
            allowed_exact_host=allowed_exact_host,
            local_exact_base=local_exact_base,
        )
        if check_robots and local_exact_base is None:
            only = {"allowed_exact_host": allowed_exact_host} if allowed_exact_host else {}
            only |= timed
            robots.check_allowed(cur, timeout=timeout, deny_hosts=deny_hosts, user_agent=robots_ua, **only)
        hop_headers = _apply_cookies(jar, cur, req_headers) if jar is not None else req_headers
        if backend == "curl_cffi":
            status, hdrs, raw_pairs, loc, body, truncated = _request_curl(
                cur, pinned, headers=hop_headers, timeout=timeout, max_bytes=max_bytes,
                impersonate=impersonate, stop_on_refusal=stop_on_refusal, refusal_statuses=refusal_statuses,
            )
        elif backend == "http":
            status, hdrs, raw_pairs, loc, body, truncated = _request_http(
                cur, pinned, headers=hop_headers, timeout=timeout, max_bytes=max_bytes,
                stop_on_refusal=stop_on_refusal, refusal_statuses=refusal_statuses, **timed,
            )
        else:
            raise ValueError(f"알 수 없는 transport backend: {backend}")

        if jar is not None:
            _extract_cookies(jar, cur, raw_pairs)

        if status in netguard.REDIRECT_STATUSES:
            if not allow_redirects or local_exact_base is not None:
                if local_exact_base is not None:
                    raise policy.Denied(f"{engine_tag}: 리다이렉트 거부(HTTP {status})")
                raise RefusedStop(f"{engine_tag}: redirect refused (HTTP {status})", verdict.STATUS_BLOCKED)
            if loc and hop < hops:
                cur = urljoin(cur, loc.strip())
                continue
            if loc:
                raise policy.Denied(f"리다이렉트 횟수 초과(>{hops}): {netguard.sanitize_url(url)}")

        if stop_on_refusal and status in refusal_statuses:
            raise RefusedStop(f"{engine_tag}: HTTP {status} 접근 거절", verdict.STATUS_BLOCKED, http_status=status, retry_after=retry_after(raw_pairs))

        ctype = hdrs.get("Content-Type") or hdrs.get("content-type") or ""
        return TransportResponse(
            url=netguard.sanitize_url(url),
            final_url=netguard.sanitize_url(cur),
            status=status,
            body=body,
            content_type=ctype,
            headers=netguard.sanitize_headers(hdrs),
            truncated=truncated,
            retry_after=retry_after(raw_pairs),
        )

    raise policy.Denied(f"리다이렉트 횟수 초과(>{hops}): {netguard.sanitize_url(url)}")
