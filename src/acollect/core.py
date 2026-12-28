"""핵심 동작: 페이지 읽기(read)와 검색(find) 두 경로 + 자료 공급자(data.py).

- 브라우저·영상 제외. 피드는 feeds.py, 사이트 훑기는 crawl.py가 쪽마다 이 read를 부른다.
- 나가는 연결은 IP 고정 직접 수집(curl_cffi·urllib·elsevier_api·oa_doi)과 로컬 고정 SearXNG뿐.
- 원시 응답은 저장·반환하지 않는다.
- 명시적 차단(RefusedStop·STATUS_BLOCKED)이 하나라도 나오면 앞선 일부 본문이 있어도 최종 상태는 「차단」이며,
  앞선 본문은 별도 칸(partial_preview)으로만 노출한다.
- 검색은 결과 0건+업스트림 실패→「도구 오류」, 진짜 0건→「결과 없음」, 일부 결과+업스트림 실패→「일부」+실패 공급원 표시.
"""
from __future__ import annotations

import dataclasses
import json
import re

from . import adapters, netguard, policy, robots, verdict
from .adapters import Blocked, NotApplicable, RefusedStop, Unavailable
from .config import Config
from .store import Store

adapters.load_builtin()


class AllEnginesFailed(Exception):
    def __init__(self, url, attempts, status: str = verdict.STATUS_TOOL_ERROR,
                 reason: str = "failed", partial_preview: dict | None = None,
                 wall_preview: dict | None = None, hint: str | None = None):
        clean_url = netguard.sanitize_url(url) if str(url).startswith(("http://", "https://")) else netguard.sanitize_text(str(url))
        clean_attempts = [(e, netguard.sanitize_text(str(m))) for e, m in attempts]
        super().__init__(
            f"수집 실패({status}): {clean_url} — " + "; ".join(f"{e}: {m}" for e, m in clean_attempts)
        )
        self.attempts = clean_attempts
        self.result_status = status
        self.status = status
        self.reason = reason
        self.partial_preview = partial_preview  # 벽에 막히기 전에 다른 응답에서 얻은 일부 본문
        self.wall_preview = wall_preview  # 로그인 벽을 보인 바로 그 페이지의 공개 제목과 첫 문장
        self.hint = hint


class UnsupportedContentType(Exception):
    """허용 형식(HTML·일반 글·PDF) 밖의 응답 형식일 때."""


def _fetch_one(cfg: Config, name: str, url: str):
    """표준 인자로 한 번만 부른다. 인자를 줄여 다시 부르지 않는다."""
    return adapters.get("fetch", name)(url, cfg.timeout, cfg.max_bytes, deny_hosts=cfg.deny_hosts)


def _try_engines(cfg: Config, url: str, page_fetch=None):
    """엔진 순서대로 가져오기. RefusedStop이나 policy.Denied는 즉시 중단한다. page_fetch를 주면 그것 하나로만 받는다(훑기)."""
    attempts = []
    for name in cfg.fetch_engines if page_fetch is None else ["urllib"]:
        try:
            yield _fetch_one(cfg, name, url) if page_fetch is None else page_fetch(url), attempts
            continue
        except (policy.Denied, policy.TimeUp):
            raise
        except RefusedStop as e:
            attempts.append((name, f"거절({netguard.sanitize_text(str(e))})"))
            raise AllEnginesFailed(
                url, attempts, status=e.result_status, reason=e.reason, hint=e.hint,
            ) from None
        except NotApplicable:
            continue
        except Unavailable as e:
            attempts.append((name, f"없음({netguard.sanitize_text(str(e))})"))
        except Blocked as e:
            attempts.append((name, f"막힘({netguard.sanitize_text(str(e))})"))
        except Exception as e:
            attempts.append((name, f"오류({type(e).__name__}: {netguard.sanitize_text(str(e))[:120]})"))
    raise AllEnginesFailed(url, attempts, status=verdict.STATUS_TOOL_ERROR, reason="all_engines_failed")


