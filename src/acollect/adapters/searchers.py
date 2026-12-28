"""검색 부품: 자체 설치 SearXNG(정해진 단일 로컬 출처) 전용. 단일 transport.request()만 사용.

- 프록시 무시 + 정해진 단일 (scheme, host, port)만 허용 + 리다이렉트 즉시 거부 + max_bytes 적용.
- 연속 호출 최소 간격(min_interval) 강제.
- HTTP 401·402·403·407·429 거절 시 RefusedStop 즉시 중단(재시도 금지).
- JSON 모양 엄격 검증(최상위 dict, results list[dict], unresponsive_engines list): 깨진 모양이나 잘림은 예외가 아니라 MalformedOriginError(원천 오류)로 반환.
"""
from __future__ import annotations

import json
import re
import threading
import time

from .. import netguard, policy, transport, verdict
from . import RefusedStop, Unavailable, register

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _detect_language(query: str) -> str:
    if _HANGUL_RE.search(query or ""):
        return "ko"
    if _KANA_RE.search(query or ""):
        return "ja"
    if _LATIN_RE.search(query or "") and not _CJK_RE.search(query or ""):
        return "en"
    return "auto"

_pace_lock = threading.Lock()
_last_call_ts: float = 0.0


class MalformedOriginError(Exception):
    """원천(SearXNG) 응답 JSON 모양이 규격과 다르거나 전송 한도에서 잘렸을 때."""


def _pace(min_interval: float, *, sleep=time.sleep, now=time.monotonic) -> None:
    global _last_call_ts
    if min_interval <= 0:
        return
    with _pace_lock:
        wait = (_last_call_ts + min_interval) - now()
        if wait > 0:
            sleep(wait)
        _last_call_ts = now()


def _parse_searxng_payload(raw_bytes: bytes, *, truncated: bool, limit: int) -> dict:
    if truncated:
        raise MalformedOriginError("SearXNG 응답이 최대 바이트 한도에서 잘렸습니다")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MalformedOriginError("SearXNG 응답이 올바른 JSON이 아닙니다") from None

    if not isinstance(data, dict):
        raise MalformedOriginError(f"SearXNG 최상위 응답은 객체여야 합니다: {type(data).__name__}")

    if "results" not in data or not isinstance(data["results"], list):
        raise MalformedOriginError(
            f"SearXNG results 칸이 없거나 목록이 아닙니다: {type(data.get('results')).__name__}"
        )
    raw_results = data["results"]

    out: list[dict] = []
    dropped_invalid_urls = 0
    for item in raw_results:
        if not isinstance(item, dict):
            raise MalformedOriginError(f"SearXNG results 항목은 객체여야 합니다: {type(item).__name__}")
        raw_url = item.get("url")
        title = item.get("title", "")
        snippet = item.get("content", "")
        engines = item.get("engines", [])
        published = item.get("publishedDate")
        if raw_url is not None and not isinstance(raw_url, str):
            raise MalformedOriginError("SearXNG 결과 url은 문자열이어야 합니다")
        if title is not None and not isinstance(title, str):
            raise MalformedOriginError("SearXNG 결과 title은 문자열이어야 합니다")
        if snippet is not None and not isinstance(snippet, str):
            raise MalformedOriginError("SearXNG 결과 content는 문자열이어야 합니다")
        if engines is None:
            engines = []
        if not isinstance(engines, list) or any(not isinstance(e, str) for e in engines):
            raise MalformedOriginError("SearXNG 결과 engines는 문자열 목록이어야 합니다")
        if published is not None and not isinstance(published, str):
            raise MalformedOriginError("SearXNG 결과 publishedDate는 문자열이어야 합니다")

        # 주소 파싱은 단일 netguard.parse_http_url()만 사용(scheme·host·port 1..65535 검증).
        parsed = netguard.parse_http_url(raw_url) if isinstance(raw_url, str) else None
        if parsed is None:
            dropped_invalid_urls += 1
            continue
        if len(out) >= limit:
            continue
        out.append({
            "title": title or "",
            "url": raw_url.strip(),
            "snippet": snippet or "",
            "engines": engines,
            "published": published,
        })

    if raw_results and not out:
        raise MalformedOriginError(f"SearXNG 결과 주소가 모두 잘못되어 남은 결과가 없습니다(버림 {dropped_invalid_urls}건)")

    raw_unresp = data.get("unresponsive_engines", [])
    if raw_unresp is None:
        raw_unresp = []
    if not isinstance(raw_unresp, list):
        raise MalformedOriginError(f"SearXNG unresponsive_engines는 목록이어야 합니다: {type(raw_unresp).__name__}")

    unresponsive: list[list[str]] = []
    for entry in raw_unresp:
        if isinstance(entry, str):
            unresponsive.append([entry, "unresponsive"])
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2 and isinstance(entry[0], str) and isinstance(entry[1], str):
            unresponsive.append([entry[0], entry[1]])
        else:
            raise MalformedOriginError("SearXNG unresponsive_engines 항목은 [문자열, 문자열] 또는 문자열이어야 합니다")

    res_dict: dict = {"results": out, "unresponsive_engines": unresponsive}
    if dropped_invalid_urls:
        res_dict["dropped_invalid_urls"] = dropped_invalid_urls
    return netguard.sanitize_payload(res_dict)


@register("search", "searxng")
def search_searxng(query: str, *, base_url: str, limit: int, timeout: int,
                   categories: str = "general", language: str = "auto",
                   min_interval: float = 1.5, max_bytes: int = 5_000_000,
                   deny_hosts=(), requester=None, sleep=time.sleep,
                   now=time.monotonic) -> dict:
    safe_base = netguard.check_searxng_url(base_url)
    _pace(min_interval, sleep=sleep, now=now)
    req_fn = requester or transport.request
    effective_lang = _detect_language(query) if language == "auto" else language
    try:
        resp = req_fn(
            f"{safe_base}/search",
            backend="http",
            timeout=timeout,
            max_bytes=max_bytes,
            deny_hosts=deny_hosts,
            params={"q": query, "format": "json", "categories": categories, "language": effective_lang},
            allow_redirects=False,
            local_exact_base=safe_base,
            stop_on_refusal=True,
            engine_tag="searxng",
        )
    except (policy.Denied, RefusedStop):
        raise
    except (OSError, TimeoutError, ConnectionError) as e:
        raise Unavailable(f"SearXNG에 닿지 않음: {netguard.sanitize_text(str(e))}") from None

    if resp.status >= 500 or resp.status >= 400:
        raise Unavailable(f"SearXNG HTTP 오류({resp.status})")

    return _parse_searxng_payload(resp.body, truncated=resp.truncated, limit=limit)
