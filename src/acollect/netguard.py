"""나가는 연결 검사·IP 고정·자격 증명 정제 단일 경계.

모든 외부 수집 요청(urllib · curl_cffi · elsevier_api)은 이 모듈의
check_and_pin_url()을 거친다. 내부 검색 백엔드(SearXNG)는 check_searxng_url()로 분리한다.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

from . import policy

# 단위 시험(tests/test_basics.py)의 로컬 HTTPServer 전용 내부 훅.
# 환경 변수·CLI·MCP 인자로는 절대 켤 수 없다.
TEST_ALLOW_LOCALHOST = False

CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)

SENSITIVE_QUERY_KEYS = frozenset({
    "api_key", "apikey", "key", "token", "access_token", "refresh_token",
    "secret", "password", "passwd", "pwd", "auth", "sig", "signature",
    "x-els-apikey", "x-api-key", "session", "sessionid", "cookie",
})

SENSITIVE_HEADER_KEYS = frozenset({
    "authorization", "proxy-authorization", "cookie", "set-cookie",
    "x-api-key", "x-els-apikey", "x-auth-token",
})

_SECRET_TEXT_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)[^\s,;\"']+"),
    re.compile(r"(?i)(x-els-apikey\s*[:=]\s*)[^\s,;\"']+"),
    re.compile(r"(?i)(x-api-key\s*[:=]\s*)[^\s,;\"']+"),
    re.compile(r"(?i)((?:api[_-]?key|access[_-]?token|token|secret|password|passwd)\s*[:=]\s*)[^\s&,;\"']+"),
    re.compile(r"(https?://)([^/@\s]+):([^/@\s]+)@"),
)


@dataclass(frozen=True)
class ParsedURL:
    scheme: str
    host: str
    port: int
    path: str
    query: str
    netloc: str


@dataclass(frozen=True)
class PinnedTarget:
    url: str
    scheme: str
    host: str
    port: int
    pinned_ip: str


INVALID_URL_PLACEHOLDER = "[잘못된 주소]"


_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _validate_and_normalize_host(raw_host: str, netloc: str) -> str | None:
    """호스트 검증:
    - IPv6 리터럴([...] 또는 호스트 내 ':')은 지원 안 함 → None
    - IPv4 리터럴이면 그대로 허용
    - 도메인 이름은 idna 변환 후 [a-z0-9-] 낱말(1..63자, 앞뒤 하이픈 금지, 전체 ≤253자)만 허용
    - 공백·제어문자·기타 문자는 모두 실패"""
    if not raw_host or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw_host):
        return None
    if "[" in netloc or "]" in netloc or ":" in raw_host:
        return None
    if raw_host.endswith(".."):
        return None
    stripped = raw_host[:-1] if raw_host.endswith(".") else raw_host
    if not stripped:
        return None
    # IPv4 리터럴 확인
    try:
        ipaddress.IPv4Address(stripped)
        return stripped
    except ValueError:
        pass
    # 도메인 이름 IDNA(UTS-46) 정규화
    try:
        import idna
        ascii_host = idna.encode(stripped, uts46=True).decode("ascii").lower()
    except ImportError:
        try:
            ascii_host = stripped.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
    except Exception:
        return None
    if not ascii_host or len(ascii_host) > 253:
        return None
    labels = ascii_host.split(".")
    if any(not _LABEL_RE.match(lbl) for lbl in labels):
        return None
    return ascii_host


def parse_http_url(url: str, *, allow_any_scheme: bool = False) -> ParsedURL | None:
    """주소 파싱 단일 함수: scheme·host(IPv4 또는 IDNA 도메인, IPv6 리터럴 미지원)·port(1..65535) 검증."""
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in s):
        return None
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    if not allow_any_scheme and scheme not in ("http", "https"):
        return None
    if allow_any_scheme and not scheme:
        return None
    if not parts.hostname:
        return None
    host = _validate_and_normalize_host(parts.hostname, parts.netloc or "")
    if host is None:
        return None
    try:
        raw_port = parts.port
    except ValueError:
        return None
    if raw_port is None:
        port = 443 if scheme == "https" else 80
    else:
        if not (1 <= raw_port <= 65535):
            return None
        port = raw_port
    return ParsedURL(
        scheme=scheme,
        host=host,
        port=port,
        path=parts.path or "",
        query=parts.query or "",
        netloc=parts.netloc or "",
    )


def is_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address) and addr in CGNAT_NET:
        return False
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return bool(addr.is_global)


def _resolve_ips(host: str, port: int, resolver=None) -> list[str]:
    fn = resolver or socket.getaddrinfo
    try:
        infos = fn(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise policy.Denied(f"이름 풀이 실패({host}): {exc}") from None
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in ips:
            ips.append(sockaddr[0])
    if not ips:
        raise policy.Denied(f"풀이된 IP 없음: {host}")
    return ips


def check_and_pin_url(
    url: str,
    deny_hosts: list[str] | tuple[str, ...] = (),
    *,
    resolver=None,
    require_https: bool = False,
    allowed_exact_host: str | None = None,
) -> PinnedTarget:
    """외부 연결 전 단일 검사: parse_http_url() 검증, 금지 호스트 차단, 모든 풀이 IP가 공개 주소인지 확인 후 IP 고정."""
    parsed = parse_http_url(url)
    if parsed is None:
        raise policy.Denied(f"잘못된 주소입니다: {INVALID_URL_PLACEHOLDER}")
    scheme, host, port = parsed.scheme, parsed.host, parsed.port
    if require_https and scheme != "https":
        raise policy.Denied(f"https 주소만 허용합니다: {sanitize_url(url)}")
    if allowed_exact_host is not None and host != allowed_exact_host.lower():
        raise policy.Denied(f"허용된 전용 호스트({allowed_exact_host})가 아닙니다: {host}")
    for denied in deny_hosts:
        d = denied.lower().rstrip(".")
        if host == d or host.endswith("." + d):
            raise policy.Denied(f"차단 목록 사이트입니다(금융 로그인 사이트 제외 규칙): {host}")

    # 리터럴 IP인지 먼저 확인
    literal_ip = None
    try:
        ipaddress.ip_address(host)
        literal_ip = host
    except ValueError:
        pass

    ips = [literal_ip] if literal_ip is not None else _resolve_ips(host, port, resolver=resolver)

    if TEST_ALLOW_LOCALHOST and host in ("127.0.0.1", "localhost", "::1") and all(
        ipaddress.ip_address(ip).is_loopback for ip in ips
    ):
        return PinnedTarget(url=url, scheme=scheme, host=host, port=port, pinned_ip=ips[0])

    for ip in ips:
        if not is_public_ip(ip):
            raise policy.Denied(f"비공개·내부망 IP 연결 차단({host} -> {ip})")

    pinned = next((ip for ip in ips if ":" not in ip), ips[0])
    return PinnedTarget(url=url, scheme=scheme, host=host, port=port, pinned_ip=pinned)


def check_searxng_url(base_url: str) -> str:
    """내부 검색 백엔드(SearXNG) 전용 고정 경로 검사: loopback http만 허용."""
    parsed = parse_http_url(base_url)
    if parsed is None:
        raise policy.Denied("잘못된 SearXNG 주소입니다")
    if parsed.host not in ("127.0.0.1", "localhost", "::1"):
        raise policy.Denied(f"SearXNG는 로컬 loopback 주소만 허용합니다: {parsed.host}")
    return base_url.strip().rstrip("/")


def check_searxng_exact(url: str, configured_base: str) -> PinnedTarget:
    """로컬 검색 요청은 설정된 단일 (scheme, host, port) 출처 하나만 예외 허용한다."""
    safe_base = check_searxng_url(configured_base)
    bp = parse_http_url(safe_base)
    up = parse_http_url(url)
    if bp is None or up is None:
        raise policy.Denied(f"잘못된 SearXNG 요청 주소입니다: {INVALID_URL_PLACEHOLDER}")
    if (up.scheme, up.host, up.port) != (bp.scheme, bp.host, bp.port):
        raise policy.Denied(
            f"SearXNG 허용 출처({bp.scheme}://{bp.host}:{bp.port}) 외 연결 거부: {sanitize_url(url)}"
        )
    pinned_ip = "::1" if bp.host == "::1" else "127.0.0.1"
    return PinnedTarget(url=url.strip(), scheme=up.scheme, host=up.host, port=up.port, pinned_ip=pinned_ip)


def check_elsevier_url(url: str, *, resolver=None) -> PinnedTarget:
    """Elsevier API 키 전송 전용 경계: https://api.elsevier.com 만 허용."""
    return check_and_pin_url(
        url,
        deny_hosts=(),
        resolver=resolver,
        require_https=True,
        allowed_exact_host="api.elsevier.com",
    )