def _extract(cfg: Config, res: adapters.FetchResult) -> tuple[dict, str]:
    """변환 부품을 순서대로. HTML·일반 글·PDF·GET application/json을 허용하고 나머지는 지원 안 함으로 거부."""
    ct_base = (res.content_type or "").split(";", 1)[0].strip().lower()
    if ct_base == "text/plain":
        from .adapters.extractors import _decode
        return {"title": "", "markdown": _decode(res.body, res.content_type).strip()}, "plain"
    if ct_base == "application/json":
        from .adapters.extractors import _decode
        raw_json = _decode(res.body, res.content_type).lstrip("\ufeff").strip()
        return {"title": "", "markdown": netguard.sanitize_json_text(raw_json)}, "json"
    if ct_base == "application/pdf":
        return adapters.get("extract", "pdftotext")(res.body, res.final_url, res.content_type), "pdftotext"
    if ct_base and ct_base not in ("text/html", "application/xhtml+xml"):
        raise UnsupportedContentType(f"지원 안 함: {ct_base}")
    if not ct_base and b"\x00" in (res.body or b"")[:1024]:
        raise UnsupportedContentType("지원 안 함: binary")

    has_table = b"<table" in (res.body or b"").lower() or b'role="table"' in (res.body or b"").lower()
    best, last = None, None
    for name in cfg.extract_engines:
        try:
            doc = adapters.get("extract", name)(res.body, res.final_url, res.content_type)
        except Unavailable as e:
            last = e
            continue
        if best is None or len(doc["markdown"]) > len(best[0]["markdown"]):
            if best and not doc.get("title"):
                doc["title"] = best[0].get("title", "")
            best = (doc, name)
        if len(doc["markdown"]) >= cfg.min_chars and not (has_table and name == "trafilatura"):
            return doc, name
    if best:
        return best
    raise Unavailable(f"글 변환 부품이 모두 실패: {last}")


_LINK_ONLY_LINE_RE = re.compile(r"^\s*(?:\[[^\]]*\]\([^)]*\)\s*)+$")
_WALL_LINE_CUES = (
    "premium only", "sign-in", "sign in", "log in", "login", "subscribe", "upgrade",
    "member login", "create an account", "로그인", "구독",
)


_SENTENCE_END_RE = re.compile(r"\.{3}|…|[.!?。](?=\s|$)")
_ABBREVIATION_RE = re.compile(
    r"(?:^|[\s(\"'])(?:Dr|Mr|Mrs|Ms|Prof|Rev|Gen|Sen|Rep|Gov|St|Jr|Sr|No|Fig|vs|e\.g|i\.e|(?:[A-Za-z]\.)*[A-Z])\.$")


_COMPANY_TAIL_RE = re.compile(r"\b(?:Inc|Corp|Co|Ltd|Bros|etc|al|approx)\.$")


def _first_sentence(plain: str) -> str:
    """첫 문장까지만. 「Dr.」, 「U.S.」, 이름 머리글자의 점과, 「Inc.」 뒤에 소문자 낱말이 이어지는 점은 문장 끝으로 보지 않는다."""
    for m in _SENTENCE_END_RE.finditer(plain):
        rest = plain[m.end():].lstrip()
        head = plain[:m.end()]
        if m.group(0) == "." and rest and (
            _ABBREVIATION_RE.search(head) or (_COMPANY_TAIL_RE.search(head) and rest.split()[0].islower())
        ):
            continue
        return plain[:m.end()].strip()
    return plain


def _extract_public_lead(title: str, markdown: str) -> tuple[str, str]:
    """로그인 벽 페이지가 공개로 내려준 제목과 첫 문장만 추린다. 벽 안내 문구는 제외한다."""
    clean_title = re.sub(r"\s+", " ", (title or "")).strip()
    lead = ""
    for raw_line in (markdown or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if line.startswith("#"):
            if not clean_title:
                clean_title = line.lstrip("#").strip()
            continue
        if _LINK_ONLY_LINE_RE.match(line):
            continue
        plain = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line).strip(" *_`>")
        if not plain or (clean_title and plain.lower() == clean_title.lower()):
            continue
        low = plain.lower()
        if any(cue in low for cue in _WALL_LINE_CUES):
            continue
        if len(plain) < 15:
            continue
        lead = _first_sentence(plain)
        if len(lead) > 300:
            lead = lead[:300].rstrip()
        break
    return clean_title, lead


def _elsevier_key_echoed(res: adapters.FetchResult, doc: dict) -> bool:
    if res.engine != "elsevier_api":
        return False
    from .adapters import elsevier
    key = elsevier._key()
    return netguard.contains_secret(key, doc.get("markdown"), doc.get("appendix"), doc.get("title"))


