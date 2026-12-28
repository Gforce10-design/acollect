"""robots.txt의 동시 조회·보관 시간·인코딩·별표가 많은 규칙."""
from __future__ import annotations

import concurrent.futures
import threading
import time
import unittest
from unittest import mock

from acollect import config, core, netguard, policy, robots, verdict
from test_politeness_and_partial_links import _FakeServer, _LONG_ARTICLE


class TestRobotsHardening(unittest.TestCase):
    def setUp(self):
        self._orig_local = netguard.TEST_ALLOW_LOCALHOST
        netguard.TEST_ALLOW_LOCALHOST = True
        robots.clear_cache()

    def tearDown(self):
        netguard.TEST_ALLOW_LOCALHOST = self._orig_local
        robots.clear_cache()

    def _cfg(self):
        cfg = config.load()
        cfg.fetch_engines = ["urllib"]
        cfg.timeout = 5
        return cfg

    def test_korean_and_percent_encoded_four_combinations(self):
        """한글 원문·퍼센트 인코딩 규칙 2종 × 요청 경로 2종 = 4조합 모두 차단 + 본문 요청 0번."""
        raw_path = "/뉴스/비밀"
        enc_path = "/%EB%89%B4%EC%8A%A4/%EB%B9%84%EB%B0%80"
        for rule_form in (raw_path, enc_path):
            for req_form in (raw_path, enc_path):
                with self.subTest(rule=rule_form, req=req_form):
                    robots.clear_cache()
                    rule_bytes = f"User-agent: *\nDisallow: {rule_form}\n".encode("utf-8")

                    def handle(path, ua, cookie, _rb=rule_bytes):
                        if path == "/robots.txt":
                            return 200, [("Content-Type", "text/plain; charset=utf-8")], _rb
                        return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

                    with _FakeServer(handle) as srv:
                        with self.assertRaises(core.AllEnginesFailed) as ctx:
                            core.read(self._cfg(), f"{srv.base}{req_form}")
                        self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
                        self.assertEqual(ctx.exception.reason, "robots_disallow")
                        self.assertEqual(srv.paths(), ["/robots.txt"])

    def test_20_concurrent_requests_fetch_robots_once_and_other_origin_not_blocked(self):
        """같은 출처 동시 요청 20개에 robots 조회 정확히 1번, 다른 출처는 서로 기다리지 않음."""
        started_slow = threading.Event()
        release_slow = threading.Event()

        def handle_a(path, ua, cookie):
            if path == "/robots.txt":
                started_slow.set()
                release_slow.wait(timeout=3.0)
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        def handle_b(path, ua, cookie):
            if path == "/robots.txt":
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle_a) as srv_a, _FakeServer(handle_b) as srv_b:
            cfg = self._cfg()
            with concurrent.futures.ThreadPoolExecutor(max_workers=21) as ex:
                futs_a = [ex.submit(core.read, cfg, f"{srv_a.base}/p/{i}") for i in range(20)]
                self.assertTrue(started_slow.wait(timeout=2.0))
                # srv_a의 robots.txt가 멈춰 있는 동안에도 srv_b는 기다리지 않고 바로 완료해야 함
                t0 = time.monotonic()
                res_b = core.read(cfg, f"{srv_b.base}/fast")
                self.assertEqual(res_b["result_status"], verdict.STATUS_SAME)
                self.assertLess(time.monotonic() - t0, 1.5)
                release_slow.set()
                results_a = [f.result(timeout=10.0) for f in futs_a]
            self.assertEqual(len(results_a), 20)
            self.assertTrue(all(r["result_status"] == verdict.STATUS_SAME for r in results_a))
            self.assertEqual(srv_a.paths().count("/robots.txt"), 1)
            self.assertEqual(srv_b.paths().count("/robots.txt"), 1)

    def test_fetcher_exception_releases_origin_lock_for_waiters(self):
        """먼저 조회하던 쪽이 예외(policy.Denied)로 끝나도 기다리던 쪽이 멈추지 않는다."""
        calls = 0
        orig_fetch = robots._fetch_policy

        def flaky_fetch(robots_url, **kw):
            nonlocal calls
            calls += 1
            if calls == 1:
                time.sleep(0.05)
                raise policy.Denied("simulated denied")
            return robots.RobotsPolicy.allow_all()

        with mock.patch.object(robots, "_fetch_policy", side_effect=flaky_fetch):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                f1 = ex.submit(robots.check_allowed, "http://127.0.0.1:18080/a")
                f2 = ex.submit(robots.check_allowed, "http://127.0.0.1:18080/b")
                outcomes = []
                for f in (f1, f2):
                    try:
                        f.result(timeout=3.0)
                        outcomes.append("ok")
                    except policy.Denied:
                        outcomes.append("denied")
            self.assertEqual(sorted(outcomes), ["denied", "ok"])

    def test_unreachable_robots_cached_for_10_minutes_only(self):
        """5xx 조회 실패(robots_unreachable)는 600초(10분)만 기억하고 만료 후 재조회한다."""
        state = {"robots_status": 500}

        def handle(path, ua, cookie):
            if path == "/robots.txt":
                if state["robots_status"] == 500:
                    return 500, [("Content-Type", "text/plain")], b"err"
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nAllow: /\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        fake_now = [1000.0]
        with _FakeServer(handle) as srv, mock.patch("acollect.robots.time.monotonic", side_effect=lambda: fake_now[0]):
            cfg = self._cfg()
            # t=1000: 500 -> robots_unreachable (본문 요청 0번)
            with self.assertRaises(core.AllEnginesFailed) as ctx1:
                core.read(cfg, f"{srv.base}/page")
            self.assertEqual(ctx1.exception.reason, "robots_unreachable")
            self.assertEqual(srv.paths(), ["/robots.txt"])

            # t=1599 (+599초): 서버가 200으로 복구됐더라도 10분 이내이므로 캐시 유지, 재조회 없음
            state["robots_status"] = 200
            fake_now[0] = 1599.0
            with self.assertRaises(core.AllEnginesFailed) as ctx2:
                core.read(cfg, f"{srv.base}/page")
            self.assertEqual(ctx2.exception.reason, "robots_unreachable")
            self.assertEqual(srv.paths().count("/robots.txt"), 1)

            # t=1601 (+601초): 10분 만료 -> 재조회 후 정상
            fake_now[0] = 1601.0
            res = core.read(cfg, f"{srv.base}/page")
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)
            self.assertEqual(srv.paths().count("/robots.txt"), 2)

    def test_many_stars_rule_fast_on_fake_server(self):
        """별표(*)가 많은 robots.txt 규칙에도 멈추지 않고 1초 미만으로 판정한다."""
        evil_rule = ("/" + "a*" * 200 + "b$").encode("utf-8")

        def handle(path, ua, cookie):
            if path == "/robots.txt":
                return 200, [("Content-Type", "text/plain")], b"User-agent: *\nDisallow: " + evil_rule + b"\n"
            return 200, [("Content-Type", "text/html; charset=utf-8")], _LONG_ARTICLE

        with _FakeServer(handle) as srv:
            t0 = time.monotonic()
            res = core.read(self._cfg(), f"{srv.base}/" + "a" * 1000)
            self.assertEqual(res["result_status"], verdict.STATUS_SAME)
            self.assertLess(time.monotonic() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()
