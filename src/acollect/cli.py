"""명령줄 입구: MCP의 call()을 직접 불러 동일한 응답을 출력하고 종료값으로만 변환한다.

종료 코드 계약:
  0: 성공(ok가 False가 아님)
  3: 정책 거절(error == 'denied', result_status == '차단')
  4: 수집·검색 실패(ok is False이고 result_status ∈ {차단, 원천 오류, 도구 오류})
  5: 부품 미설치·공급자 오류·인자 오류(error ∈ {unavailable, invalid_args, unknown_tool})
"""
from __future__ import annotations

import argparse
import json
import sys

from . import config, mcp_server, netguard


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="acollect", description="공개 웹 수집 도구(읽기·검색·훑기·피드·자료)")
    p.add_argument("--config", help="설정 파일(기본: 내장값 + ACOLLECT_CONFIG)")
    p.add_argument("--no-store", action="store_true", help="로컬 보관 안 함")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("read", help="페이지 하나 → 글(마크다운, IP 고정 직접 수집, TLS 검증 항상 유지)")
    r.add_argument("url")

    f = sub.add_parser("find", help="검색(고정 로컬 SearXNG, 리다이렉트 금지)")
    f.add_argument("query")
    f.add_argument("--limit", type=int, default=10)
    f.add_argument("--categories", default="general")

    c = sub.add_parser("crawl", help="사이트 훑기: 같은 호스트의 링크를 따라가며 쪽마다 읽어 보관")
    c.add_argument("url")
    c.add_argument("--max-pages", type=int, default=20)
    c.add_argument("--path-prefix", help="이 경로로 시작하는 주소만(예: /3/tutorial/)")
    c.add_argument("--max-depth", type=int, default=5, help="시작 주소에서 몇 번까지 링크를 따라갈지")
    c.add_argument("--max-seconds", type=int, default=180, help="전체 시간 상한(초)")

    d = sub.add_parser("data", help="논문·회사·금융·뉴스·SNS·영상 정보 공급자: discover|inspect|run")
    dsub = d.add_subparsers(dest="dcmd", required=True)
    dd = dsub.add_parser("discover")
    dd.add_argument("query", nargs="?", default="")
    dd.add_argument("--category")
    di = dsub.add_parser("inspect")
    di.add_argument("provider")
    dr = dsub.add_parser("run")
    dr.add_argument("provider")
    dr.add_argument("--options", default="{}", help="JSON 입력")

    fd = sub.add_parser("feed", help="통합 피드: 연준·SEC·ECB·BLS 보도자료와 로이터·블룸버그·야후 공식 Bluesky")
    fd.add_argument("query", nargs="?", default="", help="제목에 든 낱말(선택)")
    fd.add_argument("--window", default="1h", help="최근 기간(예: 30m, 1h, 7d)")
    fd.add_argument("--sources", default="all", help="all, primary, wire 또는 쉼표 목록(fed,sec,ecb,bls,reuters,bloomberg,yahoo)")
    fd.add_argument("--new-only", action="store_true", help="아직 알리지 않은 글만")
    fd.add_argument("--lines", action="store_true", help="한 줄 목록만(실패한 원천은 표준 오류로)")

    s = sub.add_parser("store", help="보관 자료 검색")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=20)
    return p


def _exit_code(out: dict) -> int:
    if out.get("ok", True) is not False:
        return 0
    err = out.get("error")
    if err == "denied":
        return 3
    if err in ("unavailable", "invalid_args", "unknown_tool"):
        return 5
    return 4


def run(argv=None) -> tuple[int, dict]:
    a = build_parser().parse_args(argv)
    cfg = config.load(a.config)
    use_store = not a.no_store

    if a.cmd == "read":
        out = mcp_server.call("read_page", {"url": a.url}, cfg, use_store=use_store)
    elif a.cmd == "find":
        out = mcp_server.call("find_web", {"query": a.query, "limit": a.limit, "categories": a.categories}, cfg, use_store=use_store)
    elif a.cmd == "crawl":
        out = mcp_server.call("crawl_site", {"url": a.url, "max_pages": a.max_pages, "path_prefix": a.path_prefix, "max_depth": a.max_depth,
                                             "max_seconds": a.max_seconds}, cfg, use_store=use_store)
    elif a.cmd == "feed":
        out = mcp_server.call("feed_watch", {"query": a.query, "window": a.window, "sources": a.sources, "new_only": a.new_only},
                              cfg, use_store=use_store)
    elif a.cmd == "store":
        out = mcp_server.call("store_search", {"query": a.query, "limit": a.limit}, cfg, use_store=True)
    elif a.dcmd == "discover":
        out = mcp_server.call("data_discover", {"query": a.query, "category": a.category}, cfg, use_store=False)
    elif a.dcmd == "inspect":
        out = mcp_server.call("data_inspect", {"provider": a.provider}, cfg, use_store=False)
    else:
        try:
            opts = json.loads(a.options)
        except ValueError as e:
            out = mcp_server.call("data_run", {"provider": a.provider, "options": f"invalid_json:{e}"}, cfg, use_store=False)
        else:
            out = mcp_server.call("data_run", {"provider": a.provider, "options": opts}, cfg, use_store=False)

    return _exit_code(out), netguard.sanitize_payload(out, preserve_keys=frozenset({"markdown"}))


def main(argv=None) -> int:
    rc, out = run(argv)
    if rc == 0 and getattr(build_parser().parse_args(argv), "lines", False):
        for f in out["errors"]:
            print(f"못 받음 [{f['feed']}] {f['reason']}", file=sys.stderr)
        for f in out["feeds"]:
            if f["ok"] and not f["window_covered"]:
                print(f"기간을 다 확인하지 못함 [{f['feed']}] {f['not_covered_reason']}, 읽은 데까지: {f['read_back_to']}", file=sys.stderr)
        for line in out["lines"]:
            print(line)
        return rc
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1, default=str)
    sys.stdout.write("\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