# ── 읽기 ────────────────────────────────────────────────────────────
def read(cfg: Config, url: str, store: Store | None = None, *, page_fetch=None) -> dict:
    netguard.check_and_pin_url(url, cfg.deny_hosts)
    clean_req_url = netguard.sanitize_url(url)
    best_fail = None
    best_complete = None
    best_fallback = None
    short: list[tuple[str, str]] = []
    attempts: list[tuple[str, str]] = []
    stop_verdict = None
    explicit_blocked = None
    blocked_page = None  # explicit_blocked를 확인한 바로 그 응답

    gen = _try_engines(cfg, url) if page_fetch is None else _try_engines(cfg, url, page_fetch)
    try:
        for res, attempts in gen:
            try:
                doc, extractor = _extract(cfg, res)
            except UnsupportedContentType as exc:
                short.append((res.engine, netguard.sanitize_text(str(exc))))
                stop_verdict = verdict.Verdict(verdict.STATUS_TOOL_ERROR, "unsupported_content_type", stop_retrying=True)
                break
            except Exception as exc:
                short.append((res.engine, f"변환실패({netguard.sanitize_text(str(exc))[:120]})"))
                continue
            if _elsevier_key_echoed(res, doc):
                short.append((res.engine, "키 되돌아옴 감지로 결과 폐기"))
                stop_verdict = verdict.Verdict(verdict.STATUS_TOOL_ERROR, "secret_echo_discarded", stop_retrying=True)
                break
            md = doc["markdown"]
            n = len(verdict.visible_text(md))
            v = verdict.classify(
                markdown=md,
                raw_body=res.body,
                http_status=res.status,
                url=res.final_url,
                content_type=res.content_type,
                min_chars=cfg.min_chars,
                truncated=res.truncated,
                appendix=doc.get("appendix", ""),
            )
            if v.status not in verdict.FAILURE_STATUSES:
                v = verdict.with_notice(v, res.notice)
            if v.status in verdict.FAILURE_STATUSES:
                short.append((res.engine, f"{v.status}({v.reason}, {n}자)"))
                if best_fail is None or n > len(best_fail[1]["markdown"]):
                    best_fail = (res, doc, extractor, v)
                if v.status == verdict.STATUS_BLOCKED:
                    explicit_blocked = v
                    blocked_page = (res, doc, extractor)
                if v.stop_retrying:
                    stop_verdict = v
                    break
                continue
            if v.status == verdict.STATUS_RECEIVED:  # 본문으로 볼 만한 글을 받았다. 더 써 보지 않는다. 밖으로 나갈 말은 아래의 마지막 견줌이 정한다
                best_complete = (res, doc, extractor, v)
                break
            if res.final_partial and v.status == verdict.STATUS_PARTIAL:
                best_fallback = (res, doc, extractor, v)
                break
            rank_new = (1 if v.status == verdict.STATUS_UNVERIFIED else 0, n)
            rank_old = (
                (1 if best_fallback[3].status == verdict.STATUS_UNVERIFIED else 0,
                 len(verdict.visible_text(best_fallback[1]["markdown"])))
                if best_fallback else (-1, -1)
            )
            if best_fallback is None or rank_new > rank_old:
                best_fallback = (res, doc, extractor, v)
            short.append((res.engine, f"{v.status}({v.reason}, {n}자)"))
    except AllEnginesFailed as e:
        attempts = e.attempts
        if e.result_status == verdict.STATUS_BLOCKED:
            explicit_blocked = verdict.Verdict(verdict.STATUS_BLOCKED, e.reason, hint=e.hint, stop_retrying=True)
            blocked_page = None
            stop_verdict = explicit_blocked
        elif e.result_status == verdict.STATUS_TOOL_ERROR and e.reason == "refused":
            stop_verdict = verdict.Verdict(verdict.STATUS_TOOL_ERROR, "secret_echo_discarded", stop_retrying=True)

    # 핵심 규칙: 명시적 차단이 하나라도 발생했으면 앞선 일부 본문이 있어도 최종은 「차단」.
    # 앞선 일부 본문은 partial_preview 별도 칸으로만 노출한다.
    if explicit_blocked is not None and best_complete is None:
        all_att = [(e, netguard.sanitize_text(str(m))) for e, m in list(attempts) + short]
        partial_preview = wall_preview = None
        if best_fallback is not None:
            fb_res, fb_doc, fb_ext, fb_v = best_fallback
            partial_preview = netguard.sanitize_payload({
                "engine": fb_res.engine,
                "extractor": fb_ext,
                "reason": fb_v.reason,
                "title": fb_doc.get("title", ""),
                "markdown": verdict.with_appendix(fb_doc.get("markdown", ""), fb_doc.get("appendix", "")),
                "notice": fb_v.notice or "",
            }, preserve_keys=frozenset({"markdown"}))
        if explicit_blocked.reason == "login_wall" and blocked_page is not None:
            bf_res, bf_doc, bf_ext = blocked_page
            lead_doc, lead_ext = bf_doc, bf_ext
            if bf_ext != "trafilatura" and bf_res.body:
                try:
                    lead_doc = adapters.get("extract", "trafilatura")(
                        bf_res.body, bf_res.final_url, bf_res.content_type
                    )
                    lead_ext = "trafilatura"
                except Exception:
                    pass
            lead_title, lead_sentence = _extract_public_lead(
                lead_doc.get("title", "") or bf_doc.get("title", ""),
                lead_doc.get("markdown", ""),
            )
            if lead_title or lead_sentence:
                wall_preview = netguard.sanitize_payload({
                    "engine": bf_res.engine,
                    "extractor": lead_ext,
                    "reason": "login_wall_public_lead",
                    "title": lead_title,
                    "first_sentence": lead_sentence,
                }, preserve_keys=frozenset())
        block_hint = explicit_blocked.hint or robots.local_hint_for(url)
        if store:
            meta = {"attempts": all_att, "reason": explicit_blocked.reason, "result_status": verdict.STATUS_BLOCKED}
            if partial_preview:
                meta["partial_preview"] = partial_preview
            if wall_preview:
                meta["wall_preview"] = wall_preview
            if block_hint:
                meta["hint"] = block_hint
            store.save(
                kind="read",
                source=clean_req_url,
                engine="-",
                status=verdict.STATUS_BLOCKED,
                text="",
                title=(wall_preview or partial_preview or {}).get("title", ""),
                meta=meta,
            )
        raise AllEnginesFailed(
            clean_req_url, all_att, status=verdict.STATUS_BLOCKED,
            reason=explicit_blocked.reason, partial_preview=partial_preview,
            wall_preview=wall_preview, hint=block_hint,
        ) from None

    winner = best_complete or best_fallback
    if winner is None:
        all_att = [(e, netguard.sanitize_text(str(m))) for e, m in list(attempts) + short]
        if stop_verdict is not None:
            fail_status, fail_reason = stop_verdict.status, stop_verdict.reason
        elif best_fail is not None:
            fail_status, fail_reason = best_fail[3].status, best_fail[3].reason
        elif any("막힘(" in msg or "거절(" in msg for _, msg in all_att):
            fail_status, fail_reason = verdict.STATUS_BLOCKED, "blocked"
        else:
            fail_status, fail_reason = verdict.STATUS_TOOL_ERROR, "all_engines_failed"
        if store:
            store.save(
                kind="read",
                source=clean_req_url,
                engine="-",
                status=fail_status,
                text="",
                title="",
                meta={"attempts": all_att, "reason": fail_reason, "result_status": fail_status},
            )
        raise AllEnginesFailed(clean_req_url, all_att, status=fail_status, reason=fail_reason) from None

    res, doc, extractor, v = winner
    tried = [
        (e, netguard.sanitize_text(str(m)))
        for e, m in list(attempts) + short
        if e != res.engine or not (m.startswith(verdict.STATUS_PARTIAL) or m.startswith(verdict.STATUS_UNVERIFIED))
    ]
    # 판정은 끝났다. 여기서 비로소 본문과 덧붙인 글을 잇는다
    appendix = doc.get("appendix", "")
    full_text = verdict.with_appendix(doc["markdown"], appendix)
    # 도구가 넣은 글자가 마지막에 합친 글에 넣은 순서대로 그대로 보이는지 한 번 견준다. 어긋나면 말없이 내보내지 않는다
    inserted = [*getattr(res, "inserted", ()), *(doc.get("inserted") or ())]
    changed = verdict.inserted_lost(full_text, inserted)
    if changed:
        note = f"{verdict.INSERTED_CHANGED_NOTICE}: {changed}곳"
        if v.status in (verdict.STATUS_RECEIVED, verdict.STATUS_UNVERIFIED):
            v = dataclasses.replace(v, status=verdict.STATUS_DIFF, reason="inserted_text_changed")
        v = verdict.with_notice(v, note)
    # 밖으로 나갈 말은 이 견줌 하나가 정한다: 내보낼 글 전체를 화면 글로 바꿔 받은 원본 화면 글과 순서대로 견준다.
    # 다른 글자가 있으면 「다른 곳 찾음」, 끝까지 보고 없으면 「확인된 차이 없음」, 견주지 못했으면 「미확인」이다
    source = [*getattr(res, "source", ()), *(doc.get("source") or ())]
    whole = bool(getattr(res, "source_whole", False) or doc.get("whole")) and not res.truncated
    v, gap = verdict.judge_shown(v, full_text, source, inserted, whole, expected="source" in doc)
    out = {
        "ok": True,
        "url": clean_req_url,
        "final_url": netguard.sanitize_url(res.final_url),
        "status": res.status,
        "result_status": v.status,
        "reason": v.reason,
        "compared": verdict.compare_word(v),  # difference | no_difference | not_compared | not_applicable
        "engine": res.engine,
        "extractor": extractor,
        "truncated": bool(res.truncated),
        "attempts": tried,
        "title": doc["title"],
        "markdown": full_text,
    }
    if v.status == verdict.STATUS_PARTIAL:
        out["partial"] = True
        out["partial_notice"] = v.notice or "일부만 읽음 가능"
        out["partial_reason"] = v.reason
    elif v.status == verdict.STATUS_UNVERIFIED:
        out["unverified"] = True
        out["notice"] = v.notice or "본문 완전성 미확인"
    elif v.status == verdict.STATUS_DIFF:
        out["difference"] = True
        out["notice"] = v.notice or verdict.SHOWN_CHANGED_NOTICE
    elif v.notice:
        out["notice"] = v.notice
    if v.hint:
        out["hint"] = v.hint
    # 받은 화면의 문단 가운데 내보낸 글에 없는 것의 수. 상태 말을 바꾸지 않고, 상태 말과 같은 줄에 범위와 수를 함께 낸다.
    # 셀 수 없으면 0이 아니라 미확인이다(counted False). 견줌과 같은 원본 줄(source)로 센다
    check = verdict.paragraph_check(full_text, doc.get("in_body"), source)
    out["paragraph_check"] = check
    out["status_line"] = verdict.status_line(v.status, check)
    prov = {k: v_h for k, v_h in (res.headers or {}).items() if k.startswith("oa_")}
    if prov:
        out["provenance"] = prov
    # 단일 나오는 길: 응답 전체를 sanitize_payload로 정제(공개 본문 markdown만 원문 유지)
    out = netguard.sanitize_payload(out, preserve_keys=frozenset({"markdown"}))
    if store:
        meta = {
            "final_url": out["final_url"],
            "http_status": res.status,
            "result_status": v.status,
            "reason": v.reason,
            "compared": out["compared"],
            "truncated": bool(res.truncated),
            "attempts": out["attempts"],
        }
        meta["inserted_checked"] = len(inserted)
        meta["inserted_changed"] = changed  # 분석기가 없어 보지 못했으면 None
        meta["shown_checked"] = len(source)  # 견준 원본 화면의 줄 수. 0이면 견줄 원본이 없는 길이다(PDF, JSON, 공개 API의 서지)
        meta["shown_differs"] = None if gap is None else {"letters": gap.letters, "lines": gap.lines, "unchecked": gap.unchecked}
        meta["paragraph_check"] = check  # 셀 수 없었으면 counted False이고 수는 None이다
        meta["status_line"] = out["status_line"]
        if appendix:
            meta["appendix_start"] = len(full_text) - len(appendix)
            meta["appendix_chars"] = len(appendix)
        if "provenance" in out:
            meta["provenance"] = out["provenance"]
        if "hint" in out:
            meta["hint"] = out["hint"]
        if "notice" in out:
            meta["notice"] = out["notice"]
        if "partial_notice" in out:
            meta["partial_notice"] = out["partial_notice"]
        out["stored"] = store.save(
            kind="read",
            source=clean_req_url,
            engine=f"{res.engine}+{extractor}",
            status=v.status,
            text=out["markdown"],
            title=out["title"],
            meta=meta,
        )
    return out


