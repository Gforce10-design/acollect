"""MCP 서버와 CLI의 공통 실행 입구. 로컬 stdio만 — 최종 단일 출구에서 sanitize_payload 강제."""
from __future__ import annotations

import json

from . import config, core, crawl, data, feeds, netguard, policy, verdict
from .adapters import RefusedStop, Unavailable
from .providers import _gate
from .providers._http import answered
from .store import Store

TOOLS = {
    "read_page": "페이지 하나를 글(마크다운)로. IP 고정 직접 수집, TLS 검증 항상 유지, 원시 응답 비보관.",
    "find_web": "고정 로컬 SearXNG 검색(리다이렉트 금지, 업스트림 실패 시 도구 오류·일부 구분).",
    "crawl_site": "사이트 훑기: 시작 주소와 같은 호스트의 링크를 따라가며 쪽마다 읽어 보관한다. 결과는 쪽 목록(제목·글자 수·보관 위치)이고 본문은 보관 파일에 있다. "
                  "path_prefix로 경로를 좁힌다. 요청 사이를 1초 넘게 띄우므로 20쪽에 1분쯤 걸린다. complete가 false면 remaining과 stop_reason을 본다.",
    "data_discover": "자료 공급자 목록·고르기: 논문·회사·금융·뉴스·SNS·영상 정보. category는 research, companies, finance, news, social, video.",
    "data_inspect": "공급자 입출력 계약 미리 보기.",
    "data_run": "공급자 실행(무료만, 유료·로그인은 거부). 원천이 거절하면 차단과 까닭을 낸다.",
    "store_search": "보관 자료 낱말 검색(상태 포함).",
    "feed_watch": "통합 피드: 연준·SEC·ECB·BLS 보도자료와 로이터·블룸버그·야후 공식 Bluesky의 최근 글. "
                  "sources는 all, primary, wire 또는 쉼표 목록, window는 30m, 1h, 7d 꼴. "
                  "new는 아직 알리지 않은 글이고, 부르면 알린 것으로 적힌다.",
}


def _req_str(args: dict, key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise TypeError(f"인자 {key}는 비어 있지 않은 문자열이어야 합니다")
    return val


def _opt_str(args: dict, key: str, default: str | None = "") -> str | None:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, str):
        raise TypeError(f"인자 {key}는 문자열이어야 합니다")
    return val


def _opt_int(args: dict, key: str, default: int, *, min_val: int = 1, max_val: int = 200) -> int:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"인자 {key}는 정수여야 합니다")
    if val < min_val or val > max_val:
        raise ValueError(f"인자 {key} 범위 초과({min_val}..{max_val}): {val}")
    return val


def _opt_bool(args: dict, key: str) -> bool:
    val = args.get(key, False)
    if not isinstance(val, bool):
        raise TypeError(f"인자 {key}는 true 또는 false여야 합니다")
    return val


def _reject_unknown(args: dict, allowed: set[str]) -> None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        raise TypeError(f"허용되지 않는 인자: {extra}")


