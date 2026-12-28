"""수집 경계 검사: 주소 파싱은 netguard.parse_http_url() 한 곳만 사용한다."""
from __future__ import annotations


class Denied(Exception):
    """정책상 수집하지 않는 주소(금융 로그인 사이트·잘못된 스킴/포트 등)."""


class TimeUp(Exception):
    """부른 쪽이 정한 전체 시간 상한에 닿음(훑기)."""


def check_url(url: str, deny_hosts: list[str] | tuple[str, ...]) -> str:
    from . import netguard
    parsed = netguard.parse_http_url(url)
    if parsed is None:
        raise Denied(f"잘못된 주소이거나 허용되지 않는 형식입니다: {netguard.INVALID_URL_PLACEHOLDER}")
    host = parsed.host
    for d in deny_hosts:
        d = d.lower().lstrip(".")
        if host == d or host.endswith("." + d):
            raise Denied(f"금지 대상 사이트({d})는 이 도구로 수집하지 않습니다: {host}")
    return host