# ── 찾기 ────────────────────────────────────────────────────────────
def _search_once(cfg: Config, query: str, limit: int, **kw) -> tuple[list[dict], list[list[str]], int, str]:
    """표준 인자로 한 번만 부른다. 인자를 줄여 다시 부르지 않는다."""
    from .adapters.searchers import MalformedOriginError
    last = None
    for name in cfg.search_engines:
        fn = adapters.get("search", name)
        try:
            raw = fn(query, base_url=cfg.searxng_url, limit=limit, timeout=cfg.timeout,
                     min_interval=cfg.search_min_interval, max_bytes=cfg.max_bytes,
                     deny_hosts=cfg.deny_hosts, **kw)
            if isinstance(raw, dict):
                return (
                    list(raw.get("results") or []),
                    list(raw.get("unresponsive_engines") or []),
                    int(raw.get("dropped_invalid_urls") or 0),
                    name,
                )
            return list(raw or []), [], 0, name
        except (policy.Denied, RefusedStop, MalformedOriginError):
            raise
        except Unavailable as e:
            last = e
    raise Unavailable(f"검색 부품이 모두 실패: {last}")


_SITE = re.compile(r"(?:^|\s)site:(\S+)", re.I)


def _relaxations(query: str):
    """결과 0건일 때 차례로 넓혀 보는 질의(이름, 질의, 남길 호스트)."""
    unq = re.sub(r'"', "", query).strip()
    if unq != query:
        yield "따옴표 뺌", unq, None
    m = _SITE.search(unq)
    if m:
        host = m.group(1).lower().strip("/")
        if "://" in host:
            p_host = netguard.parse_http_url(host)
            host = p_host.host if p_host else host
        word = host.removeprefix("www.").split(".")[0]
        base = _SITE.sub(" ", unq).strip()
        yield f"site:→낱말 {word}, {host}만 남김", f"{base} {word}", host