def call(name: str, args: dict, cfg=None, *, use_store: bool = True) -> dict:
    if not isinstance(args, dict):
        out = {"ok": False, "result_status": verdict.STATUS_TOOL_ERROR, "error": "invalid_args",
               "message": "args는 객체(dict)여야 합니다"}
        return netguard.sanitize_payload(out, preserve_keys=frozenset({"markdown"}))
    cfg = cfg or config.load()
    need_store = use_store or name == "store_search"
    store = Store(cfg.store_root) if need_store else None
    try:
        if name == "read_page":
            _reject_unknown(args, {"url"})
            out = core.read(cfg, _req_str(args, "url"), store)
        elif name == "find_web":
            _reject_unknown(args, {"query", "limit", "categories"})
            cats = _opt_str(args, "categories", "general") or "general"
            out = core.find(cfg, _req_str(args, "query"), _opt_int(args, "limit", 10, max_val=50), store, categories=cats)
        elif name == "crawl_site":
            _reject_unknown(args, {"url", "max_pages", "path_prefix", "max_depth", "max_seconds"})
            most = 1_000_000  # 설정의 최대는 crawl이 정한다
            out = crawl.crawl(cfg, _req_str(args, "url"), _opt_int(args, "max_pages", 20, max_val=most), _opt_str(args, "path_prefix", None), store,
                              max_depth=_opt_int(args, "max_depth", 5, max_val=most), max_seconds=_opt_int(args, "max_seconds", 180, max_val=most))
        elif name == "data_discover":
            _reject_unknown(args, {"query", "category"})
            out = {"providers": data.discover(_opt_str(args, "query", "") or "", _opt_str(args, "category", None))}
        elif name == "data_inspect":
            _reject_unknown(args, {"provider"})
            out = data.inspect(_req_str(args, "provider"))
        elif name == "data_run":
            _reject_unknown(args, {"provider", "options"})
            opts = args.get("options", {})
            if not isinstance(opts, dict):
                raise TypeError("인자 options는 객체(dict)여야 합니다")
            with _gate.using(cfg):
                out = data.run(_req_str(args, "provider"), opts)
        elif name == "feed_watch":
            _reject_unknown(args, {"query", "window", "sources", "new_only"})
            out = feeds.watch(cfg, store, query=_opt_str(args, "query", ""), window=_opt_str(args, "window", "1h"),
                              sources=_opt_str(args, "sources", "all"), new_only=_opt_bool(args, "new_only"))
        elif name == "store_search":
            _reject_unknown(args, {"query", "limit"})
            out = {"results": store.search(_req_str(args, "query"), _opt_int(args, "limit", 20, max_val=100))}
        else:
            out = {"ok": False, "result_status": verdict.STATUS_TOOL_ERROR, "error": "unknown_tool",
                   "message": f"모르는 도구: {name}"}
    except (TypeError, ValueError) as e:
        out = {"ok": False, "result_status": verdict.STATUS_TOOL_ERROR, "error": "invalid_args", "message": str(e)}
    except crawl.Busy as e:
        out = {"ok": False, "result_status": verdict.STATUS_TOOL_ERROR, "error": "already_crawling", "message": str(e)}
    except policy.Denied as e:
        out = {"ok": False, "result_status": verdict.STATUS_BLOCKED, "error": "denied", "message": str(e)}
    except core.AllEnginesFailed as e:
        out = {"ok": False, "result_status": e.result_status, "status": e.result_status,
               "error": e.reason, "message": str(e), "attempts": e.attempts}
        if e.partial_preview is not None:
            out["partial_preview"] = e.partial_preview
        if e.wall_preview is not None:
            out["wall_preview"] = e.wall_preview
        if e.hint is not None:
            out["hint"] = e.hint
    except RefusedStop as e:  # 자료 공급자의 원천이 거절함
        out = {"ok": False, "result_status": e.result_status, "error": e.reason, "message": str(e)} | ({"hint": e.hint} if e.hint else {}) | answered(e)
    except (Unavailable, data.ProviderError) as e:
        out = {"ok": False, "result_status": verdict.STATUS_TOOL_ERROR, "error": "unavailable", "message": str(e)} | answered(e)
    finally:
        if store:
            store.close()
    # 최종 단일 출구: 읽기·찾기·자료·오류 모두 반드시 이 한 줄을 거친다.
    return netguard.sanitize_payload(out, preserve_keys=frozenset({"markdown"}))


def build_app(cfg=None):
    """MCP 서버(mcp 2.x). 인자 이름과 기본값은 아래 함수의 것이 그대로 도구 설명이 된다."""
    from mcp.server.mcpserver import MCPServer
    app = MCPServer("acollect")

    def answer(name: str, **args) -> str:
        return json.dumps(call(name, args, cfg), ensure_ascii=False, default=str)

    def read_page(url: str) -> str:
        return answer("read_page", url=url)

    def find_web(query: str, limit: int = 10, categories: str = "general") -> str:
        return answer("find_web", query=query, limit=limit, categories=categories)

    def crawl_site(url: str, max_pages: int = 20, path_prefix: str | None = None, max_depth: int = 5, max_seconds: int = 180) -> str:
        return answer("crawl_site", url=url, max_pages=max_pages, path_prefix=path_prefix, max_depth=max_depth, max_seconds=max_seconds)

    def data_discover(query: str = "", category: str | None = None) -> str:
        return answer("data_discover", query=query, category=category)

    def data_inspect(provider: str) -> str:
        return answer("data_inspect", provider=provider)

    def data_run(provider: str, options: dict | None = None) -> str:
        return answer("data_run", provider=provider, options=options or {})

    def feed_watch(query: str = "", window: str = "1h", sources: str = "all", new_only: bool = False) -> str:
        return answer("feed_watch", query=query, window=window, sources=sources, new_only=new_only)

    def store_search(query: str, limit: int = 20) -> str:
        return answer("store_search", query=query, limit=limit)

    made = {f.__name__: f for f in (read_page, find_web, crawl_site, data_discover, data_inspect, data_run, feed_watch, store_search)}
    for name, text in TOOLS.items():
        app.add_tool(made[name], name=name, description=text)
    return app


def main() -> None:
    try:
        app = build_app()
    except ImportError as e:
        raise SystemExit(f"MCP 서버를 켜지 못했습니다(mcp 2.x가 필요합니다): {e}")
    app.run()


if __name__ == "__main__":
    main()
