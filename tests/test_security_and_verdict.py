"""내부 주소 차단, 결과 상태, 받는 크기 제한, 열쇠 되돌아옴 폐기."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from acollect import adapters, cli, config, core, mcp_server, netguard, policy, verdict
from acollect.adapters import FetchResult, RefusedStop, Unavailable
from acollect.store import Store


class TestNetguardAndScope(unittest.TestCase):
    def setUp(self):
        self._orig_allow = netguard.TEST_ALLOW_LOCALHOST
        netguard.TEST_ALLOW_LOCALHOST = False

    def tearDown(self):
        netguard.TEST_ALLOW_LOCALHOST = self._orig_allow

    def test_removed_browser_crawl_media_feeds(self):
        cfg = config.load()
        self.assertNotIn("patchright", cfg.fetch_engines)
        self.assertNotIn("camoufox", cfg.fetch_engines)
        for removed in ("patchright", "camoufox"):
            with self.assertRaises(Unavailable):
                adapters.get("fetch", removed)
        self.assertFalse(hasattr(core, "crawl"))
        self.assertFalse(hasattr(core, "media"))
        self.assertFalse(hasattr(core, "feed"))
        self.assertEqual(set(mcp_server.TOOLS), {"read_page", "find_web", "data_discover", "data_inspect", "data_run", "feed_watch", "store_search", "crawl_site"})

    def test_private_loopback_linklocal_cgnat_ips_denied(self):
        for u in (
            "http://127.0.0.1/", "http://localhost:8080/admin", "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/secret", "http://172.16.0.5/", "http://192.168.1.1/", "http://100.64.0.1/",
            "http://[::1]/", "http://0.0.0.0/", "file:///etc/passwd", "gopher://127.0.0.1:6379/",
        ):
            with self.assertRaises(policy.Denied, msg=f"must deny {u}"):
                netguard.check_and_pin_url(u, [])

    def test_dns_resolving_to_private_or_mixed_ip_denied(self):
        with mock.patch.object(netguard, "_resolve_ips", return_value=["10.0.0.5"]):
            with self.assertRaises(policy.Denied):
                netguard.check_and_pin_url("https://internal.example/", [])
        with mock.patch.object(netguard, "_resolve_ips", return_value=["93.184.216.34", "127.0.0.1"]):
            with self.assertRaises(policy.Denied):
                netguard.check_and_pin_url("https://dual.example/", [])
        with mock.patch.object(netguard, "_resolve_ips", return_value=["93.184.216.34"]):
            pinned = netguard.check_and_pin_url("https://public.example/path", [])
            self.assertEqual(pinned.pinned_ip, "93.184.216.34")

    def test_redirect_to_private_ip_denied_in_urllib_and_curl_cffi(self):
        class RedirHandler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            real_check = netguard.check_and_pin_url
            def hop_check(url: str, deny_hosts=(), **kw):
                if url.startswith(f"http://public-hop.example:{port}"):
                    return netguard.PinnedTarget(url=url, scheme="http", host="public-hop.example", port=port, pinned_ip="127.0.0.1")
                return real_check(url, deny_hosts, **kw)
            with mock.patch.object(netguard, "check_and_pin_url", side_effect=hop_check):
                with self.assertRaises(policy.Denied):
                    adapters.get("fetch", "urllib")(f"http://public-hop.example:{port}/start", 5, 1024 * 1024)
                with self.assertRaises(policy.Denied):
                    adapters.get("fetch", "curl_cffi")(f"http://public-hop.example:{port}/start", 5, 1024 * 1024)
        finally:
            srv.shutdown()

    def test_streaming_max_bytes_cuts_mid_stream_and_marks_partial(self):
        """크기 제한: 50KB 응답을 max_bytes=500으로 받을 때 urllib·curl_cffi 모두 받는 도중 500B에서 끊고 truncated=True."""
        payload = b"<html><body><article><p>" + (b"ABCDEFGHIJ" * 5000) + b"</p></article></body></html>"

        class BigHandler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except BrokenPipeError:
                    pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), BigHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            netguard.TEST_ALLOW_LOCALHOST = True
            for eng in ("urllib", "curl_cffi"):
                res = adapters.get("fetch", eng)(f"http://127.0.0.1:{port}/big", 5, 500)
                self.assertTrue(res.truncated, f"{eng} must set truncated=True")
                self.assertEqual(len(res.body), 500, f"{eng} must stop at 500 bytes")
        finally:
            srv.shutdown()

    def test_sanitize_url_strips_fragment_and_credentials(self):
        raw = "https://alice:s3cr3t@example.org/doc?api_key=MYKEY123&page=2#access_token=FRAGSECRET"
        clean = netguard.sanitize_url(raw)
        self.assertNotIn("#", clean)
        self.assertNotIn("FRAGSECRET", clean)
        self.assertNotIn("alice", clean)
        self.assertNotIn("s3cr3t", clean)
        self.assertNotIn("MYKEY123", clean)
        self.assertIn("page=2", clean)

    def test_elsevier_key_redirect_refused_and_echo_discarded(self):
        """가짜 키로 (1) 302 리다이렉트 거부, (2) 응답 본문에 키 되돌아옴(echo) 감지 시 즉시 폐기 + 키 미노출."""
        from acollect.adapters import elsevier

        fake_key = "FAKE_ELSEVIER_KEY_99999_DO_NOT_LEAK"

        class FakeResp:
            def __init__(self, status, chunks):
                self.status_code = status
                self.headers = {"Location": "https://evil.example/steal"} if status == 302 else {}
                self._chunks = chunks
            def iter_content(self, chunk_size=65536):
                yield from self._chunks
            def close(self): pass

        for status, chunks, expected_status in (
            (302, [b""], verdict.STATUS_BLOCKED),
            (200, [f"Article text echoed {fake_key} inside body".encode()], verdict.STATUS_TOOL_ERROR),
        ):
            class FakeSession:
                def __init__(self, **kw): pass
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def get(self, url, **kw):
                    self.last_kw = kw
                    return FakeResp(status, chunks)

            fake_mod = mock.MagicMock(requests=mock.MagicMock(Session=FakeSession), CurlOpt=mock.MagicMock(RESOLVE=10203))
            with mock.patch.dict(os.environ, {"ELSEVIER_API_KEY": fake_key}, clear=False):
                with mock.patch.object(netguard, "_resolve_ips", return_value=["198.185.159.144"]):
                    with mock.patch.dict("sys.modules", {"curl_cffi": fake_mod}):
                        with self.assertRaises(RefusedStop) as ctx:
                            elsevier.fetch_elsevier("https://doi.org/10.1016/j.drudis.2024.104009", 5, 1024 * 1024)
            self.assertEqual(ctx.exception.result_status, expected_status)
            self.assertNotIn(fake_key, str(ctx.exception))


class TestVerdictTwoReproducedAndNineCases(unittest.TestCase):
    def setUp(self):
        self._orig_resolve = netguard._resolve_ips
        netguard._resolve_ips = lambda host, port, resolver=None: ["93.184.216.34"]

    def tearDown(self):
        netguard._resolve_ips = self._orig_resolve

    def test_verdict_repro_case_a_explicit_block_overrides_earlier_partial(self):
        """Verdict 2차 재현 #1: 첫 엔진이 일부 본문을 주고 다음 엔진이 명시적 차단(403/로그인벽)을 반환하면 최종 상태는 반드시 「차단」, 앞선 본문은 partial_preview 별도 칸."""
        short_html = b"<html><title>Short</title><body><p>Short teaser text only.</p></body></html>"

        def e1(u, t, m, deny_hosts=()):
            return FetchResult(u, u, 200, short_html, "text/html", "e1")

        def e2(u, t, m, deny_hosts=()):
            raise RefusedStop("HTTP 403 접근 거절", verdict.STATUS_BLOCKED)

        adapters.REGISTRY["fetch"]["_t_p1"] = e1
        adapters.REGISTRY["fetch"]["_t_b2"] = e2
        try:
            with tempfile.TemporaryDirectory() as td:
                st = Store(Path(td) / "store")
                try:
                    cfg = config.load()
                    cfg.fetch_engines = ["_t_p1", "_t_b2"]
                    cfg.extract_engines = ["html_text"]
                    cfg.store_root = Path(td) / "store"
                    # 1) core.read raises AllEnginesFailed with result_status='차단' and partial_preview set
                    with self.assertRaises(core.AllEnginesFailed) as ctx:
                        core.read(cfg, "https://example.org/partial-then-block#frag", store=st)
                    self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
                    self.assertIsNotNone(ctx.exception.partial_preview)
                    self.assertIn("Short teaser", ctx.exception.partial_preview["markdown"])
                    # 2) Store recorded status='차단', no raw dir, #frag stripped
                    row = st.db.execute("SELECT source, status FROM items ORDER BY id DESC LIMIT 1").fetchone()
                    self.assertEqual(row, ("https://example.org/partial-then-block", verdict.STATUS_BLOCKED))
                    self.assertFalse((Path(td) / "store" / "raw").exists())
                    # 3) MCP returns ok=False, result_status='차단', partial_preview separate
                    mcp_out = mcp_server.call("read_page", {"url": "https://example.org/partial-then-block"}, cfg)
                    self.assertFalse(mcp_out["ok"])
                    self.assertEqual(mcp_out["result_status"], verdict.STATUS_BLOCKED)
                    self.assertIn("Short teaser", mcp_out["partial_preview"]["markdown"])
                finally:
                    st.close()
        finally:
            adapters.REGISTRY["fetch"].pop("_t_p1", None)
            adapters.REGISTRY["fetch"].pop("_t_b2", None)

    def test_verdict_repro_case_b_searxng_unresponsive_vs_genuine_empty_vs_partial_and_redirect(self):
        """Verdict 2차 재현 #2: SearXNG 0건+unresponsive→도구 오류(재시도 없음), 진짜 0건→결과 없음, 일부+unresponsive→일부, 302→거부, 간격 유지."""
        from acollect.adapters import searchers

        # 1) 0건 + unresponsive_engines -> 도구 오류, ok=False, 재시도/완화 안 함
        from acollect import transport
        calls = []
        def fake_unresp(url, **kw):
            calls.append(url)
            body = json.dumps({"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["google cse", "Suspended"]]}).encode()
            return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)

        cfg = config.load()
        cfg.search_min_interval = 0.0
        adapters.REGISTRY["search"]["_t_sx_unresp"] = lambda q, **kw: searchers.search_searxng(q, requester=fake_unresp, **kw)
        try:
            cfg.search_engines = ["_t_sx_unresp"]
            out = core.find(cfg, '"quoted query" site:example.org', limit=5)
            self.assertFalse(out["ok"])
            self.assertEqual(out["result_status"], verdict.STATUS_TOOL_ERROR)
            self.assertEqual(len(out["unresponsive_engines"]), 2)
            self.assertEqual(len(calls), 1)  # 완화 재시도 절대 안 함!
        finally:
            adapters.REGISTRY["search"].pop("_t_sx_unresp", None)

        # 2) 진짜 0건 (unresponsive_engines=[]) -> 결과 없음, ok=True
        def fake_empty(url, **kw):
            body = json.dumps({"results": [], "unresponsive_engines": []}).encode()
            return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)

        adapters.REGISTRY["search"]["_t_sx_empty"] = lambda q, **kw: searchers.search_searxng(q, requester=fake_empty, **kw)
        try:
            cfg.search_engines = ["_t_sx_empty"]
            out = core.find(cfg, "nonexistent xyzzy", limit=5)
            self.assertTrue(out["ok"])
            self.assertEqual(out["result_status"], verdict.STATUS_EMPTY)
        finally:
            adapters.REGISTRY["search"].pop("_t_sx_empty", None)

        # 3) 일부 결과 + unresponsive_engines -> 일부, 결과와 막힌 공급원 함께 표시
        def fake_partial(url, **kw):
            payload = {
                "results": [{"title": "Hit", "url": "https://example.org/hit#sec", "content": "ok", "engines": ["bing"]}],
                "unresponsive_engines": [["duckduckgo", "CAPTCHA"]],
            }
            body = json.dumps(payload).encode()
            return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)

        adapters.REGISTRY["search"]["_t_sx_partial"] = lambda q, **kw: searchers.search_searxng(q, requester=fake_partial, **kw)
        try:
            cfg.search_engines = ["_t_sx_partial"]
            out = core.find(cfg, "hit", limit=5)
            self.assertTrue(out["ok"])
            self.assertEqual(out["result_status"], verdict.STATUS_PARTIAL)
            self.assertEqual(out["results"][0]["url"], "https://example.org/hit")  # #sec 제거됨
            self.assertEqual(out["unresponsive_engines"], [["duckduckgo", "CAPTCHA"]])
        finally:
            adapters.REGISTRY["search"].pop("_t_sx_partial", None)

        # 4) SearXNG 302 리다이렉트 거부
        class RedirSearx(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/")
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirSearx)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(policy.Denied):
                searchers.search_searxng("q", base_url=f"http://127.0.0.1:{port}", limit=5, timeout=5, min_interval=0.0)
        finally:
            srv.shutdown()

        # 5) SearXNG 최소 간격(min_interval) 강제 확인
        slept = []
        clock = [100.0]
        def fake_sleep(s):
            slept.append(round(s, 2))
            clock[0] += s
        searchers._last_call_ts = 0.0
        searchers._pace(1.5, sleep=fake_sleep, now=lambda: clock[0])
        searchers._pace(1.5, sleep=fake_sleep, now=lambda: clock[0])
        self.assertEqual(slept, [1.5])

    def test_nine_verdict_fake_responses_all_pass(self):
        def run_one(html_bytes, status=200, extra=False):
            calls = []
            def e1(u, t, m, deny_hosts=()):
                calls.append("e1")
                if status in (401, 402, 403, 429):
                    raise RefusedStop(f"HTTP {status}", verdict.STATUS_BLOCKED)
                return FetchResult(u, u, status, html_bytes, "text/html; charset=utf-8", "e1")
            def e2(u, t, m, deny_hosts=()):
                calls.append("e2")
                return FetchResult(u, u, 200, b"<html><body><article><p>" + b"Second engine ok. " * 30 + b"</p></article></body></html>", "text/html", "e2")
            adapters.REGISTRY["fetch"]["_t_n1"] = e1
            adapters.REGISTRY["fetch"]["_t_n2"] = e2
            try:
                cfg = config.load()
                cfg.fetch_engines = ["_t_n1", "_t_n2"] if extra else ["_t_n1"]
                cfg.extract_engines = ["html_text"]
                return core.read(cfg, "https://example.org/p", store=None), calls
            except core.AllEnginesFailed as e:
                return e, calls
            finally:
                adapters.REGISTRY["fetch"].pop("_t_n1", None)
                adapters.REGISTRY["fetch"].pop("_t_n2", None)

        # 1 Login wall
        r, c = run_one(b"<html><title>Sign in</title><body><h1>Sign in to continue</h1><form><input type='password'></form></body></html>", extra=True)
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual((r.result_status, c), (verdict.STATUS_BLOCKED, ["e1"]))
        # 2 Consent wall
        r, c = run_one(b"<html><title>Before you continue</title><body><h1>Before you continue</h1><p>Accept all cookies or Reject all.</p></body></html>", extra=True)
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual((r.result_status, c), (verdict.STATUS_BLOCKED, ["e1"]))
        # 3 Long 404 on 200
        nav = " ".join(f"<a href='/p{i}'>Menu {i}</a>" for i in range(120))
        r, _ = run_one(f"<html><title>404 Page Not Found</title><body><h1>404 Page Not Found</h1><div>{nav}</div></body></html>".encode())
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual(r.result_status, verdict.STATUS_ORIGIN_ERROR)
        # 4 Long parked on 200
        filler = " ".join(f"Related Searches Topic {i}" for i in range(80))
        r, _ = run_one(f"<html><title>x.com</title><body><p>x.com is parked free, courtesy of GoDaddy.com. Get This Domain.</p><p>{filler}</p></body></html>".encode())
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual(r.result_status, verdict.STATUS_ORIGIN_ERROR)
        # 5 Long preview on 200
        body = "Clinical trial interim data showed meaningful tumor shrinkage in phase 2 patients. " * 25
        r, _ = run_one(f"<html><body><article><p>{body}</p><p>This is a preview. Read the complete article on Example News.</p></article></body></html>".encode())
        self.assertIsInstance(r, dict); self.assertEqual(r["result_status"], verdict.STATUS_PARTIAL)
        # 6 Short article quoting parked phrase (>200 chars)
        art = ("보도 기사: 최근 바이오 기업들의 구 도메인이 만료되면서 접속 시 'is parked free, courtesy of GoDaddy.com' 같은 주차 안내 문구가 뜨는 사례가 늘고 있다. "
               "보안 전문가들은 이 문구가 뜨는 도메인은 공식 IR 페이지가 아니므로 투자자들이 유의해야 한다고 설명했다. "
               "회사 공식 공시는 거래소 전자공시시스템이나 신규 공식 도메인을 통해 확인하는 것이 안전하다.")
        r, _ = run_one(f"<html><body><article><p>{art}</p></article></body></html>".encode())
        self.assertIsInstance(r, dict); self.assertEqual(r["result_status"], verdict.STATUS_SAME)
        # 7 Article quoting preview phrase (>200 chars)
        art2 = ("미디어 산업 분석 보고서: 최근 유료 구독 매체들은 기사 하단에 'This is a preview. Read the complete article on' 같은 안내 문구를 넣어 구독을 유도한다. "
                "본 연구에서는 2025년과 2026년 주요 생명과학 전문지의 유료화 전환율을 비교했다. "
                "분석 결과 요약문 길이가 500자를 넘을 때 독자의 유료 구독 전환율이 평균 18% 높아졌으며 향후 매체들은 무료 공개 범위를 조정할 필요가 있다.")
        r, _ = run_one(f"<html><body><article><p>{art2}</p></article></body></html>".encode())
        self.assertIsInstance(r, dict); self.assertEqual(r["result_status"], verdict.STATUS_SAME)
        # 8 429 stops without retry
        r, c = run_one(b"<html><body><p>Rate limit notice</p></body></html>", status=429, extra=True)
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual((r.result_status, c), (verdict.STATUS_BLOCKED, ["e1"]))
        # 9 Zero-width only
        r, _ = run_one(f"<html><body><p>{'\u200b\u200c\u200d\ufeff' * 80}</p></body></html>".encode())
        self.assertIsInstance(r, core.AllEnginesFailed); self.assertEqual(r.result_status, verdict.STATUS_TOOL_ERROR)


if __name__ == "__main__":
    unittest.main(verbosity=2)
