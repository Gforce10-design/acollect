"""오프라인 변환, CLI와 MCP의 같은 출구 정제, 거절 머리글에서 바로 멈춤, 검색 엄격 검증."""
from __future__ import annotations

import ast
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from acollect import adapters, cli, config, core, data, mcp_server, netguard, transport, verdict
from acollect.adapters import FetchResult, RefusedStop, searchers
from acollect.store import Store

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "acollect"


class TestFinalHardening(unittest.TestCase):
    def setUp(self):
        self._orig_resolve = netguard._resolve_ips
        netguard._resolve_ips = lambda h, p, resolver=None: ["93.184.216.34"]

    def tearDown(self):
        netguard._resolve_ips = self._orig_resolve

    def test_01_markitdown_removed_and_three_converters_work_with_network_blocked(self):
        """MarkItDown 제거, 허용 형식 3종(HTML/plain/PDF) 외 지원 안 함, 통신 차단 상태에서 trafilatura·markdownify·html_text 모두 동작."""
        self.assertNotIn("markitdown", adapters.REGISTRY["extract"])
        for py in sorted(SRC_ROOT.rglob("*.py")):
            self.assertNotIn("markitdown", py.read_text(encoding="utf-8").lower(), f"markitdown ref in {py}")

        table_html = (
            b"<html><head><title>Pricing Table</title></head><body><article>"
            b"<h1>Quarterly Revenue</h1><p>Revenue grew strongly across all segments in Q4 2026.</p>"
            b"<table><tr><th>Item</th><th>Value</th></tr><tr><td>Q3</td><td>100</td></tr><tr><td>Q4</td><td>150</td></tr></table>"
            b"</article></body></html>"
        )

        # 소켓 생성 자체를 전면 차단한 상태에서 3개 HTML 변환기 모두 동작 확인
        def forbid_socket(*a, **kw):
            raise AssertionError("Extractor attempted network socket call!")

        with mock.patch.object(socket, "socket", side_effect=forbid_socket):
            d1 = adapters.get("extract", "trafilatura")(table_html, "https://example.org/t", "text/html")
            d2 = adapters.get("extract", "markdownify")(table_html, "https://example.org/t", "text/html")
            d3 = adapters.get("extract", "html_text")(table_html, "https://example.org/t", "text/html")
        self.assertIn("Revenue", d1["markdown"])
        self.assertIn("Q4", d2["markdown"])
        self.assertEqual(d2["title"], "Pricing Table")
        self.assertIn("Quarterly Revenue", d3["markdown"])

        # 허용 밖 형식(audio/mpeg, image/png, application/octet-stream) -> 지원 안 함(도구 오류)
        cfg = config.load()
        for bad_ct in ("audio/mpeg", "video/mp4", "image/png", "application/octet-stream"):
            eng = "_t_bad_ct"
            adapters.REGISTRY["fetch"][eng] = lambda u, t, m, deny_hosts=(), _ct=bad_ct: FetchResult(
                u, u, 200, b"\x00\x01\x02binary", _ct, eng
            )
            try:
                cfg.fetch_engines = [eng]
                with self.assertRaises(core.AllEnginesFailed) as ctx:
                    core.read(cfg, "https://example.org/media.bin", store=None)
                self.assertEqual(ctx.exception.result_status, verdict.STATUS_TOOL_ERROR)
                self.assertEqual(ctx.exception.reason, "unsupported_content_type")
                self.assertIn("지원 안 함", str(ctx.exception))
            finally:
                adapters.REGISTRY["fetch"].pop(eng, None)

    def test_02_cli_and_mcp_single_final_exit_sanitizer_including_data_run(self):
        """CLI·MCP 최종 단일 출구에서 읽기·찾기·논문·로컬 자료·오류 모두 sanitize_payload 통과 + OpenAlex 가짜 보호 쿼리 정제."""
        # 1) 가짜 OpenAlex 논문 응답에 보호 쿼리·자격 증명·#fragment가 포함된 URL이 들어있어도 data.run / CLI / MCP 모두 정제
        dirty_oa_work = {
            "title": "Study Authorization: Bearer OA_TITLE_SECRET",
            "open_access": {"is_oa": True, "oa_status": "gold"},
            "locations": [{
                "source": {"display_name": "Repo"},
                "is_oa": True,
                "pdf_url": "https://u:p@repo.example/paper.pdf?api_key=OA_KEY_999&v=1#fragsecret",
                "landing_page_url": "https://repo.example/landing?token=LAND_TOK#h",
                "license": "cc-by",
                "version": "publishedVersion",
            }],
        }
        with tempfile.TemporaryDirectory() as td:
            cfg = config.load()
            cfg.store_root = Path(td) / "store"
            with mock.patch("acollect.providers.research.scholarly.get_json", return_value=dirty_oa_work):
                # MCP data_run
                mcp_out = mcp_server.call("data_run", {"provider": "research.openalex.work", "options": {"doi": "10.1000/test"}}, cfg)
                blob = json.dumps(mcp_out, ensure_ascii=False)
                for secret in ("OA_TITLE_SECRET", "OA_KEY_999", "fragsecret", "LAND_TOK", "u:p@"):
                    self.assertNotIn(secret, blob, f"MCP data_run leaked {secret}")
                # CLI data run
                orig_load = config.load
                config.load = lambda _p=None, _cfg=cfg: _cfg
                try:
                    rc, cli_out = cli.run(["--no-store", "data", "run", "research.openalex.work", "--options", '{"doi": "10.1000/test"}'])
                    self.assertEqual(rc, 0)
                    cblob = json.dumps(cli_out, ensure_ascii=False)
                    for secret in ("OA_TITLE_SECRET", "OA_KEY_999", "fragsecret", "LAND_TOK", "u:p@"):
                        self.assertNotIn(secret, cblob, f"CLI data run leaked {secret}")
                finally:
                    config.load = orig_load

        # 2) AST 구조 검사: cli.run()과 mcp_server.call()의 모든 return 문이 netguard.sanitize_payload를 거치는지 강제
        for mod_rel, fn_name in (("cli.py", "run"), ("mcp_server.py", "call")):
            tree = ast.parse((SRC_ROOT / mod_rel).read_text(encoding="utf-8"))
            fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
            returns = [n for n in ast.walk(fn_node) if isinstance(n, ast.Return)]
            self.assertTrue(returns, f"{mod_rel}:{fn_name} must have return")
            for ret in returns:
                src_seg = ast.unparse(ret.value) if ret.value else ""
                self.assertIn("netguard.sanitize_payload", src_seg, f"{mod_rel}:{fn_name} bypassed sanitizer: {src_seg}")

    def test_03_header_refusal_stops_before_reading_hanging_429_body(self):
        """HTTP 429 응답의 본문이 지연/타임아웃돼도 헤더에서 즉시 닫고 RefusedStop(차단) 반환 + 후속 호출 0건."""
        stop_evt = threading.Event()
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        port = srv_sock.getsockname()[1]
        srv_sock.listen(5)

        def handle_conn(c):
            try:
                c.recv(4096)
                # 헤더만 보내고 본문 10,000바이트는 보내지 않고 버팀(타임아웃 유도)
                c.sendall(b"HTTP/1.1 429 Too Many Requests\r\nContent-Type: text/plain\r\nContent-Length: 10000\r\n\r\n")
                stop_evt.wait(3.0)
            except OSError:
                pass
            finally:
                c.close()

        def accept_loop():
            srv_sock.settimeout(0.2)
            while not stop_evt.is_set():
                try:
                    c, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=handle_conn, args=(c,), daemon=True).start()

        t = threading.Thread(target=accept_loop, daemon=True)
        t.start()
        orig_allow = netguard.TEST_ALLOW_LOCALHOST
        try:
            netguard.TEST_ALLOW_LOCALHOST = True
            for backend in ("http", "curl_cffi"):
                t0 = time.monotonic()
                with self.assertRaises(RefusedStop) as ctx:
                    transport.request(f"http://127.0.0.1:{port}/hang429", backend=backend, timeout=1, max_bytes=10000, engine_tag=backend)
                elapsed = time.monotonic() - t0
                self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
                self.assertLess(elapsed, 0.8, f"{backend} waited for hanging 429 body ({elapsed:.2f}s)")

            # core.read에서 엔진 1이 429 본문 지연 시 엔진 2 호출 0건
            calls_e2 = []
            adapters.REGISTRY["fetch"]["_t_e2"] = lambda u, t, m, deny_hosts=(): calls_e2.append(u)
            try:
                cfg = config.load()
                cfg.timeout = 1
                cfg.fetch_engines = ["urllib", "_t_e2"]
                with self.assertRaises(core.AllEnginesFailed) as ctx:
                    core.read(cfg, f"http://127.0.0.1:{port}/hang429", store=None)
                self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
                self.assertEqual(calls_e2, [])
            finally:
                adapters.REGISTRY["fetch"].pop("_t_e2", None)
        finally:
            netguard.TEST_ALLOW_LOCALHOST = orig_allow
            stop_evt.set()
            srv_sock.close()

    def test_04_search_missing_or_null_results_is_origin_error_and_broken_url_dropped(self):
        """results 칸 누락·null → 원천 오류; 결과 하나 깨진 URL → 그 1건만 버리고 건수 기록; 전부 깨지면 원천 오류."""
        cfg = config.load()
        cfg.search_min_interval = 0.0

        # 1) results 누락, results: null, 전부 깨진 URL -> 모두 원천 오류
        for name, payload in (
            ("missing_key", b'{"error": "upstream failure"}'),
            ("null_results", b'{"results": null, "unresponsive_engines": []}'),
            ("all_bad_urls", b'{"results": [{"title": "Bad", "url": "http://[::1:bad/"}], "unresponsive_engines": []}'),
        ):
            eng = f"_t_sx_{name}"
            req = lambda u, _b=payload, **kw: transport.TransportResponse(u, u, 200, _b, "application/json", {}, False)
            adapters.REGISTRY["search"][eng] = lambda q, _r=req, **kw: searchers.search_searxng(q, requester=_r, **kw)
            try:
                cfg.search_engines = [eng]
                out = core.find(cfg, f"q-{name}", limit=5)
                self.assertFalse(out["ok"], name)
                self.assertEqual(out["result_status"], verdict.STATUS_ORIGIN_ERROR, name)
            finally:
                adapters.REGISTRY["search"].pop(eng, None)

        # 2) 2건 중 1건만 깨진 URL -> 1건 버리고 dropped_invalid_urls=1 기록, 정상 1건 반환
        mixed = json.dumps({
            "results": [
                {"title": "Bad", "url": "http://[::1:bad/", "content": "x", "engines": ["b"]},
                {"title": "Good", "url": "https://example.org/good", "content": "ok", "engines": ["b"]},
            ],
            "unresponsive_engines": [],
        }).encode()
        req_mixed = lambda u, **kw: transport.TransportResponse(u, u, 200, mixed, "application/json", {}, False)
        adapters.REGISTRY["search"]["_t_sx_mixed"] = lambda q, **kw: searchers.search_searxng(q, requester=req_mixed, **kw)
        try:
            cfg.search_engines = ["_t_sx_mixed"]
            out = core.find(cfg, "good", limit=5)
            self.assertTrue(out["ok"])
            self.assertEqual(out["result_status"], "결과 1건")  # 찾기는 견줄 원본 화면이 없다. 대조의 말을 쓰지 않는다
            self.assertEqual(len(out["results"]), 1)
            self.assertEqual(out["results"][0]["url"], "https://example.org/good")
            self.assertEqual(out["dropped_invalid_urls"], 1)
        finally:
            adapters.REGISTRY["search"].pop("_t_sx_mixed", None)

    def test_05_no_typeerror_fallback_retry_in_core(self):
        """core.py에 except TypeError 재호출 분기가 없고, 엔진 내부 TypeError 시 인자를 줄여 재시도하지 않는다."""
        tree = ast.parse((SRC_ROOT / "core.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                self.assertNotIn("TypeError", ast.unparse(node.type), f"TypeError fallback found in core.py:{node.lineno}")

        calls = []
        def boom_typeerror(url, timeout, max_bytes, deny_hosts=()):
            calls.append((url, deny_hosts))
            raise TypeError("internal bug inside engine")

        adapters.REGISTRY["fetch"]["_t_te"] = boom_typeerror
        try:
            cfg = config.load()
            cfg.fetch_engines = ["_t_te"]
            with self.assertRaises(core.AllEnginesFailed):
                core.read(cfg, "https://example.org/te", store=None)
            self.assertEqual(len(calls), 1)  # 단 1회 호출, 인자 빼고 재시도 없음!
        finally:
            adapters.REGISTRY["fetch"].pop("_t_te", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
