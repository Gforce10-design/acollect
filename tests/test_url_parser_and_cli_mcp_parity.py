"""주소 파서 하나, CLI와 MCP의 같은 응답, 검색 결과의 포트 검증."""
from __future__ import annotations

import ast
import json
import tempfile
import unittest
from pathlib import Path

from acollect import adapters, cli, config, core, mcp_server, netguard, transport, verdict
from acollect.adapters import FetchResult, RefusedStop, searchers
from acollect.store import Store

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "acollect"


class TestUrlParserAndCliMcpParity(unittest.TestCase):
    def setUp(self):
        self._orig_resolve = netguard._resolve_ips
        netguard._resolve_ips = lambda h, p, resolver=None: ["93.184.216.34"]

    def tearDown(self):
        netguard._resolve_ips = self._orig_resolve

    def test_01_no_direct_urlsplit_or_urlparse_outside_netguard(self):
        """netguard.py 밖에서 urlsplit·urlparse를 직접 임포트하거나 호출하면 실패."""
        violations = []
        for py in sorted(SRC_ROOT.rglob("*.py")):
            rel = py.relative_to(SRC_ROOT).as_posix()
            if rel == "netguard.py":
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name in ("urlsplit", "urlparse"):
                            violations.append(f"{rel}:{node.lineno} from {node.module} import {alias.name}")
                elif isinstance(node, ast.Attribute) and node.attr in ("urlsplit", "urlparse"):
                    violations.append(f"{rel}:{node.lineno} .{node.attr}")
                elif isinstance(node, ast.Name) and node.id in ("urlsplit", "urlparse"):
                    violations.append(f"{rel}:{node.lineno} {node.id}")
        self.assertEqual(violations, [], f"Direct urlsplit/urlparse outside netguard.py: {violations}")

    def test_02_parse_http_url_and_non_recursive_sanitizer_always_terminate(self):
        """닫히지 않은 IPv6·비숫자 포트·범위 초과 포트·긴 글 속 다수 깨진 주소가 항상 유한 종료하고 원문을 남기지 않는다."""
        bad_urls = [
            "http://[::1/unclosed",
            "https://example.org:abc/path",
            "https://example.org:0/zero",
            "https://example.org:65536/overflow",
            "https://example.org:99999/wayover",
            "ftp://example.org/file",
            "http:///nohost",
            "not-a-url",
        ]
        for u in bad_urls:
            self.assertIsNone(netguard.parse_http_url(u), f"must reject {u}")
            self.assertEqual(netguard.sanitize_url(u), netguard.INVALID_URL_PLACEHOLDER, f"must replace {u}")

        # 정상 주소는 포트 포함 정확히 파싱
        ok = netguard.parse_http_url("https://example.org:8443/a?x=1")
        self.assertIsNotNone(ok)
        self.assertEqual((ok.scheme, ok.host, ok.port), ("https", "example.org", 8443))

        # 깨진 주소가 여러 개 섞인 긴 글: 무한 재귀 없이 즉시 종료 + 원문 깨진 URL 잔존 0건
        long_dirty = " ".join(
            f"log#{i} err=http://[::1/bad{i} port=https://secret:pw@a.org:99999/x{i} nonnum=http://b.org:xyz/y{i}"
            for i in range(60)
        )
        cleaned = netguard.sanitize_text(long_dirty)
        self.assertIn("[링크]", cleaned)
        self.assertNotIn("99999", cleaned)
        self.assertNotIn(":xyz", cleaned)
        self.assertNotIn("[::1/bad", cleaned)
        self.assertNotIn("secret:pw", cleaned)

    def test_03_cli_and_mcp_identical_outputs_across_five_input_classes(self):
        """정상·잘못된 주소·거절·고장·모르는 공급자 5종 입력에서 CLI와 MCP 응답 딕셔너리가 완전히 일치."""
        body_ok = b"<html><title>OK</title><body><article><p>" + b"Valid public article text. " * 25 + b"</p></article></body></html>"

        def eng_ok(u, t, m, deny_hosts=()):
            return FetchResult(u, u, 200, body_ok, "text/html", "_t_ok")

        def eng_refuse(u, t, m, deny_hosts=()):
            raise RefusedStop("HTTP 403", verdict.STATUS_BLOCKED)

        def eng_500(u, t, m, deny_hosts=()):
            return FetchResult(u, u, 500, b"<html><body>500 error</body></html>", "text/html", "_t_500")

        adapters.REGISTRY["fetch"]["_t_ok"] = eng_ok
        adapters.REGISTRY["fetch"]["_t_ref"] = eng_refuse
        adapters.REGISTRY["fetch"]["_t_500"] = eng_500
        try:
            with tempfile.TemporaryDirectory() as td:
                cfg = config.load()
                cfg.store_root = Path(td) / "store"
                cfg.extract_engines = ["html_text"]
                orig_load = config.load
                config.load = lambda _p=None, _cfg=cfg: _cfg
                try:
                    # 1) 정상
                    cfg.fetch_engines = ["_t_ok"]
                    rc, c_out = cli.run(["--no-store", "read", "https://example.org/ok"])
                    m_out = mcp_server.call("read_page", {"url": "https://example.org/ok"}, cfg, use_store=False)
                    self.assertEqual((rc, c_out), (0, m_out))

                    # 2) 잘못된 주소 (범위 초과 포트)
                    rc, c_out = cli.run(["--no-store", "read", "http://example.org:99999/bad"])
                    m_out = mcp_server.call("read_page", {"url": "http://example.org:99999/bad"}, cfg, use_store=False)
                    self.assertEqual((rc, c_out), (3, m_out))
                    self.assertEqual(c_out["result_status"], verdict.STATUS_BLOCKED)
                    self.assertNotIn("99999", json.dumps(c_out, ensure_ascii=False))

                    # 3) 거절 (403)
                    cfg.fetch_engines = ["_t_ref"]
                    rc, c_out = cli.run(["--no-store", "read", "https://example.org/refused"])
                    m_out = mcp_server.call("read_page", {"url": "https://example.org/refused"}, cfg, use_store=False)
                    self.assertEqual((rc, c_out), (4, m_out))
                    self.assertEqual(c_out["result_status"], verdict.STATUS_BLOCKED)

                    # 4) 고장 (HTTP 500 원천 오류)
                    cfg.fetch_engines = ["_t_500"]
                    rc, c_out = cli.run(["--no-store", "read", "https://example.org/err500"])
                    m_out = mcp_server.call("read_page", {"url": "https://example.org/err500"}, cfg, use_store=False)
                    self.assertEqual((rc, c_out), (4, m_out))
                    self.assertEqual(c_out["result_status"], verdict.STATUS_ORIGIN_ERROR)

                    # 5) 모르는 공급자
                    rc, c_out = cli.run(["--no-store", "data", "run", "nope.unknown"])
                    m_out = mcp_server.call("data_run", {"provider": "nope.unknown", "options": {}}, cfg, use_store=False)
                    self.assertEqual((rc, c_out), (5, m_out))
                    self.assertEqual(c_out["result_status"], verdict.STATUS_TOOL_ERROR)
                finally:
                    config.load = orig_load
        finally:
            for k in ("_t_ok", "_t_ref", "_t_500"):
                adapters.REGISTRY["fetch"].pop(k, None)

    def test_04_search_invalid_port_dropped_recorded_in_store_and_all_invalid_is_origin_error(self):
        """포트 표기 잘못된 검색 결과 1건만 오면 원천 오류; 혼합 시 1건 버림을 응답·보관 양쪽에 기록."""
        cfg = config.load()
        cfg.search_min_interval = 0.0

        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td) / "store")
            try:
                # 1) 잘못된 포트 1건만 -> 원천 오류
                only_bad = json.dumps({
                    "results": [{"title": "BadPort", "url": "http://example.org:99999/a", "content": "x", "engines": ["b"]}],
                    "unresponsive_engines": [],
                }).encode()
                req1 = lambda u, **kw: transport.TransportResponse(u, u, 200, only_bad, "application/json", {}, False)
                adapters.REGISTRY["search"]["_t_badport"] = lambda q, **kw: searchers.search_searxng(q, requester=req1, **kw)
                try:
                    cfg.search_engines = ["_t_badport"]
                    out = core.find(cfg, "badport", limit=5, store=st)
                    self.assertFalse(out["ok"])
                    self.assertEqual(out["result_status"], verdict.STATUS_ORIGIN_ERROR)
                    row = st.db.execute("SELECT status FROM items ORDER BY id DESC LIMIT 1").fetchone()
                    self.assertEqual(row[0], verdict.STATUS_ORIGIN_ERROR)
                finally:
                    adapters.REGISTRY["search"].pop("_t_badport", None)

                # 2) 혼합(잘못된 포트 1건 + 정상 1건) -> 정상 1건 반환 + dropped_invalid_urls=1 응답·보관 양쪽 기록
                mixed = json.dumps({
                    "results": [
                        {"title": "BadPort", "url": "http://example.org:abc/a", "content": "x", "engines": ["b"]},
                        {"title": "Good", "url": "https://example.org/ok", "content": "y", "engines": ["b"]},
                    ],
                    "unresponsive_engines": [],
                }).encode()
                req2 = lambda u, **kw: transport.TransportResponse(u, u, 200, mixed, "application/json", {}, False)
                adapters.REGISTRY["search"]["_t_mixport"] = lambda q, **kw: searchers.search_searxng(q, requester=req2, **kw)
                try:
                    cfg.search_engines = ["_t_mixport"]
                    out = core.find(cfg, "mixport", limit=5, store=st)
                    self.assertTrue(out["ok"])
                    self.assertEqual(out["dropped_invalid_urls"], 1)
                    self.assertEqual([r["url"] for r in out["results"]], ["https://example.org/ok"])
                    meta_json = st.db.execute("SELECT meta_json FROM items ORDER BY id DESC LIMIT 1").fetchone()[0]
                    self.assertEqual(json.loads(meta_json)["dropped_invalid_urls"], 1)
                finally:
                    adapters.REGISTRY["search"].pop("_t_mixport", None)
            finally:
                st.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
