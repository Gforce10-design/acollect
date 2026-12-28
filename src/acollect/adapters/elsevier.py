"""Elsevier 공식 텍스트 API(https://api.elsevier.com). 단일 transport.request()만 사용.

- 키는 https://api.elsevier.com 고정 목적지로만 전송(allow_redirects=False, 프록시 무시, IP 고정).
- 스트리밍 max_bytes 제한 + truncated 전달.
- 응답 본문에 API 키 값이 되돌아왔는지(echo) 메모리에서만 대조해 발견되면 결과를 즉시 폐기한다.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote

from .. import netguard, transport, verdict
from . import FetchResult, NotApplicable, RefusedStop, Unavailable, register

API = "https://api.elsevier.com/content/article"
ELSEVIER_DOI = re.compile(r"/10\.1016/\S+")
PII = re.compile(r"/science/article/(?:abs/)?pii/([A-Z0-9]+)", re.I)


def target(url: str):
    p = netguard.parse_http_url(url)
    if p is None:
        return None
    host = p.host
    path = unquote(p.path)
    if host in ("doi.org", "dx.doi.org") and ELSEVIER_DOI.match(path):
        return ("doi", path[1:])
    if host.endswith("sciencedirect.com"):
        m = PII.search(path)
        if m:
            return ("pii", m.group(1))
    return None


def _key():
    if os.environ.get("ELSEVIER_API_KEY"):
        return os.environ["ELSEVIER_API_KEY"].strip()
    path = os.environ.get("ELSEVIER_API_KEY_FILE")
    if path and Path(path).expanduser().is_file():
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    return None


@register("fetch", "elsevier_api")
def fetch_elsevier(url: str, timeout: int, max_bytes: int, deny_hosts=()) -> FetchResult:
    t = target(url)
    if not t:
        raise NotApplicable("Elsevier 주소 아님")
    key = _key()
    if not key:
        raise Unavailable("Elsevier API 키 없음(ELSEVIER_API_KEY)")
    kind, ident = t
    api_url = f"{API}/{kind}/{ident}"
    resp = transport.request(
        api_url,
        backend="curl_cffi",
        timeout=timeout,
        max_bytes=max_bytes,
        deny_hosts=deny_hosts,
        params={"view": "FULL"},
        headers={"X-ELS-APIKey": key, "Accept": "text/plain"},
        allow_redirects=False,
        require_https=True,
        allowed_exact_host="api.elsevier.com",
        stop_on_refusal=True,
        engine_tag="elsevier_api",
    )
    if resp.status != 200:
        raise Unavailable(f"elsevier_api: status {resp.status}")
    if netguard.contains_secret(key, resp.body):
        raise RefusedStop("elsevier_api: response echoed API key — discarded", verdict.STATUS_TOOL_ERROR)
    return FetchResult(
        netguard.sanitize_url(url),
        resp.final_url,
        200,
        resp.body,
        "text/plain; charset=utf-8",
        "elsevier_api",
        {},
        truncated=resp.truncated,
    )
