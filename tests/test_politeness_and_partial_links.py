"""예의 규칙(robots.txt·이름표·한 번 쓰는 쿠키·거절이면 다시 묻지 않음·안내)과 접힌 구역·잠긴 구역 판정. 가짜 서버로 본다."""
from __future__ import annotations

import http.server
import threading
import time
import unittest

from acollect import config, core, mcp_server, netguard, robots, transport, verdict
from acollect.adapters import fetchers


class _FakeServer:
    """요청 경로·User-Agent·Cookie를 모두 기록하는 로컬 가짜 HTTP 서버."""

    def __init__(self, handler_fn):
        self.requests: list[tuple[str, str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                ua = self.headers.get("User-Agent", "")
                cookie = self.headers.get("Cookie", "")
                outer.requests.append((self.path, ua, cookie))
                status, headers, body = handler_fn(self.path, ua, cookie)
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        class _Server(http.server.ThreadingHTTPServer):
            request_queue_size = 64

        self._srv = _Server(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()

    def paths(self) -> list[str]:
        return [p for p, _, _ in self.requests]


_LONG_ARTICLE = (
    "<html><body><article><h1>Sample Article Title</h1>"
    + "<p>This is a genuine complete article paragraph with sufficient visible content for testing. </p>" * 12
    + "</article></body></html>"
).encode("utf-8")


class TestRobotsAndPoliteness(unittest.TestCase):
    def setUp(self):
        self._orig_local = netguard.TEST_ALLOW_LOCALHOST
        netguard.TEST_ALLOW_LOCALHOST = True
        robots.clear_cache()

    def tearDown(self):
        netguard.TEST_ALLOW_LOCALHOST = self._orig_local
        robots.clear_cache()

    def _cfg(self, engines=("urllib",), timeout=5):
        cfg = config.load()
        cfg.fetch_engines = list(engines)
        cfg.timeout = timeout
        return cfg

    def test_default_fetch_engines_urllib_only_no_curl_cffi(self):
        cfg = config.load()
        self.assertIn("urllib", cfg.fetch_engines)
        self.assertNotIn("curl_cffi", cfg.fetch_engines)

    def test_ua_identifies_acollect_without_chrome_or_contact(self):
        self.assertTrue(fetchers.UA.startswith("acollect/"))
        self.assertIn("(personal reader)", fetchers.UA)
        low = fetchers.UA.lower()
        for forbidden in ("chrome", "mozilla", "safari", "http", "@", "openbot", "company"):
            self.assertNotIn(forbidden, low)

    def test_robots_allow_and_cache_and_ua_header(self):
        def handle(path, ua, cookie):
            if path == "/robots.txt":
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle) as srv:
            cfg = self._cfg(("urllib",))
            res1 = core.read(cfg, f"{srv.base}/open1")
            res2 = core.read(cfg, f"{srv.base}/open2")
            self.assertEqual(res1["result_status"], verdict.STATUS_SAME)
            self.assertEqual(res2["result_status"], verdict.STATUS_SAME)
            # robots.txt는 호스트당 한 번만 요청(캐시)
            self.assertEqual(srv.paths().count("/robots.txt"), 1)
            for _, ua, _ in srv.requests:
                self.assertEqual(ua, fetchers.UA)

    def test_robots_disallow_sends_zero_body_requests(self):
        def handle(path, ua, cookie):
            if path == "/robots.txt":
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nDisallow: /private\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle) as srv:
            cfg = self._cfg(("curl_cffi", "urllib"))
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(cfg, f"{srv.base}/private/secret")
            self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
            self.assertEqual(ctx.exception.reason, "robots_disallow")
            # 막힌 주소에 본문 요청 0번
            self.assertEqual(srv.paths(), ["/robots.txt"])

    def test_robots_group_priority_acollect_over_wildcard(self):
        # *는 전체 차단이지만 acollect 그룹은 허용
        def handle_allow(path, ua, cookie):
            if path == "/robots.txt":
                body = b"User-agent: *\nDisallow: /\n\nUser-agent: acollect\nDisallow:\n"
                return 200, [("Content-Type", "text/plain")], body
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle_allow) as srv:
            res = core.read(self._cfg(("urllib",)), f"{srv.base}/allowed-for-us")
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)

        # *는 허용이지만 acollect 그룹만 차단
        def handle_deny(path, ua, cookie):
            if path == "/robots.txt":
                body = b"User-agent: *\nAllow: /\n\nUser-agent: acollect\nDisallow: /only-us\n"
                return 200, [("Content-Type", "text/plain")], body
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle_deny) as srv:
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(self._cfg(("urllib",)), f"{srv.base}/only-us/doc")
            self.assertEqual(ctx.exception.reason, "robots_disallow")
            self.assertEqual(srv.paths(), ["/robots.txt"])

    def test_robots_longest_match_and_tie_break(self):
        pol = robots.parse_robots(
            "User-agent: *\n"
            "Disallow: /news\n"
            "Allow: /news/public\n"
            "Disallow: /news/public/secret$\n"
            "Disallow: /tie\n"
            "Allow: /tie\n"
        )
        self.assertFalse(pol.is_allowed("/news/item"))
        self.assertTrue(pol.is_allowed("/news/public/item"))
        self.assertFalse(pol.is_allowed("/news/public/secret"))
        self.assertTrue(pol.is_allowed("/news/public/secret-extra"))
        self.assertTrue(pol.is_allowed("/tie/anything"))

    def test_robots_redirect_target_disallowed_sends_zero_requests_to_target(self):
        def handle(path, ua, cookie):
            if path == "/robots.txt":
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nDisallow: /blocked\n"
            if path == "/start":
                return 302, [("Location", "/blocked/page")], b""
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle) as srv:
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(self._cfg(("urllib",)), f"{srv.base}/start")
            self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
            self.assertEqual(ctx.exception.reason, "robots_disallow")
            self.assertIn("/start", srv.paths())
            self.assertNotIn("/blocked/page", srv.paths())

    def test_robots_http_status_404_403_allow_500_timeout_disallow(self):
        # 404 -> 허용
        def h404(path, ua, cookie):
            if path == "/robots.txt":
                return 404, [("Content-Type", "text/plain")], b"not found"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(h404) as srv:
            res = core.read(self._cfg(("urllib",)), f"{srv.base}/ok")
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)

        # 403 -> 허용 (RFC 9309 4xx)
        def h403(path, ua, cookie):
            if path == "/robots.txt":
                return 403, [("Content-Type", "text/plain")], b"forbidden"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(h403) as srv:
            res = core.read(self._cfg(("urllib",)), f"{srv.base}/ok")
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)

        # 500 -> 막힘(robots_unreachable) + 본문 요청 0번
        def h500(path, ua, cookie):
            if path == "/robots.txt":
                return 500, [("Content-Type", "text/plain")], b"server error"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(h500) as srv:
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(self._cfg(("urllib",)), f"{srv.base}/never")
            self.assertEqual(ctx.exception.reason, "robots_unreachable")
            self.assertEqual(srv.paths(), ["/robots.txt"])

        # timeout -> 막힘(robots_unreachable) + 본문 요청 0번
        def h_timeout(path, ua, cookie):
            if path == "/robots.txt":
                time.sleep(1.5)
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(h_timeout) as srv:
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(self._cfg(("urllib",), timeout=0.3), f"{srv.base}/never")
            self.assertEqual(ctx.exception.reason, "robots_unreachable")
            self.assertEqual(srv.paths(), ["/robots.txt"])

    def test_cookie_carried_across_redirect_but_not_persisted(self):
        def handle(path, ua, cookie):
            if path == "/robots.txt":
                return 404, [], b""
            if path == "/step1":
                return 302, [("Set-Cookie", "gate=passed; Path=/"), ("Location", "/step2")], b""
            if path == "/step2":
                if "gate=passed" in cookie:
                    return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE
                return 403, [("Content-Type", "text/plain")], b"missing cookie"
            return 404, [], b""

        with _FakeServer(handle) as srv:
            cfg = self._cfg(("urllib",))
            res = core.read(cfg, f"{srv.base}/step1")
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)
            # 쿠키는 저장하지 않으므로 다음 독립 읽기에서는 /step2가 쿠키 없이 거절됨
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(cfg, f"{srv.base}/step2")
            self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)

    def test_refusal_401_402_403_429_zero_retries_across_engines(self):
        for code in (401, 402, 403, 429):
            with self.subTest(status=code):
                def handle(path, ua, cookie, _code=code):
                    if path == "/robots.txt":
                        return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
                    return _code, [("Content-Type", "text/plain")], b"denied"

                with _FakeServer(handle) as srv:
                    cfg = self._cfg(("curl_cffi", "urllib"))
                    with self.assertRaises(core.AllEnginesFailed) as ctx:
                        core.read(cfg, f"{srv.base}/denied")
                    self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
                    # 본문 경로 요청은 정확히 1회 (다른 엔진으로 재시도 0번)
                    self.assertEqual(srv.paths().count("/denied"), 1)

    def test_official_hints_for_dart_naver_sec_and_mcp_surface(self):
        dart_hint = robots.local_hint_for("https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20300101000001")
        self.assertIsNotNone(dart_hint)
        self.assertIn("20300101000001", dart_hint)
        self.assertIn("OpenDART", dart_hint)

        naver_hint = robots.local_hint_for("https://m.stock.naver.com/api/stock/000001/price?pageSize=5")
        self.assertIsNotNone(naver_hint)
        self.assertIn("KRX", naver_hint)

        sec_hint = robots.local_hint_for("https://www.sec.gov/Archives/edgar/data/1/000000000130000001/exhibit991.htm")
        self.assertIsNotNone(sec_hint)
        self.assertIn("accessing-edgar-data", sec_hint)

        self.assertIsNone(robots.local_hint_for("https://example.com/page"))

        # MCP 응답에 robots_disallow + hint가 그대로 실리는지 확인
        orig_hint = robots.local_hint_for
        try:
            robots.local_hint_for = lambda u: dart_hint
            def handle(path, ua, cookie):
                if path == "/robots.txt":
                    return 200, [("Content-Type", "text/plain")], b"User-agent: *\nDisallow: /dsaf001/main.do\n"
                return 200, [("Content-Type", "text/html")], _LONG_ARTICLE

            with _FakeServer(handle) as srv:
                cfg = self._cfg(("urllib",))
                out = mcp_server.call("read_page", {"url": f"{srv.base}/dsaf001/main.do?rcpNo=20300101000001"}, cfg, use_store=False)
                self.assertFalse(out["ok"])
                self.assertEqual(out["result_status"], verdict.STATUS_BLOCKED)
                self.assertEqual(out["error"], "robots_disallow")
                self.assertIn("20300101000001", out.get("hint", ""))
                self.assertEqual(srv.paths(), ["/robots.txt"])
        finally:
            robots.local_hint_for = orig_hint


