"""부품 경계. 역할(fetch·extract·search·media)마다 이름→부품 등록표 하나.

부품은 늦게 불러온다(lazy import): 설치되지 않은 부품은 «없음»으로 건너뛰고 다음 단계로 간다.
새 부품 = 이 폴더에 파일 하나 + register() 한 줄. 고르기와 순서는 config.toml [engines] 한 곳.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .. import verdict as _verdict

REGISTRY: dict[str, dict[str, Callable]] = {"fetch": {}, "extract": {}, "search": {}, "media": {}}


class Unavailable(Exception):
    """부품이 설치되지 않았거나 이 기계에서 쓸 수 없음."""


class NotApplicable(Unavailable):
    """이 주소는 이 부품의 대상이 아님(사이트 전용 부품). 시도 기록에 남기지 않고 건너뛴다."""


class Blocked(Exception):
    """사이트가 막음(일시적 우회 가능 또는 재시도 대상)."""


class RefusedStop(Blocked):
    """출처가 명시적으로 거절함(401·402·403·429·로그인·동의·로봇 금지). 다른 엔진으로 재시도하지 않고 즉시 중단한다."""

    def __init__(
        self,
        message: str,
        result_status: str = _verdict.STATUS_BLOCKED,
        reason: str = "refused",
        hint: str | None = None,
        http_status: int | None = None,
        retry_after: tuple[str, ...] = (),
    ):
        super().__init__(message)
        self.result_status = result_status
        self.reason = reason
        self.hint = hint
        self.http_status = http_status
        self.retry_after = retry_after  # 원천이 보낸 Retry-After의 글자 그대로. 온 만큼 모두


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    body: bytes
    content_type: str
    engine: str
    headers: dict = field(default_factory=dict)
    truncated: bool = False
    final_partial: bool = False  # 정식 경로 부품이 직접 표시. 「일부」여도 이 결과로 끝낸다(원본 머리글로는 켤 수 없다)
    notice: str | None = None  # 부품이 원본을 글로 바꾸며 알게 된 것. 판정의 알림 뒤에 붙는다
    inserted: tuple = ()  # 부품이 글에 넣은 그냥 글자들, 넣은 순서대로(verdict.put). 마지막 글에서 한 번 견준다
    source: tuple = ()  # 부품이 글로 바꾼 원본 화면의 줄들, 화면 순서대로. 마지막 글의 화면과 견준다(verdict.shown_gap)
    source_whole: bool = False  # 그 화면들을 통째로 바꿨다. 원본의 줄이 하나라도 빠지면 어긋난 것이다


def register(role: str, name: str):
    def deco(factory: Callable):
        REGISTRY[role][name] = factory
        return factory
    return deco


def get(role: str, name: str) -> Callable:
    try:
        return REGISTRY[role][name]
    except KeyError:
        raise Unavailable(f"등록되지 않은 부품: {role}/{name}") from None


CHALLENGE_MARKERS = (
    b"cf-chl", b"challenge-platform", b"Just a moment...", b"Attention Required",
    b"g-recaptcha", b"h-captcha", b"px-captcha", b"Access Denied", b"DataDome",
)

HARD_BLOCK_MARKERS = (
    b"There was a problem providing the content you requested",
    b"Please confirm you are a human by completing the captcha challenge",
)


def looks_unusable_extract(markdown: str, raw_body: bytes = b"", status: int = 200) -> str | None:
    """하위 호환 래퍼: 실제 판정은 verdict.classify() 한 곳에서만 수행한다."""
    v = _verdict.classify(markdown=markdown, raw_body=raw_body, http_status=status)
    return v.reason if v.status in _verdict.FAILURE_STATUSES else None


def looks_partial_extract(markdown: str, raw_body: bytes = b"", url: str = "") -> tuple[str | None, str | None]:
    """하위 호환 래퍼: 실제 판정은 verdict.classify() 한 곳에서만 수행한다."""
    v = _verdict.classify(markdown=markdown, raw_body=raw_body, http_status=200, url=url)
    if v.status == _verdict.STATUS_PARTIAL:
        return v.reason, v.hint
    return None, None


def looks_blocked(status: int, body: bytes) -> bool:
    if status in (401, 402, 403, 407, 429):
        return True
    if any(m in body for m in HARD_BLOCK_MARKERS):
        return True
    head = body[:20000]
    return len(body) < 50000 and any(m in head for m in CHALLENGE_MARKERS)


def load_builtin():
    from . import fetchers, extractors, searchers, elsevier, oa, public_apis  # noqa: F401