def sanitize_url(url: str) -> str:
    """주소에서 user:pass 자격 증명, 민감한 쿼리 값, 조각(#fragment)을 모두 지운다.
    주소를 읽지 못하면 원문을 되돌리거나 sanitize_text를 부르지 않고 고정 문구([잘못된 주소])를 반환한다."""
    if not isinstance(url, str) or not url.strip():
        return ""
    parsed = parse_http_url(url)
    if parsed is None:
        return INVALID_URL_PLACEHOLDER
    netloc = parsed.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[-1]
    if ":" in netloc:
        h_part, p_part = netloc.rsplit(":", 1)
        if h_part.endswith("."):
            netloc = f"{h_part[:-1]}:{p_part}"
    elif netloc.endswith("."):
        netloc = netloc[:-1]
    query = parsed.query
    if query:
        cleaned = []
        for k, v in parse_qsl(query, keep_blank_values=True):
            plain = _decode_fully(k)
            name = plain.strip().lower()
            if (not name or name in SENSITIVE_QUERY_KEYS) and not _is_benign_numeric_key(plain, v):
                cleaned.append((k, "REDACTED"))
            else:
                cleaned.append((k, v))
        query = urlencode(cleaned)
    return urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))


def contains_secret(secret: str | None, *texts: str | bytes | None) -> bool:
    """메모리에서만 비밀값 되돌아옴(echo) 여부를 확인한다. 비밀값 자체는 절대 기록·반환하지 않는다."""
    if not secret or len(secret) < 4:
        return False
    secret_b = secret.encode("utf-8", errors="ignore")
    for item in texts:
        if item is None:
            continue
        if isinstance(item, bytes):
            if secret_b and secret_b in item:
                return True
        elif isinstance(item, str):
            if secret in item:
                return True
    return False


