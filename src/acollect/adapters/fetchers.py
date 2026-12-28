"""가져오기 부품: 모든 네트워크 연결은 단일 transport.request()만 거친다.

- 도구 이름(`acollect/<판> (personal reader)`)을 밝히고 크롬 흉내를 내지 않는다.
- 기본 읽기는 요청 전과 리다이렉트마다 robots.txt를 확인한다.
- 한 번 읽는 동안만 메모리에 쿠키를 두고 이동을 따라간다(디스크 저장 없음).
"""
from __future__ import annotations

from .. import __version__, transport, verdict
from . import FetchResult, RefusedStop, looks_blocked, register

UA = f"acollect/{__version__} (personal reader)"


def _to_result(resp: transport.TransportResponse, engine: str) -> FetchResult:
    if looks_blocked(resp.status, resp.body):
        raise RefusedStop(f"{engine}: status={resp.status} 차단 화면", verdict.STATUS_BLOCKED)
    return FetchResult(
        resp.url,
        resp.final_url,
        resp.status,
        resp.body,
        resp.content_type,
        engine,
        resp.headers,
        truncated=resp.truncated,
    )


@register("fetch", "urllib")
def fetch_urllib(url: str, timeout: int, max_bytes: int, deny_hosts=(), **guards) -> FetchResult:
    """guards: 훑기가 더하는 transport.request의 범위·시간 인자(allowed_exact_host, before_hop, deadline)."""
    resp = transport.request(
        url,
        backend="http",
        timeout=timeout,
        max_bytes=max_bytes,
        deny_hosts=deny_hosts,
        headers={"User-Agent": UA, "Accept": "*/*"},
        allow_redirects=True,
        stop_on_refusal=True,
        check_robots=True,
        use_cookies=True,
        engine_tag="urllib",
        **guards,
    )
    return _to_result(resp, "urllib")


@register("fetch", "curl_cffi")
def fetch_curl(url: str, timeout: int, max_bytes: int, deny_hosts=()) -> FetchResult:
    resp = transport.request(
        url,
        backend="curl_cffi",
        timeout=timeout,
        max_bytes=max_bytes,
        deny_hosts=deny_hosts,
        headers={"User-Agent": UA, "Accept": "*/*"},
        allow_redirects=True,
        stop_on_refusal=True,
        check_robots=True,
        use_cookies=True,
        engine_tag="curl_cffi",
    )
    return _to_result(resp, "curl_cffi")
