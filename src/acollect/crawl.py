"""사이트 훑기: 시작 주소에서 같은 호스트의 링크를 따라가며 쪽마다 core.read로 읽는다.

- 쪽마다의 검사와 판정은 core.read 그대로다. 받는 부품만 urllib 하나로 묶고(fetchers.fetch_urllib), 옮겨 갈 때마다 여기의 범위 검사를 거친다.
- 범위는 시작 주소의 호스트와 path_prefix다. 링크, 옮겨 간 주소, robots.txt가 모두 이 안에 있어야 한다.
- 부르기만 해도 바뀌는 주소(로그아웃·삭제 따위)는 열지 않고, 끝없이 늘어나는 주소(조건 조합·달력·되풀이 경로)는 몇 개까지만 연다.
- 다 보지 못했으면 다 봤다고 하지 않는다. 남은 수와 멈춘 까닭을 낸다.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import re
import tempfile
import time
from collections import deque
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, urlencode, urljoin

from . import core, netguard, policy, robots, verdict
from .adapters import RefusedStop, fetchers
from .adapters.extractors import _decode

SHORT_CHARS = 200          # 이보다 짧은 쪽은 「짧음」. 짧은 쪽끼리는 같은 본문으로 보지 않는다
FETCHES_PER_PAGE = 3       # 중복과 실패가 많아도 가져오기는 쪽 수 상한의 이 배수까지
TROUBLE_IN_A_ROW = 3       # 거절이나 서버·통신 실패가 이만큼 이어지면 멈춘다
MAX_FOUND = 20_000         # 기억하는 주소의 수
MAX_QUERIES = 30           # 한 경로에서 조건만 다른 주소
MAX_DATES = 24             # 날짜만 다른 주소(달력, 월별 목록)
MAX_URL = 1000
MAX_SEGMENTS = 12
MAX_CONDITIONS = 5

STOPS = {
    "page_limit": "쪽 수 상한에 닿음", "fetch_limit": "중복과 실패가 많아 가져오기 상한에 닿음", "time_limit": "전체 시간 상한에 닿음",
    "size_limit": "받은 크기 상한에 닿음", "rate_limited": "원천이 호출 제한(429)으로 거절함", "repeated_refusals": f"거절이나 실패가 {TROUBLE_IN_A_ROW}번 이어짐",
    "robots_unreachable": "robots.txt를 읽지 못함", "start_failed": "첫 쪽을 읽지 못함",
}

_ACTION = ("logout|logoff|signout|signoff|delete|remove|destroy|unsubscribe|cancel|checkout|vote|upvote|downvote|unlike|unfollow|revoke|deactivate"
           "|disable|purge|reset|revert|rollback|undo|trash|approve|reject|confirm|activate|buy|unpublish|markread")
_UNSAFE = re.compile(rf"(?:do|user|account|auth|member|admin|wp)?(?:{_ACTION})(?:(?:account|item|post|comment|user|cart|all|now|session|me|message|order|file|page|entry|password|id)s?)?"
                     r"|(?:addto|removefrom|moveto|emptythe|empty|clear)(?:the|my)?(?:cart|basket|bag|wishlist)")
_VERBS = frozenset("action act do op cmd command task mode method event func function operation".split())
_VERB_VALUES = re.compile(r"(?i:edit|add|create|new|update|save|submit|subscribe|like|follow|report|flag|publish|mark|send|join|leave|clear|empty|enable|login|register)(?![a-z])")  # add_to_cart, addItem은 맞고 newest는 아니다
_ONE_TIME = re.compile(r"_?(?:wpnonce|nonce|csrf|csrftoken|csrfmiddlewaretoken|authenticitytoken|xsrf|xsrftoken)")
_DROPPED = re.compile(r"utm_\w+|gclid|fbclid|msclkid|mc_[ce]id|phpsessid|jsessionid|sid|session_?id|aspsessionid\w*")
_DATE_KEYS = frozenset("year month day week date yr mon ymd ical from to start end".split())
_DATE_TAIL = re.compile(r"/(?:19|20|21)\d\d(?:[-/_.]?(?:0?[1-9]|1[0-2]|w\d\d)(?:[-/_.]?(?:0?[1-9]|[12]\d|3[01]))?)?/?(?:index\.\w+)?$")
_now, _sleep = time.monotonic, time.sleep


class OutOfScope(policy.Denied):
    """훑는 범위 밖이거나 열지 않기로 한 주소로 옮겨 감."""


class Busy(Exception):
    """같은 호스트를 이미 다른 훑기가 읽고 있음."""


# ── 주소 ────────────────────────────────────────────────────────────
def _word(text: str) -> str:
    """부호를 풀고 소문자 낱말 하나로 붙인다: Log-Out.php → logout."""
    text = netguard._decode_fully(text).rsplit(":", 1)[-1]
    return re.sub(r"[-_.\s\[\]]", "", re.sub(r"\.\w{2,5}$", "", text)).lower()


def side_effect(path: str, query: str) -> bool:
    """부르기만 해도 무언가 바뀔 수 있는 주소인가. 글 제목 속 낱말(how-to-delete-files)은 치지 않고 조각 전체가 맞을 때만 본다."""
    if any(_UNSAFE.fullmatch(_word(s)) for s in re.split(r"[/;]", path)):
        return True
    for key, value in parse_qsl(query, keep_blank_values=True):
        k, v = _word(key), _word(value)
        if _UNSAFE.fullmatch(k) or _ONE_TIME.fullmatch(k) or k in _VERBS and (_UNSAFE.fullmatch(v) or _VERB_VALUES.match(netguard._decode_fully(value).strip())):
            return True
    return False


class Scope:
    def __init__(self, start: str, path_prefix: str | None):
        p = netguard.parse_http_url(start)
        if p is None:
            raise ValueError("url은 http나 https로 시작하는 주소여야 합니다")
        self.host, self.scheme, self.port = p.host, p.scheme, p.port
        self.prefix = robots.normalize(path_prefix, rule=False) if path_prefix else ""
        if self.prefix and (not self.prefix.startswith("/") or "?" in self.prefix or "#" in self.prefix):
            raise ValueError("path_prefix는 /로 시작하는 경로여야 합니다(예: /3/tutorial/)")

    def goes_down(self, p) -> bool:
        """https로 시작했는데 http를 가리키는가. 그런 주소는 링크든 옮겨 간 주소든 https로 바꿔 연다."""
        return (self.scheme, self.port, p.scheme, p.port) == ("https", 443, "http", 80)

    def clean(self, url: str) -> str | None:
        """요청할 주소로 다듬는다: 조각·추적 꼬리표·세션 번호를 떼고, 한글과 빈칸을 부호로 적는다. 주소가 아니면 None."""
        head = re.match(r"\s*([a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]*)([^#]*)", re.sub(r"[\t\r\n]", "", url))
        p = netguard.parse_http_url(head[1] + quote(head[2].strip(), safe="%/:?@!$&'()*+,;=~-._")) if head else None
        if p is None or "@" in p.netloc:
            return None
        scheme, port = ("https", 443) if self.goes_down(p) else (p.scheme, p.port)
        path = re.sub(r";(?:jsessionid|phpsessid|sid)=[^/;]*", "", p.path or "/", flags=re.I)
        pairs = parse_qsl(p.query, keep_blank_values=True)
        kept = [kv for kv in pairs if not _DROPPED.fullmatch(kv[0].lower())]
        query = p.query if kept == pairs else urlencode(kept)
        shown = "" if port == (443 if scheme == "https" else 80) else f":{port}"
        return f"{scheme}://{p.host}{shown}{path}" + (f"?{query}" if query else "")

    @staticmethod
    def key(url: str) -> str:
        """같은 주소인지 볼 때 쓰는 꼴. http와 https, 조건의 순서, 부호 표기의 차이는 무시한다."""
        p = netguard.parse_http_url(url)
        query = urlencode(sorted(parse_qsl(p.query, keep_blank_values=True)))
        port = "" if p.port in (80, 443) else p.port
        return f"{p.host}:{port}{robots.normalize(p.path or '/', rule=False)}?{query}"

    def refuse(self, url: str) -> str | None:
        """열지 않는 까닭. 링크와 옮겨 간 주소와 시작 주소를 모두 이 하나로 본다."""
        p = netguard.parse_http_url(url)
        if p is None or "@" in p.netloc:
            return "not_an_address"
        if p.host != self.host:
            return "other_host"
        if (p.scheme, p.port) != (self.scheme, self.port) and (self.scheme, self.port, p.scheme, p.port) != ("http", 80, "https", 443):
            return "other_host"
        plain = netguard._decode_fully(p.path)
        if (p.path and not plain) or {".", ".."} & set(re.split(r"[/\\]", plain)):
            return "other_path"
        if self.prefix and not robots.normalize(p.path or "/", rule=False).startswith(self.prefix):
            return "other_path"
        return "side_effect" if side_effect(p.path, p.query) else None


class Traps:
    """끝없이 늘어나는 주소를 센다. 까닭을 돌려주면 열지 않는다."""

    def __init__(self):
        self.queries: dict[str, int] = {}
        self.dates: dict[str, int] = {}

    def refuse(self, url: str) -> str | None:
        p = netguard.parse_http_url(url)
        parts = [s for s in p.path.split("/") if s]
        pairs = parse_qsl(p.query, keep_blank_values=True)
        if len(url) > MAX_URL or len(parts) > MAX_SEGMENTS or any(parts.count(s) > 2 for s in parts):
            return "endless_path"
        if len(pairs) > MAX_CONDITIONS:
            return "too_many_conditions"
        dated = _DATE_TAIL.search(p.path)
        if dated or any(k.lower() in _DATE_KEYS or k.lower().endswith(("date", "month", "year")) for k, _ in pairs):
            place = p.path[:dated.start()] if dated else p.path
            self.dates[place] = self.dates.get(place, 0) + 1
            if self.dates[place] > MAX_DATES:
                return "too_many_dates"
        if pairs:
            self.queries[p.path] = self.queries.get(p.path, 0) + 1
            if self.queries[p.path] > MAX_QUERIES:
                return "too_many_queries"
        return None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.base, self.links = None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        href = a.get("href")
        if not href:
            return
        if tag == "base" and self.base is None:
            self.base = href
        elif tag in ("a", "area") and "download" not in a and (a.get("data-method") or "get").lower() == "get":
            self.links.append(href)


def links_of(body: bytes, content_type: str, url: str) -> list[str]:
    p = _Links()
    p.feed(_decode(body, content_type))
    p.close()
    out = []
    try:
        base = urljoin(url, p.base) if p.base else url
    except ValueError:
        base = url
    for href in p.links:
        with contextlib.suppress(ValueError):  # 깨진 주소 하나가 나머지를 막지 않는다
            out.append(urljoin(base, href.strip()))
    return out


# ── 본문 지문 ───────────────────────────────────────────────────────
def content_fingerprint(markdown: str) -> str | None:
    """공백·대소문자만 무시한 글의 sha256. 짧은 글(빈 쪽·메뉴만 남은 쪽)은 서로 다른 쪽을 같다고 하지 않게 지문을 내지 않는다."""
    norm = re.sub(r"\s+", " ", markdown or "").strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest() if len(norm) >= SHORT_CHARS else None


# ── 한 호스트에 하나씩 ──────────────────────────────────────────────
@contextlib.contextmanager
def _alone(host: str):
    """같은 컴퓨터에서 한 호스트를 한 번에 하나만 훑는다. 프로세스가 죽으면 잠금도 풀린다."""
    path = os.path.join(tempfile.gettempdir(), f"acollect-crawl-{os.getuid()}-{hashlib.sha256(host.encode()).hexdigest()[:24]}.lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(f"이 컴퓨터에서 {host}를 이미 훑는 중입니다. 끝난 뒤에 다시 부르세요") from None
        yield
    finally:
        os.close(fd)


def _within(name: str, value, top: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name}은(는) 1 이상의 정수여야 합니다")
    return min(value, top)


class _Walk:
    """한 번의 훑기. 받기와 시간·간격·크기를 한 곳에서 센다."""

    def __init__(self, cfg, scope: Scope, seconds: int):
        self.cfg, self.scope = cfg, scope
        self.deadline = _now() + seconds
        self.last: float | None = None
        self.received = 0
        self.got = self.refusal = self.asking = None

    def before_hop(self, url: str, hop: int) -> str:
        """요청마다(옮겨 간 뒤도) 보내기 직전에 불린다: 범위를 보고, 앞 요청과 사이를 띄운다."""
        p = netguard.parse_http_url(url)
        if hop and p and self.scope.goes_down(p):
            url = f"https://{p.host}{p.path or '/'}" + (f"?{p.query}" if p.query else "")
            if url == self.asking:  # https로 물었더니 같은 주소의 http로 가라고 함
                raise OutOfScope(f"http로만 여는 주소: {netguard.sanitize_url(url)}")
        self.asking = url
        if hop and (why := self.scope.refuse(url)):
            raise OutOfScope(f"범위 밖으로 옮겨 감({why}): {netguard.sanitize_url(url)}")
        self._take_turn(url)
        if robots.cached_policy(url) is None:  # http에서 https로 옮겨 가면 robots.txt도 새로 받는다
            self.robots_refusal(url)  # 막혀 있으면 transport가 요청 전에 멈춘다
            self._take_turn(url)
        return url

    def _take_turn(self, url: str) -> None:
        if self.last is not None:
            wait = self.last + max(self.cfg.crawl_min_interval, robots.crawl_delay(url) or 0) - _now()
            if wait > 0:
                if _now() + wait >= self.deadline:
                    raise policy.TimeUp("다음 요청을 보낼 차례가 시간 상한 뒤임")
                _sleep(wait)
        if _now() >= self.deadline:
            raise policy.TimeUp(STOPS["time_limit"])
        self.last = _now()

    def fetch(self, url: str):
        room = min(self.cfg.max_bytes, self.cfg.crawl_max_total_bytes - self.received)
        try:
            self.got = fetchers.fetch_urllib(url, self.cfg.timeout, room, self.cfg.deny_hosts, allowed_exact_host=self.scope.host,
                                             before_hop=self.before_hop, deadline=self.deadline)
        except RefusedStop as e:
            self.refusal = e
            raise
        finally:
            self.last = _now()
        self.received += len(self.got.body)
        return self.got

    def read(self, url: str) -> dict:
        self.got = self.refusal = None
        return core.read(self.cfg, url, None, page_fetch=self.fetch)

    def robots_refusal(self, url: str) -> RefusedStop | None:
        """막혀 있으면 요청을 보내지 않고 그 까닭을 돌려준다. robots.txt는 호스트마다 한 번만 받고, 받은 것도 한 번의 요청으로 센다."""
        fresh = robots.cached_policy(url) is None
        try:
            robots.check_allowed(url, timeout=self.cfg.timeout, deny_hosts=self.cfg.deny_hosts, user_agent=fetchers.UA,
                                 allowed_exact_host=self.scope.host, deadline=self.deadline)
        except RefusedStop as e:
            return e
        finally:
            if fresh:
                self.last = _now()
        return None


def crawl(cfg, url: str, max_pages: int = 20, path_prefix: str | None = None, store=None, *, max_depth: int = 5, max_seconds: int = 180) -> dict:
    scope = Scope(url, path_prefix)
    limits = {"max_pages": _within("max_pages", max_pages, cfg.crawl_max_pages), "max_depth": _within("max_depth", max_depth, cfg.crawl_max_depth),
              "max_seconds": _within("max_seconds", max_seconds, cfg.crawl_max_seconds), "max_total_bytes": cfg.crawl_max_total_bytes,
              "min_interval_seconds": cfg.crawl_min_interval}
    start = scope.clean(url)
    if why := (scope.refuse(start) if start else "not_an_address"):
        raise ValueError({"other_path": "시작 주소가 path_prefix 밖에 있습니다", "side_effect": "부르기만 해도 바뀔 수 있는 주소에서는 시작하지 않습니다"}
                         .get(why, "url은 http나 https로 시작하는 주소여야 합니다"))
    with _alone(scope.host):
        return _crawl(cfg, scope, start, limits, store)


def _crawl(cfg, scope: Scope, start: str, limits: dict, store) -> dict:
    walk, traps, began = _Walk(cfg, scope, limits["max_seconds"]), Traps(), _now()
    queue, seen = deque([(start, 0)]), {scope.key(start)}
    read_as: dict[str, str] = {}  # 읽은 주소(옮겨 간 주소 포함) → 결과에 적은 주소
    prints: dict[str, str] = {}
    pages, failed, dupes, skipped = [], [], [], {}
    fetches = trouble = too_deep = 0
    stop, cut, overflow, first_error = None, False, False, None

    def skip(why: str, address: str) -> None:
        skipped.setdefault(why, [0, address])[0] += 1

    while queue:
        if scope.key(queue[0][0]) in read_as:  # 다른 주소에서 옮겨 와 이미 읽음
            queue.popleft()
            continue
        stop = ("page_limit" if len(pages) >= limits["max_pages"] else "fetch_limit" if fetches >= limits["max_pages"] * FETCHES_PER_PAGE
                else "time_limit" if _now() >= walk.deadline else "size_limit" if walk.received >= cfg.crawl_max_total_bytes else None)
        if stop:
            break
        url, depth = queue.popleft()
        try:
            refusal = walk.robots_refusal(url)
            if refusal is not None and (url == start or refusal.reason != "robots_disallow"):
                failed.append({"url": url, "attempts": [["robots", str(refusal)]], "status": refusal.result_status, "reason": refusal.reason})
                first_error = first_error or refusal
                stop = "start_failed" if url == start else "robots_unreachable"
                break
            if refusal is not None:
                skip("robots", url)
                continue
            fetches += 1
            out = walk.read(url)
        except policy.TimeUp:
            queue.appendleft((url, depth))
            stop = "time_limit"
            break
        except (core.AllEnginesFailed, policy.Denied) as e:
            denied = isinstance(e, policy.Denied)
            reason = "moved_out_of_scope" if isinstance(e, OutOfScope) else "denied" if denied else e.reason
            status = verdict.STATUS_BLOCKED if denied else e.result_status
            failed.append({"url": url, "attempts": [["urllib", str(e)]] if denied else [list(a) for a in e.attempts], "status": status, "reason": reason})
            if url == start:
                first_error = e
            code = getattr(walk.refusal, "http_status", None)
            answered = walk.got.status if walk.got else None
            if code == 429 or answered == 429:
                stop = "rate_limited"
                break
            # 없는 쪽(404)과 지원하지 않는 형식은 사이트가 답한 것이라 이어진 실패로 세지 않는다
            if not isinstance(e, OutOfScope) and (status == verdict.STATUS_BLOCKED or answered is None or answered >= 500):
                trouble += 1
                if trouble >= TROUBLE_IN_A_ROW:
                    stop = "repeated_refusals"
                    break
            else:
                trouble = 0
            if status == verdict.STATUS_BLOCKED or answered != 200:
                continue
        else:
            trouble = 0
            here, final = scope.key(url), scope.key(out["final_url"])
            chars, mark = len(out["markdown"]), content_fingerprint(out["markdown"])
            same = ((read_as[final], "same-address") if final in read_as else (prints[mark], "same-body") if mark in prints else None)
            read_as.setdefault(here, url)
            read_as.setdefault(final, url)
            cut = cut or out["truncated"]
            if same:
                dupes.append({"url": url, "same_as": same[0], "reason": same[1]})
            else:
                if mark:
                    prints[mark] = url
                page = {"url": url, "title": out["title"], "chars": chars, "stored": None, "short": chars < SHORT_CHARS, "depth": depth,
                        "result_status": out["result_status"], "status_line": out["status_line"]}
                if final != here:
                    page["final_url"] = out["final_url"]
                if page["short"]:
                    page["note"] = "짧음"
                if store:
                    page["stored"] = _save(store, start, url, out)["md_path"]
                pages.append(page)

        got = walk.got
        if not (got.content_type or "text/html").lower().startswith(("text/html", "application/xhtml+xml")):
            continue
        for link in links_of(got.body, got.content_type, got.final_url):
            nxt = scope.clean(link)
            if nxt is None:  # mailto·javascript 따위
                continue
            key = scope.key(nxt)
            if key in seen:
                continue
            if len(seen) >= MAX_FOUND:
                overflow = True
                break
            seen.add(key)
            if why := scope.refuse(nxt) or traps.refuse(nxt):
                skip(why, nxt)
            elif depth >= limits["max_depth"]:
                too_deep += 1
            else:
                queue.append((nxt, depth + 1))

    waiting = sum(scope.key(u) not in read_as for u, _ in queue)
    remaining = waiting + too_deep
    complete = not (stop or remaining or failed or cut or overflow)
    out = {"ok": bool(pages), "start": start, "result_status": verdict.results_status(len(pages)) if complete else verdict.STATUS_PARTIAL,
           "pages": pages, "short_pages": sum(p["short"] for p in pages), "failed": failed, "duplicates": dupes, "fetches": fetches,
           "remaining": remaining, "remaining_too_deep": too_deep, "remaining_at_least": overflow, "complete": complete,
           "stopped": stop, "stop_reason": STOPS.get(stop), "skipped": [{"reason": k, "count": n, "url": u} for k, (n, u) in sorted(skipped.items())],
           "limits": limits, "received_bytes": walk.received, "seconds": round(_now() - began, 1),
           "robots_crawl_delay": robots.crawl_delay(start)}
    if not pages:
        status = getattr(first_error, "result_status", verdict.STATUS_BLOCKED if first_error else verdict.STATUS_TOOL_ERROR)
        reason = failed[0]["reason"] if failed else stop or "no_pages"
        out |= {"result_status": status, "error": reason, "stopped": stop or "start_failed", "stop_reason": STOPS[stop or "start_failed"],
                "message": f"한 쪽도 받지 못함: {first_error or STOPS.get(stop)}"}
    out["summary"] = _summary(out)
    return out


def _summary(out: dict) -> str:
    if out["complete"]:
        return f"{len(out['pages'])}쪽. 규칙 안에서 찾은 주소를 모두 봄"
    bits = [f"{len(out['pages'])}쪽"]
    if out["stop_reason"]:
        bits.append(out["stop_reason"])
    if out["remaining"]:
        bits.append(f"열지 않은 주소 {out['remaining']}개{' 이상' if out['remaining_at_least'] else ''} 남음")
    if out["failed"]:
        bits.append(f"실패 {len(out['failed'])}개")
    return "다 보지 못함: " + ", ".join(bits)


def _save(store, start: str, url: str, out: dict) -> dict:
    kept = ("final_url", "status", "result_status", "reason", "compared", "truncated", "paragraph_check", "status_line", "notice", "partial_notice")
    return store.save(kind="crawl", source=url, engine=f"{out['engine']}+{out['extractor']}", status=out["result_status"], text=out["markdown"],
                      title=out["title"], meta={"crawl_url": start} | {k: out[k] for k in kept if k in out})