def sanitize_headers(headers: dict | None) -> dict:
    """원시 응답/요청 머리글에서 인증·쿠키·API 키를 제거한다."""
    if not headers:
        return {}
    out = {}
    for k, v in dict(headers).items():
        ks = str(k)
        if ks.lower() in SENSITIVE_HEADER_KEYS:
            continue
        out[ks] = sanitize_text(str(v))
    return out


_NUMERIC_KEY_RE = re.compile(r"^[0-9]{6,30}$")


def _is_benign_numeric_key(name: str, raw_value: str) -> bool:
    """주소·글·JSON 속 이름이 정확히 'key'이고 값이 숫자로만 된 6~30자리면 기사·게시물 번호로 보아 가리지 않는다."""
    return name == "key" and bool(_NUMERIC_KEY_RE.fullmatch(raw_value))


_SENSITIVE_KEY_ASSIGN_RE = re.compile(
    r"(?i)((?<![\w-])("
    + "|".join(re.escape(k) for k in sorted(SENSITIVE_QUERY_KEYS, key=len, reverse=True))
    + r")\s*=\s*)([^\s&,;\"'#<>]+)"
)


def _redact_key_assign(match: re.Match) -> str:
    if _is_benign_numeric_key(match.group(2), match.group(3)):
        return match.group(0)
    return f"{match.group(1)}REDACTED"
_URL_CHUNK_RE = re.compile(r"https?://[^\s,;。、]+", re.I)
_AFTER_URL_RE = re.compile(r"[\s:=]*(?:(?:bearer|basic)\s+)?", re.I)
_HELD_RE = re.compile("\x00(\\d+)\x00")
_HOST_STOP_RE = re.compile(r"[/?#)\]>,;\"']")

URL_KEYS = frozenset({
    "url", "final_url", "pdf_url", "oa_url",
    "url_for_pdf", "url_for_landing_page", "landing_page_url", "landing",
    "dropped_invalid_urls", "source", "links", "href", "self",
    "start", "same_as", "crawl_url",  # 훑기
    "id", "ids", "doi", "license",
})


def _is_standalone_http_url(text: str) -> bool:
    s = text.strip()
    return bool(s) and s.lower().startswith(("http://", "https://")) and not any(ch.isspace() for ch in s)