class TestIncompleteLinkVerdict(unittest.TestCase):
    def _long_md(self, extra: str) -> str:
        return ("# Sample Page\n\n" + "This is a complete paragraph with enough text to pass min chars. " * 12 + "\n\n" + extra)

    def test_collapsed_section_javascript_expand_links(self):
        for link in (
            "[*책소개 더보기*](javascript:void(0);)",
            "[목차 펼치기](javascript:;)",
            "[Read more](javascript:void(0))",
            "[Show More](javascript:expand())",
        ):
            with self.subTest(link=link):
                v = verdict.classify(
                    markdown=self._long_md(link),
                    raw_body=b"<article><p>" + b"x" * 600 + b"</p></article>",
                    url="https://shop.example.com/goods/detail/100000001",
                    content_type="text/html",
                )
                self.assertEqual(v.status, verdict.STATUS_PARTIAL)
                self.assertEqual(v.reason, "collapsed_section")

    def test_non_expand_javascript_links_stay_complete(self):
        md = self._long_md(
            "[장바구니](javascript:void(0);) [정렬](javascript:sort()) [닫기](javascript:close()) [책소개](javascript:void(0);)"
        )
        v = verdict.classify(
            markdown=md,
            raw_body=b"<article><p>" + b"x" * 600 + b"</p></article>",
            url="https://shop.example.com/goods/detail/100000001",
            content_type="text/html",
        )
        self.assertEqual(v.status, verdict.STATUS_RECEIVED)
        self.assertEqual(v.reason, "body_received")

    def test_locked_section_unlock_or_upgrade_and_same_site_subscription_path(self):
        for link in (
            "[Unlock full access](https://digest.example.com/subscribe)",
            "[RatingTo view rating data please Upgrade to Premium](https://digest.example.com/subscribe)",
            "[**Upgrade** now](/subscription/plans)",
            "[Unlock this article](https://sub.digest.example.com/membership)",
            "[Upgrade to Pro](https://digest.example.com/pricing?ref=article)",
        ):
            with self.subTest(link=link):
                v = verdict.classify(
                    markdown=self._long_md(link),
                    raw_body=b"<article><p>" + b"x" * 600 + b"</p></article>",
                    url="https://digest.example.com/article/test-story",
                    content_type="text/html",
                )
                self.assertEqual(v.status, verdict.STATUS_PARTIAL)
                self.assertEqual(v.reason, "locked_section")

    def test_menu_subscribe_or_other_site_stay_complete(self):
        for link in (
            "[Subscribe](https://digest.example.com/subscribe)",
            "[Subscribe to continue](https://digest.example.com/subscribe)",
            "[Unlock full access](https://other-domain.com/subscribe)",
        ):
            with self.subTest(link=link):
                v = verdict.classify(
                    markdown=self._long_md(link),
                    raw_body=b"<article><p>" + b"x" * 600 + b"</p></article>",
                    url="https://digest.example.com/article/test-story",
                    content_type="text/html",
                )
                self.assertEqual(v.status, verdict.STATUS_RECEIVED)
                self.assertEqual(v.reason, "body_received")


if __name__ == "__main__":
    unittest.main()