def _on_host(url: str, host: str) -> bool:
    p = netguard.parse_http_url(url)
    h = p.host if p else ""
    host = host.removeprefix("www.")
    return h == host or h.endswith("." + host)


def _normalize_search_query(query: str) -> str:
    """괄호 없는 OR은 Yahoo·Yandex에서 질의 전체를 갈라놓는다. OR 낱말만 빼고, 찾는 말은 하나도 버리지 않는다.
    따옴표·괄호·site: 같은 연산자가 있으면 뜻이 달라질 수 있어 그대로 둔다."""
    q = query or ""
    tokens = q.split()
    if "OR" not in tokens or any(c in q for c in '"():“”') or any(t[0] == "-" for t in tokens):
        return q
    if q.isascii() and tokens.count("OR") == 1 and len(tokens) <= 5:
        return q  # "Portland OR weather"처럼 낱말일 수 있다
    return " ".join(t for t in tokens if t != "OR") or q


def _rerank_search_results(query: str, results: list[dict]) -> list[dict]:
    clean_q = _SITE.sub(" ", re.sub(r'"', " ", query or "")).strip().lower()
    terms = [t for t in re.split(r"\s+", clean_q) if len(t) >= 2 and t not in ("or", "and")]
    if not terms or len(results) <= 1:
        return results
    sub_terms = list(terms)
    for t in terms:
        m = re.search(r"(\d{1,2}月\d{1,2}日)", t)
        if m and m.group(1) not in sub_terms:
            sub_terms.append(m.group(1))
    scored = []
    for idx, r in enumerate(results):
        title = (r.get("title") or "").lower()
        snip = (r.get("snippet") or "").lower()
        url = (r.get("url") or "").lower()
        title_hits = sum(1 for t in sub_terms if t in title)
        snip_hits = sum(1 for t in sub_terms if t in snip)
        score = -idx * 1.0 + title_hits * 0.6
        if "/search?" in url or "search.yahoo." in url or "google.com/search" in url:
            score -= 20.0
        elif title_hits == 0 and snip_hits == 0:
            score -= 5.0
        parsed_u = netguard.parse_http_url(r.get("url") or "")
        if len(terms) >= 3 and parsed_u is not None and parsed_u.path in ("", "/") and not parsed_u.query:
            score -= 3.0
        scored.append((score, -idx, r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [r for _, _, r in scored]


def find(cfg: Config, query: str, limit: int = 10, store: Store | None = None, **kw) -> dict:
    from .adapters.searchers import MalformedOriginError
    fetch_lim = min(max(limit * 3, 15), 30)
    search_q = _normalize_search_query(query)
    try:
        results, unresponsive, dropped_invalid, name = _search_once(cfg, search_q, fetch_lim, **kw)
    except MalformedOriginError as e:
        out = netguard.sanitize_payload({
            "ok": False,
            "query": query,
            "engine": "searxng",
            "result_status": verdict.STATUS_ORIGIN_ERROR,
            "reason": "malformed_origin_response",
            "error": str(e),
            "results": [],
        }, preserve_keys=frozenset())
        if store:
            store.save(kind="find", source=f"search:{query}", engine="searxng", status=verdict.STATUS_ORIGIN_ERROR,
                       text="", title=query, meta={"reason": "malformed_origin_response", "error": out["error"]})
        return out
    except RefusedStop as e:
        if store:
            store.save(kind="find", source=f"search:{query}", engine="searxng", status=verdict.STATUS_BLOCKED,
                       text="", title=query, meta={"error": netguard.sanitize_text(str(e))})
        raise AllEnginesFailed(f"search:{query}", [("searxng", str(e))], status=verdict.STATUS_BLOCKED, reason="search_refused") from None

    results = [r for r in results if not _denied(cfg, r.get("url", ""))]
    results = _rerank_search_results(query, results)[:limit]
    relaxed = None

    # 업스트림 막힘(unresponsive_engines)으로 0건이 된 경우 다시 두드리지 않는다!
    if not results and not unresponsive:
        for label, q2, host in _relaxations(query):
            try:
                more, more_unresp, more_dropped, name = _search_once(cfg, q2, limit * 3 if host else limit, **kw)
            except MalformedOriginError as e:
                out = netguard.sanitize_payload({
                    "ok": False,
                    "query": query,
                    "engine": "searxng",
                    "result_status": verdict.STATUS_ORIGIN_ERROR,
                    "reason": "malformed_origin_response",
                    "error": str(e),
                    "results": [],
                }, preserve_keys=frozenset())
                if store:
                    store.save(kind="find", source=f"search:{query}", engine="searxng", status=verdict.STATUS_ORIGIN_ERROR,
                               text="", title=query, meta={"reason": "malformed_origin_response", "error": out["error"]})
                return out
            except RefusedStop as e:
                if store:
                    store.save(kind="find", source=f"search:{query}", engine="searxng", status=verdict.STATUS_BLOCKED,
                               text="", title=query, meta={"error": netguard.sanitize_text(str(e))})
                raise AllEnginesFailed(f"search:{query}", [("searxng", str(e))], status=verdict.STATUS_BLOCKED, reason="search_refused") from None
            dropped_invalid += more_dropped
            if more_unresp:
                unresponsive = more_unresp
            more = [r for r in more if not _denied(cfg, r.get("url", ""))]
            if host:
                more = [r for r in more if _on_host(r.get("url", ""), host)]
            if more:
                results, relaxed = _rerank_search_results(q2, more)[:limit], {"how": label, "query": q2}
                break
            if unresponsive:
                break

    if not results and unresponsive:
        status = verdict.STATUS_TOOL_ERROR
        ok = False
        reason = "upstream_unresponsive"
    elif not results:
        status = verdict.STATUS_EMPTY
        ok = True
        reason = "no_results"
    elif unresponsive:
        status = verdict.STATUS_PARTIAL
        ok = True
        reason = "partial_upstream_unresponsive"
    else:
        status = verdict.results_status(len(results))  # 견줄 원본 화면이 없는 종류다. 대조의 말을 쓰지 않는다
        ok = True
        reason = "ok"

    out = {
        "ok": ok,
        "query": query,
        "query_sent": search_q,
        "engine": name,
        "result_status": status,
        "reason": reason,
        "results": results,
    }
    if dropped_invalid:
        out["dropped_invalid_urls"] = dropped_invalid
    if unresponsive:
        out["unresponsive_engines"] = unresponsive
    if relaxed:
        out["relaxed"] = relaxed
    out = netguard.sanitize_payload(out, preserve_keys=frozenset())
    if store:
        meta = {"reason": reason, "unresponsive_engines": out.get("unresponsive_engines", [])}
        if dropped_invalid:
            meta["dropped_invalid_urls"] = dropped_invalid
        store.save(
            kind="find",
            source=f"search:{query}",
            engine=name,
            status=status,
            text=out["results"],
            title=out["query"],
            meta=meta,
        )
    return out


def _denied(cfg, url):
    try:
        policy.check_url(url, cfg.deny_hosts)
        return False
    except policy.Denied:
        return True