def _redact_secret_text(text: str) -> str:
    out = text
    for pat in _SECRET_TEXT_PATTERNS:
        if pat.groups == 3:
            out = pat.sub(r"\1REDACTED:REDACTED@", out)
        else:
            out = pat.sub(r"\1REDACTED", out)
    return out


def _replace_url_chunk(match: re.Match) -> str:
    chunk = match.group(0)
    scheme, after = chunk.split("://", 1)
    host_part = _HOST_STOP_RE.split(after, 1)[0]
    parsed = parse_http_url(f"{scheme}://{host_part}")
    return f"[링크: {parsed.host}]" if parsed is not None else "[링크]"


def _value_follows(url: re.Match) -> bool:
    """주소가 민감 키로 끝나고 값이 그 뒤(공백 다음)에 이어지는가. 그런 주소는 떼어 두지 않고 값부터 가린다."""
    text, end = url.string, url.end()
    stop = _AFTER_URL_RE.match(text, end).end() + 1
    return stop > end + 1 and any(
        m.end(1) > end
        for pat in (*_SECRET_TEXT_PATTERNS[:-1], _SENSITIVE_KEY_ASSIGN_RE)
        for m in pat.finditer(text, url.start(), stop)
    )


def sanitize_text(text: str) -> str:
    """오류 문구·로그·메타데이터 문자열에서 자격 증명·민감 키 값을 가리고 문장 속 주소는 호스트만 남긴다."""
    if not isinstance(text, str) or not text:
        return ""
    # 주소는 일본어·중국어 마침표와 쉼표에서 끝난다. 먼저 떼어 두고, 남은 글 전체에서 값을 가린다.
    # 그래서 주소 뒤 문장은 남고, 문장 속 민감값은 그 부호가 들어 있어도 끝까지 가려진다.
    out = _SECRET_TEXT_PATTERNS[-1].sub(r"\1REDACTED:REDACTED@", text.replace("\x00", "\ufffd"))
    held: list[str] = []

    def hold(match: re.Match) -> str:
        if _value_follows(match):
            return match.group(0)
        held.append(_replace_url_chunk(match))
        return f"\x00{len(held) - 1}\x00"

    out = _URL_CHUNK_RE.sub(hold, out)
    out = _SENSITIVE_KEY_ASSIGN_RE.sub(_redact_key_assign, _redact_secret_text(out))
    out = _URL_CHUNK_RE.sub(_replace_url_chunk, out)
    return _HELD_RE.sub(lambda m: held[int(m.group(1))], out)


