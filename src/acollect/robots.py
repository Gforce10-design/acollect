"""RFC 9309 robots.txt 확인·캐시와, 거절됐을 때의 공식 경로 안내.

- 호스트(scheme, host, port)마다 한 번 받아 24시간(86400초) 메모리에 보관.
  단, 5xx·연결 실패·시간 초과(`robots_unreachable`)는 10분(600초)만 보관.
- 같은 출처로 동시에 여러 요청이 들어와도 출처별 잠금으로 robots.txt는 한 번만 조회하고 결과를 공유한다.
  다른 출처끼리는 서로 기다리지 않으며, 조회 중 예외가 나도 대기자 잠금이 풀린다.
- RFC 9309 §2.2.2 경로 정규화·비교(정규식 미사용, 와일드카드 * 다수에도 선형/다항 시간).
- 리다이렉트 홉마다 다시 확인하며, 막힌 주소에는 본문 요청을 보내지 않는다.
- 설명서가 있는 공식 API에는 적용하지 않는다.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from . import __version__, netguard, policy, verdict
from .adapters import RefusedStop

PRODUCT_TOKEN = "acollect"
DEFAULT_USER_AGENT = f"acollect/{__version__} (personal reader)"
CACHE_TTL_SECONDS = 86400
UNREACHABLE_TTL_SECONDS = 600
MAX_ROBOTS_BYTES = 500 * 1024

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, int], tuple[float, "RobotsPolicy"]] = {}
_ORIGIN_LOCKS: dict[tuple[str, str, int], threading.Lock] = {}

_UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_KEPT = _UNRESERVED | frozenset(b":/?#[]@!$&'()*+,;=%")
_HEX = frozenset(b"0123456789abcdefABCDEF")


def normalize(text: str, *, rule: bool) -> str:
    """퍼센트 표기를 한 가지로 맞춘다. 풀어도 뜻이 같은 글자(영문·숫자·-._~)만 풀고 나머지는 대문자 %XX로 둔다.
    규칙의 *와 $는 기호이고, 주소에 든 글자 *와 $는 %2A와 %24로 적어 기호와 섞이지 않게 한다.
    규칙에서도 $는 맨 끝에 있을 때만 기호다."""
    raw, out, i = text.encode("utf-8", "surrogatepass"), [], 0
    while i < len(raw):
        byte = raw[i]
        if byte == 0x25 and i + 2 < len(raw) and raw[i + 1] in _HEX and raw[i + 2] in _HEX:
            byte, i = int(raw[i + 1:i + 3], 16), i + 3
            out.append(chr(byte) if byte in _UNRESERVED else f"%{byte:02X}")
            continue
        i += 1
        if byte == 0x25 or byte not in _KEPT or not rule and byte in b"*$" or byte == 0x24 and i < len(raw):
            out.append(f"%{byte:02X}")
        else:
            out.append(chr(byte))
    return "".join(out)


def matches(pattern: str, path: str) -> bool:
    """둘 다 normalize를 거친 글. 앞에서부터 맞고, 끝의 $가 있으면 끝까지 맞아야 한다."""
    anchored = pattern.endswith("$")
    parts = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(parts[0]):
        return False
    at = len(parts[0])
    if len(parts) == 1:
        return not anchored or at == len(path)
    for part in parts[1:-1]:
        found = path.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    last = parts[-1]
    if anchored:
        return len(path) - len(last) >= at and path.endswith(last)
    return path.find(last, at) >= 0


def clear_cache() -> None:
    """단위 시험용 캐시 초기화."""
    with _CACHE_LOCK:
        _CACHE.clear()
        _ORIGIN_LOCKS.clear()


def _get_origin_lock(origin_key: tuple[str, str, int]) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _ORIGIN_LOCKS.get(origin_key)
        if lock is None:
            lock = threading.Lock()
            _ORIGIN_LOCKS[origin_key] = lock
        return lock


def local_hint_for(url: str) -> str | None:
    """robots.txt 차단 또는 거절 시 대신 볼 공식 경로가 정해진 호스트의 안내."""
    parsed = netguard.parse_http_url(url)
    if parsed is None:
        return None
    host = parsed.host.lower()
    if host == "dart.fss.or.kr" or host.endswith(".dart.fss.or.kr"):
        rcp_no = ""
        for k, v in parse_qsl(parsed.query, keep_blank_values=False):
            if k.lower() == "rcpno" and v.strip().isdigit():
                rcp_no = v.strip()
                break
        if rcp_no:
            return (
                f"DART 공시(접수번호 {rcp_no})는 robots.txt 차단 경로입니다. "
                "공식 OpenDART API(opendart.fss.or.kr)에서 같은 접수번호로 받으세요."
            )
        return (
            "DART 공시 뷰어는 robots.txt 차단 경로입니다. "
            "공식 OpenDART API(opendart.fss.or.kr)를 쓰세요."
        )
    if host in ("finance.naver.com", "m.stock.naver.com") or host.endswith((".finance.naver.com", ".stock.naver.com")):
        return "네이버 시세 주소는 robots.txt 차단 경로입니다. 거래소(KRX)의 공식 자료를 쓰세요."
    if host == "sec.gov" or host.endswith(".sec.gov"):
        return (
            "SEC(sec.gov)는 연락처가 포함된 User-Agent를 요구해 거절할 수 있습니다. "
            "이 도구는 연락처를 보내지 않습니다. SEC의 접근 안내(sec.gov의 accessing-edgar-data)를 보세요."
        )
    return None


@dataclass(frozen=True)
class _Rule:
    allow: bool
    pattern: str
    length: int


class RobotsPolicy:
    """파싱된 단일 호스트 robots.txt 정책."""

    def __init__(self, rules: list[_Rule], *, default_allow: bool = True, unreachable: bool = False, crawl_delay: float | None = None):
        self._rules = tuple(rules)
        self._default_allow = default_allow
        self.unreachable = unreachable
        self.crawl_delay = crawl_delay  # 원천이 바라는 요청 사이의 초(훑기가 따름)

    @classmethod
    def allow_all(cls) -> "RobotsPolicy":
        return cls([], default_allow=True, unreachable=False)

    @classmethod
    def unreachable_all(cls) -> "RobotsPolicy":
        return cls([], default_allow=False, unreachable=True)

    def is_allowed(self, target: str) -> bool:
        if not self._rules:
            return self._default_allow
        path = target if target.startswith("/") else "/" + target
        norm_path = normalize(path, rule=False)
        best_len = -1
        best_allow = True
        matched = False
        for rule in self._rules:
            if matches(rule.pattern, norm_path):
                matched = True
                if rule.length > best_len or (rule.length == best_len and rule.allow and not best_allow):
                    best_len = rule.length
                    best_allow = rule.allow
        return best_allow if matched else True


def parse_robots(text: str, *, product_token: str = PRODUCT_TOKEN) -> RobotsPolicy:
    """RFC 9309 robots.txt 파서 (`product_token` 그룹 우선, 없으면 `*`, 긴 규칙 우선)."""
    body = (text or "").lstrip("\ufeff")
    token = product_token.lower()
    groups: list[tuple[list[str], list[_Rule], list[float]]] = []
    cur_agents: list[str] = []
    cur_rules: list[_Rule] = []
    cur_delays: list[float] = []
    seen_rule = False

    def flush():
        nonlocal cur_agents, cur_rules, cur_delays, seen_rule
        if cur_agents:
            groups.append((cur_agents, cur_rules, cur_delays))
        cur_agents = []
        cur_rules = []
        cur_delays = []
        seen_rule = False

    for raw_line in body.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = line.split(":", 1)
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            if not value:
                continue
            if seen_rule:
                flush()
            cur_agents.append(value.lower())
        elif field in ("allow", "disallow"):
            if not cur_agents:
                continue
            seen_rule = True
            if not value:
                continue
            norm_rule = normalize(value, rule=True)
            cur_rules.append(_Rule(
                allow=(field == "allow"),
                pattern=norm_rule,
                length=len(norm_rule),
            ))
        elif field == "crawl-delay" and cur_agents and re.fullmatch(r"\d{1,6}(\.\d{1,3})?", value):
            cur_delays.append(float(value))  # 허용·금지 규칙의 묶음은 바꾸지 않는다
    flush()

    exact_found = False
    exact_rules: list[_Rule] = []
    wild_rules: list[_Rule] = []
    exact_delays: list[float] = []
    wild_delays: list[float] = []
    for agents, rules, delays in groups:
        if any(a == token or a.startswith(token + "/") for a in agents):
            exact_found = True
            exact_rules.extend(rules)
            exact_delays.extend(delays)
        elif "*" in agents:
            wild_rules.extend(rules)
            wild_delays.extend(delays)

    selected = exact_rules if exact_found else wild_rules
    return RobotsPolicy(selected, default_allow=True, crawl_delay=max(exact_delays if exact_found else wild_delays, default=None))


def _origin_robots_url(parsed: netguard.ParsedURL) -> tuple[tuple[str, str, int], str]:
    default_port = 443 if parsed.scheme == "https" else 80
    host_port = parsed.host if parsed.port == default_port else f"{parsed.host}:{parsed.port}"
    return (parsed.scheme, parsed.host, parsed.port), f"{parsed.scheme}://{host_port}/robots.txt"


def _fetch_policy(
    robots_url: str,
    *,
    timeout: float,
    deny_hosts=(),
    user_agent: str = DEFAULT_USER_AGENT,
    allowed_exact_host: str | None = None,
    deadline: float | None = None,
) -> RobotsPolicy:
    from . import transport
    try:
        resp = transport.request(
            robots_url,
            backend="http",
            timeout=min(float(timeout), 15.0),
            max_bytes=MAX_ROBOTS_BYTES,
            deny_hosts=deny_hosts,
            headers={"User-Agent": user_agent, "Accept": "text/plain,*/*"},
            allow_redirects=True,
            max_redirects=netguard.MAX_REDIRECTS,
            allowed_exact_host=allowed_exact_host,
            stop_on_refusal=False,
            check_robots=False,
            use_cookies=False,
            engine_tag="robots",
            deadline=deadline,
        )
    except (policy.Denied, policy.TimeUp):
        raise
    except Exception:
        # RFC 9309: 연결 실패·시간 초과·TLS 오류는 막힘(robots_unreachable)으로 본다
        return RobotsPolicy.unreachable_all()

    if 200 <= resp.status < 300:
        return parse_robots(resp.body.decode("utf-8", errors="replace"))
    if 400 <= resp.status < 500:
        return RobotsPolicy.allow_all()
    return RobotsPolicy.unreachable_all()


def check_allowed(
    url: str,
    *,
    timeout: float = 15,
    deny_hosts=(),
    user_agent: str = DEFAULT_USER_AGENT,
    allowed_exact_host: str | None = None,
    deadline: float | None = None,
) -> None:
    """주소가 robots.txt로 허용되는지 확인. 막혀 있으면 RefusedStop(robots_disallow 또는 robots_unreachable) 발생.
    allowed_exact_host를 주면 robots.txt가 다른 호스트로 옮겨 가도 따라가지 않는다."""
    parsed = netguard.parse_http_url(url)
    if parsed is None:
        raise policy.Denied(f"잘못된 주소입니다: {netguard.INVALID_URL_PLACEHOLDER}")
    origin_key, robots_url = _origin_robots_url(parsed)

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(origin_key)
    if cached is not None and now < cached[0]:
        pol = cached[1]
    else:
        origin_lock = _get_origin_lock(origin_key)
        with origin_lock:
            now2 = time.monotonic()
            with _CACHE_LOCK:
                cached2 = _CACHE.get(origin_key)
            if cached2 is not None and now2 < cached2[0]:
                pol = cached2[1]
            else:
                pol = _fetch_policy(robots_url, timeout=timeout, deny_hosts=deny_hosts, user_agent=user_agent,
                                    allowed_exact_host=allowed_exact_host, **({"deadline": deadline} if deadline is not None else {}))
                ttl = UNREACHABLE_TTL_SECONDS if pol.unreachable else CACHE_TTL_SECONDS
                with _CACHE_LOCK:
                    _CACHE[origin_key] = (time.monotonic() + ttl, pol)

    target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    if not pol.is_allowed(target):
        reason = "robots_unreachable" if pol.unreachable else "robots_disallow"
        label = "robots.txt 조회 실패" if pol.unreachable else "robots.txt 차단"
        raise RefusedStop(
            f"{label}: {netguard.sanitize_url(url)}",
            result_status=verdict.STATUS_BLOCKED,
            reason=reason,
            hint=local_hint_for(url),
        )


def crawl_delay(url: str) -> float | None:
    """이미 받아 둔 robots.txt의 Crawl-delay(초). 받아 둔 것이 없거나 적혀 있지 않으면 None. 요청을 보내지 않는다."""
    known = cached_policy(url)
    return known.crawl_delay if known else None


def cached_policy(url: str) -> RobotsPolicy | None:
    parsed = netguard.parse_http_url(url)
    with _CACHE_LOCK:
        cached = _CACHE.get((parsed.scheme, parsed.host, parsed.port)) if parsed else None
    return cached[1] if cached and time.monotonic() < cached[0] else None