# JSON에서는 흔한 칸 이름이라 값 모양까지 보고 가린다. {"key": "PER"}, {"session": "정규장"}은 정상 값이다.
_JSON_WEAK_KEYS = frozenset({"key", "session"})
_JSON_STRONG_KEYS = (SENSITIVE_QUERY_KEYS | SENSITIVE_HEADER_KEYS) - _JSON_WEAK_KEYS
_JSON_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|[\[\]{}:,]|[^\s"\[\]{}:,]+', re.S)

_JSON_COLON_RE = re.compile(r"\s*:")


def _json_key_kind(name: str) -> str:
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower().replace("-", "_").replace(" ", "_")
    parts = snake.split("_")
    tails = {"_".join(parts[i:]) for i in range(len(parts))}
    if tails & {k.replace("-", "_") for k in _JSON_STRONG_KEYS}:
        return "strong"
    return "weak" if parts[-1] in _JSON_WEAK_KEYS else ""


def _json_looks_secret(value: str) -> bool:
    return len(value) >= 12 and value.isascii() and not re.search(r"\s", value) and re.search(r"[0-9]", value) is not None


_PAIR_RE = re.compile(r"([?&;#])([^=&?#;\s\"'<>]{1,200})=([^&#;\s\"'<>]*)")
_USERINFO_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{1,20}://)[^/?#\s\"'<>]*@")


def _decode_fully(text: str) -> str:
    """겹쳐 쓴 주소 인코딩까지 푼다. 다섯 번 안에 풀리지 않으면 빈 글을 돌려주고, 부른 쪽이 가린다."""
    for _ in range(5):
        plain = unquote_plus(text)
        if plain == text:
            return text
        text = plain
    return ""


def _sanitize_json_string(value: str) -> str:
    """본문 자료라서 주소는 지우지 않는다. sanitize_url과 같은 이름 기준으로, 인코딩을 푼 이름을 보고 값만 가린다.
    값 안에 또 다른 주소가 들어 있으면 풀어서 보고, 민감값이 있으면 그 값 전체를 가린다."""
    def pair(m: re.Match) -> str:
        plain, raw = _decode_fully(m.group(2)), m.group(3)
        name = plain.strip().lower()
        hide = not name or name in SENSITIVE_QUERY_KEYS or _json_key_kind(name) == "strong"
        if hide and _is_benign_numeric_key(plain, raw):
            hide = False
        if not hide and "%" in raw:
            inner = _decode_fully(raw)
            hide = not inner or (inner != raw and _sanitize_json_string(inner) != inner)
        return f"{m.group(1)}{m.group(2)}=REDACTED" if hide else m.group(0)

    out = _USERINFO_RE.sub(r"\1REDACTED@", value)
    out = _PAIR_RE.sub(pair, out)
    return _SENSITIVE_KEY_ASSIGN_RE.sub(_redact_key_assign, _redact_secret_text(out))


def _no_constant(name: str):
    raise ValueError(f"표준 JSON에 없는 값: {name}")


def sanitize_json_text(text: str) -> str:
    """받은 JSON 글에서 민감한 칸의 값을 통째로 가린다. 값이 묶음이면 묶음 전체를 가린다.
    다시 조립하지 않으므로 숫자, 순서, 겹친 칸은 그대로 남는다.
    구조를 끝까지 읽을 수 없는 글(깨짐, 잘림, NaN 같은 표준 밖 값)은 안전하게 가릴 수 없으니 빈 글을 돌려준다."""
    if not isinstance(text, str) or not text.strip():
        return ""
    import json
    try:
        json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return ""
    out, pos, kind, skip = [], 0, "", 0
    for m in _JSON_TOKEN_RE.finditer(text):
        gap, tok = text[pos:m.start()], m.group(0)
        pos = m.end()
        if skip:  # 민감한 묶음의 안쪽은 아무것도 내보내지 않는다
            skip += (tok in "[{") - (tok in "]}")
            continue
        out.append(gap)
        if tok in ",:]}":
            if tok != ":":
                kind = ""
        elif tok in "[{":
            if kind == "strong":
                tok, skip = '"REDACTED"', 1
            kind = ""
        elif tok[0] == '"':
            value = json.loads(tok)
            if _JSON_COLON_RE.match(text, m.end()):
                clean, kind = _sanitize_json_string(value), _json_key_kind(value)
            elif kind == "strong" or (kind == "weak" and _json_looks_secret(value)):
                clean = "REDACTED"
            else:
                clean = _sanitize_json_string(value)
            if clean != value:
                tok = json.dumps(clean, ensure_ascii=False)
        elif kind == "strong":
            tok = '"REDACTED"'
        out.append(tok)
    out.append(text[pos:])
    return "".join(out)


def sanitize_payload(
    obj,
    *,
    preserve_keys: frozenset[str] = frozenset({"markdown"}),
    _in_url_key: bool = False,
    _ids_map: bool = False,
):
    """응답과 보관 양쪽이 공유하는 단일 정리 함수.
    - URL_KEYS 칸(목록·하위 사전 포함)의 공백 없는 온전한 http(s) 주소: sanitize_url
    - 그 외 모든 문자열(제목·요약·오류 등): 시작 글자와 관계없이 sanitize_text
    - preserve_keys(기본: 공개 페이지 본문 'markdown'): 공개 본문 보존 정책에 따라 원문 유지"""
    if isinstance(obj, str):
        if _in_url_key and _is_standalone_http_url(obj):
            return sanitize_url(obj)
        return sanitize_text(obj)
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            ks = str(k)
            if ks in preserve_keys:
                cleaned[ks] = v
            else:
                cleaned[ks] = sanitize_payload(
                    v, preserve_keys=preserve_keys, _in_url_key=(_ids_map or ks in URL_KEYS), _ids_map=(ks == "ids")
                )
        return cleaned
    if isinstance(obj, list):
        return [sanitize_payload(v, preserve_keys=preserve_keys, _in_url_key=_in_url_key) for v in obj]
    if isinstance(obj, tuple):
        return tuple(sanitize_payload(v, preserve_keys=preserve_keys, _in_url_key=_in_url_key) for v in obj)
    return obj
