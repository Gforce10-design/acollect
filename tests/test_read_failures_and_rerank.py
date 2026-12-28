"""비정상 본문 검사, 검색 결과 다시 세우기, 실패를 성공이라 하지 않기."""
from __future__ import annotations

import unittest

from acollect import adapters, config, core, netguard, verdict


class TestQualityAndFixesV2(unittest.TestCase):
    def setUp(self):
        self._orig_resolve = netguard._resolve_ips
        netguard._resolve_ips = lambda host, port, resolver=None: ["93.184.216.34"]

    def tearDown(self):
        netguard._resolve_ips = self._orig_resolve
    def test_01_looks_unusable_extract_catches_soft_block_shell_and_error(self):
        self.assertIsNotNone(adapters.looks_unusable_extract("Cookies must be enabled to view this page.", b"", 200))
        self.assertIsNotNone(adapters.looks_unusable_extract("잠시만 기다려주세요.\n본문 선택", b"<html><iframe src='v.do'></iframe></html>", 200))
        self.assertIsNotNone(adapters.looks_unusable_extract("The server encountered an internal error", b"", 500))
        self.assertIsNotNone(adapters.looks_unusable_extract("404 Page not found", b"", 200))
        # 정상 긴 본문은 None
        self.assertIsNone(adapters.looks_unusable_extract("정상적인 논문 본문 내용입니다. " * 100, b"", 200))

    def test_02_rerank_search_results_boosts_official_exact_match_over_serp(self):
        q = "山田館長 記者会見 2031年4月10日 全文 書き起こし"
        raw = [
            {"title": "「青葉 新聞 全文」の検索結果 - 見本ニュース", "url": "https://news.example.net/search?p=test", "snippet": "検索結果"},
            {"title": "unrelated pdf", "url": "https://example.org/doc.pdf", "snippet": "nothing"},
            {"title": "【記者会見】山田館長（4月10日分） : 青葉図書館 Aoba Library", "url": "https://www.example.com/about/press/kaiken_2031/kk310411a.htm", "snippet": "山田館長 記者会見 4月10日 全文"},
        ]
        ranked = core._rerank_search_results(q, raw)
        self.assertIn("www.example.com", ranked[0]["url"])

    def test_03_soft_block_escalates_to_next_engine_or_fails_closed(self):
        cfg = config.load()
        cfg.fetch_engines = ["fake_softblock"]

        def fake_soft(url, timeout, max_bytes, deny_hosts=()):
            return adapters.FetchResult(url, url, 200, b"<html><body><p>Cookies must be enabled.</p></body></html>", "text/html", "fake_softblock")

        adapters.REGISTRY["fetch"]["fake_softblock"] = fake_soft
        try:
            with self.assertRaises(core.AllEnginesFailed):
                core.read(cfg, "https://example.org/test", store=None)
        finally:
            adapters.REGISTRY["fetch"].pop("fake_softblock", None)

    def test_04_no_fake_success_for_410_500_loading_and_short_valid_passes(self):
        """HTTP 410 gone / HTTP 500 / HTTP 200 loading... 전부 실패(CLI rc=4, MCP 예외, store status!=ok), 정상 짧은 보도자료(301자) 통과."""
        import sqlite3, tempfile
        from pathlib import Path
        from acollect import cli, mcp_server
        from acollect.store import Store

        def _latest_status(store_dir: Path, src_url: str) -> str:
            db = next(p for p in store_dir.iterdir() if p.suffix in (".sqlite", ".sqlite3", ".db"))
            with sqlite3.connect(str(db)) as c:
                row = c.execute("SELECT status FROM items WHERE source=? ORDER BY id DESC LIMIT 1", (src_url,)).fetchone()
                return row[0] if row else ""

        bad_cases = [
            ("fake_410", 410, b"<html><body><p>gone</p></body></html>", verdict.STATUS_ORIGIN_ERROR),
            ("fake_500", 500, b"<html><body><p>500 internal server error</p></body></html>", verdict.STATUS_ORIGIN_ERROR),
            ("fake_load", 200, b"<html><body><p>loading...</p></body></html>", verdict.STATUS_TOOL_ERROR),
        ]
        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "store"
            st = Store(st_dir)
            try:
                for eng, code, body, exp_status in bad_cases:
                    cfg = config.load()
                    cfg.fetch_engines = [eng]
                    cfg.store_root = st_dir
                    adapters.REGISTRY["fetch"][eng] = (lambda c=code, b=body, e=eng: lambda u, t, m, deny_hosts=(): adapters.FetchResult(u, u, c, b, "text/html", e))()
                    try:
                        # 1) core.read raises AllEnginesFailed & store records failure status 
                        with self.assertRaises(core.AllEnginesFailed) as ctx:
                            core.read(cfg, f"https://example.org/{eng}", store=st)
                        self.assertEqual(ctx.exception.result_status, exp_status)
                        self.assertEqual(_latest_status(st_dir, f"https://example.org/{eng}"), exp_status)
                        # 2) MCP call returns structured failure dict with identical 6-state result_status
                        mcp_out = mcp_server.call("read_page", {"url": f"https://example.org/{eng}"}, cfg)
                        self.assertFalse(mcp_out["ok"])
                        self.assertEqual(mcp_out["result_status"], exp_status)
                        # 3) CLI returns rc=4 and failure result_status
                        orig_load = config.load
                        config.load = lambda _p=None, _cfg=cfg: _cfg
                        try:
                            rc, out = cli.run(["--no-store", "read", f"https://example.org/{eng}"])
                            self.assertEqual(rc, 4)
                            self.assertEqual(out["result_status"], exp_status)
                        finally:
                            config.load = orig_load
                    finally:
                        adapters.REGISTRY["fetch"].pop(eng, None)

                # 4) 정상 짧은 보도자료(약 250~301자, HTTP 200) -> 성공
                short_press = (
                    "2031년 4월 10일 보도자료: 푸른시 도서관은 오늘 운영위원회를 열고 야간 개관 시간을 지금처럼 유지하기로 결정했다. "
                    "올해 대출 권수는 어린이 책과 여행 책을 찾는 사람이 늘면서 조금씩 많아질 것으로 보인다. "
                    "새 책장은 다음 달까지 2층 열람실에 놓이며 옮기는 동안에는 1층 자리만 쓸 수 있을 예정이다. "
                    "자세한 회의 내용은 도서관 게시판에서 확인할 수 있다."
                )
                self.assertGreaterEqual(len(short_press), 200)
                self.assertLess(len(short_press), 400)
                cfg_ok = config.load()
                cfg_ok.fetch_engines = ["fake_short_ok"]
                adapters.REGISTRY["fetch"]["fake_short_ok"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
                    u, u, 200, f"<html><body><article><p>{short_press}</p></article></body></html>".encode("utf-8"), "text/html", "fake_short_ok"
                )
                try:
                    res = core.read(cfg_ok, "https://example.org/short-press", store=st)
                    self.assertEqual(res["status"], 200)
                    self.assertEqual(res["result_status"], verdict.STATUS_SAME)
                    self.assertIn("보도자료", res["markdown"])
                    self.assertEqual(_latest_status(st_dir, "https://example.org/short-press"), verdict.STATUS_SAME)
                finally:
                    adapters.REGISTRY["fetch"].pop("fake_short_ok", None)
            finally:
                st.close()

    def test_05_long_404_page_always_fails_closed(self):
        """본문이 길어도 HTTP 400 이상이면 반드시 실패."""
        import sqlite3, tempfile
        from pathlib import Path
        from acollect import cli, mcp_server
        from acollect.store import Store

        long_404_text = ("Example company menu navigation overview press releases events presentations " * 130).strip()
        self.assertGreater(len(long_404_text), 8000)
        long_404_html = f"<html><body><nav>{long_404_text}</nav></body></html>".encode("utf-8")

        self.assertEqual(adapters.looks_unusable_extract(long_404_text, long_404_html, 404), "http_404")
        self.assertEqual(adapters.looks_unusable_extract(long_404_text, long_404_html, 410), "http_410")

        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "store"
            st = Store(st_dir)
            cfg = config.load()
            cfg.fetch_engines = ["fake_long_404"]
            cfg.store_root = st_dir
            adapters.REGISTRY["fetch"]["fake_long_404"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
                u, u, 404, long_404_html, "text/html", "fake_long_404"
            )
            try:
                with self.assertRaises(core.AllEnginesFailed) as ctx:
                    core.read(cfg, "https://example.org/long-404", store=st)
                self.assertEqual(ctx.exception.result_status, verdict.STATUS_ORIGIN_ERROR)
                db = next(p for p in st_dir.iterdir() if p.suffix in (".sqlite", ".sqlite3", ".db"))
                with sqlite3.connect(str(db)) as c:
                    row = c.execute("SELECT status FROM items WHERE source=? ORDER BY id DESC LIMIT 1", ("https://example.org/long-404",)).fetchone()
                self.assertEqual(row[0], verdict.STATUS_ORIGIN_ERROR)
                mcp_out = mcp_server.call("read_page", {"url": "https://example.org/long-404"}, cfg)
                self.assertFalse(mcp_out["ok"])
                self.assertEqual(mcp_out["result_status"], verdict.STATUS_ORIGIN_ERROR)
                orig_load = config.load
                config.load = lambda _p=None, _cfg=cfg: _cfg
                try:
                    rc, out = cli.run(["--no-store", "read", "https://example.org/long-404"])
                    self.assertEqual(rc, 4)
                    self.assertEqual(out["result_status"], verdict.STATUS_ORIGIN_ERROR)
                finally:
                    config.load = orig_load
            finally:
                adapters.REGISTRY["fetch"].pop("fake_long_404", None)
                st.close()

    def test_06_iframe_short_normal_article_escalates_and_returns_partial(self):
        """iframe은 다음 엔진 승격 사유로만 쓰고, 로딩·차단 문구가 없으면 실패가 아니라 「일부만 읽음 가능」으로 반환."""
        import sqlite3, tempfile
        from pathlib import Path
        from acollect.store import Store

        short_article = (
            "青葉通信 2031年4月10日 見本記事: 青葉市立図書館は10日の運営会議で、"
            "一度に借りられる本の数をこれまでの5冊程度から10冊程度へと増やすことを決めた。"
            "利用者の声にこたえた措置で、山田花子館長は午後の説明会で夜間開館の継続を改めて説明した。"
            "この発表を受けて窓口には多くの人が並び、駅前の分館では絵本の棚が昼過ぎに空になった。"
            "近くの学校や書店の催しへの影響も注目されている。"
        )
        self.assertGreater(len(short_article), 150)
        self.assertLess(len(short_article), 500)
        html_with_iframe = f"<html><body><article><p>{short_article}</p></article><iframe src='https://ads.example.com/frame'></iframe></body></html>".encode("utf-8")

        self.assertIsNone(adapters.looks_unusable_extract(short_article, html_with_iframe, 200))
        reason, hint = adapters.looks_partial_extract(short_article, html_with_iframe, "https://news.example.com/articles/a100.html")
        self.assertEqual(reason, "iframe_short_body")
        self.assertIsNone(hint)

        called: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "store"
            st = Store(st_dir)
            cfg = config.load()
            cfg.fetch_engines = ["fake_if1", "fake_if2"]
            cfg.store_root = st_dir
            adapters.REGISTRY["fetch"]["fake_if1"] = lambda u, t, m, deny_hosts=(): (
                called.append("fake_if1") or adapters.FetchResult(u, u, 200, html_with_iframe, "text/html", "fake_if1")
            )
            adapters.REGISTRY["fetch"]["fake_if2"] = lambda u, t, m, deny_hosts=(): (
                called.append("fake_if2") or adapters.FetchResult(u, u, 200, html_with_iframe, "text/html", "fake_if2")
            )
            try:
                res = core.read(cfg, "https://news.example.com/articles/a100.html", store=st)
                # iframe으로 인해 다음 엔진까지 승격 시도했는지 확인
                self.assertEqual(called, ["fake_if1", "fake_if2"])
                self.assertTrue(res.get("partial"))
                self.assertEqual(res.get("partial_notice"), "일부만 읽음 가능")
                self.assertEqual(res.get("partial_reason"), "iframe_short_body")
                self.assertIn("青葉市立図書館", res["markdown"])
                db = next(p for p in st_dir.iterdir() if p.suffix in (".sqlite", ".sqlite3", ".db"))
                with sqlite3.connect(str(db)) as c:
                    row = c.execute("SELECT status FROM items WHERE source=? ORDER BY id DESC LIMIT 1", ("https://news.example.com/articles/a100.html",)).fetchone()
                self.assertEqual(row[0], verdict.STATUS_PARTIAL)
            finally:
                adapters.REGISTRY["fetch"].pop("fake_if1", None)
                adapters.REGISTRY["fetch"].pop("fake_if2", None)
                st.close()

    def test_07_toc_only_dart_returns_partial_with_official_hint(self):
        """DART 목차만 있는 화면은 일부만 읽음이고, 공식 API를 안내한다."""
        dart_toc = (
            "가나다전자 현재목차 전체문서 선택 검색 이전 다음\n"
            "* 본문 +본문선택+ 2030.01.02 분기보고서\n"
            "* 첨부 +첨부선택+\n"
            "* 직전 정기보고서 바로가기 2029.08.14 반기보고서\n"
            "* 문서 선택 본문문서선택\n"
        ) * 8
        dart_html = f"<html><body><div id='toc'>{dart_toc}</div><iframe src='viewer.do'></iframe></body></html>".encode("utf-8")
        url = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20300101000001"
        reason, hint = adapters.looks_partial_extract(dart_toc, dart_html, url)
        self.assertEqual(reason, "toc_only_dart")
        self.assertIsNotNone(hint)
        self.assertIn("OpenDART", hint)

        cfg = config.load()
        cfg.fetch_engines = ["fake_dart"]
        adapters.REGISTRY["fetch"]["fake_dart"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
            u, u, 200, dart_html, "text/html", "fake_dart"
        )
        try:
            res = core.read(cfg, url, store=None)
            self.assertTrue(res.get("partial"))
            self.assertEqual(res.get("partial_notice"), "일부만 읽음 가능")
            self.assertEqual(res.get("partial_reason"), "toc_only_dart")
            self.assertIn("OpenDART", res.get("hint", ""))
        finally:
            adapters.REGISTRY["fetch"].pop("fake_dart", None)

    def test_08_short_30_char_loses_to_longer_iframe_400_both_orders(self):
        """min_chars 미만 30자 화면이 400자 iframe 기사를 이기면 안 된다(엔진 순서 양방향 검증 + 짧은 결과 partial 표시)."""
        short30 = "Short notice header only."
        iframe400 = (
            "青葉通信 2031年4月10日 見本記事: 青葉市立図書館は10日の運営会議で、"
            "一度に借りられる本の数をこれまでの5冊程度から10冊程度へと増やすことを決めた。"
            "利用者の声にこたえた措置で、山田花子館長は午後の説明会で夜間開館の継続を改めて説明した。"
            "この発表を受けて窓口には多くの人が並び、駅前の分館では絵本の棚が昼過ぎに空になった。"
            "近くの学校や書店の催しへの影響も注目されている。"
        )
        html_30 = f"<html><body><p>{short30}</p></body></html>".encode("utf-8")
        html_400 = f"<html><body><article><p>{iframe400}</p></article><iframe src='https://ads.example.com'></iframe></body></html>".encode("utf-8")

        adapters.REGISTRY["fetch"]["fake_s30"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(u, u, 200, html_30, "text/html", "fake_s30")
        adapters.REGISTRY["fetch"]["fake_if400"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(u, u, 200, html_400, "text/html", "fake_if400")
        try:
            for order in (["fake_s30", "fake_if400"], ["fake_if400", "fake_s30"]):
                cfg = config.load()
                cfg.fetch_engines = order
                res = core.read(cfg, "https://example.org/order-test", store=None)
                self.assertEqual(res["engine"], "fake_if400", f"failed for order={order}")
                self.assertTrue(res.get("partial"))
                self.assertEqual(res.get("partial_notice"), "일부만 읽음 가능")
                self.assertEqual(res.get("partial_reason"), "iframe_short_body")

            # 모두 min_chars 미만(iframe 없음)이면 더 긴 쪽을 고르고 짧다는 표시(short_body)를 남긴다
            short120 = "짧은 안내 문구지만 30자보다는 훨씬 긴 본문 요약입니다. " * 3
            html_120 = f"<html><body><p>{short120}</p></body></html>".encode("utf-8")
            adapters.REGISTRY["fetch"]["fake_s120"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(u, u, 200, html_120, "text/html", "fake_s120")
            try:
                cfg2 = config.load()
                cfg2.fetch_engines = ["fake_s30", "fake_s120"]
                res2 = core.read(cfg2, "https://example.org/all-short", store=None)
                self.assertEqual(res2["engine"], "fake_s120")
                self.assertTrue(res2.get("partial"))
                self.assertEqual(res2.get("partial_notice"), "일부만 읽음 가능")
                self.assertEqual(res2.get("partial_reason"), "short_body")
            finally:
                adapters.REGISTRY["fetch"].pop("fake_s120", None)
        finally:
            adapters.REGISTRY["fetch"].pop("fake_s30", None)
            adapters.REGISTRY["fetch"].pop("fake_if400", None)

    def test_09_godaddy_parked_domain_rejected_but_quoting_article_passes(self):
        """GoDaddy 주차 화면은 실패(origin_error)로 거르고, 그 문구를 인용한 정상 기사는 통과."""
        parked_text = (
            "old-company.example\nis parked free, courtesy of GoDaddy.com.\n"
            "Get This Domain\nRelated Searches\n* one\n* two\n* three\n"
            "GoDaddy, LLC"
        )
        parked_html = f"<html><body><p>{parked_text}</p></body></html>".encode("utf-8")
        self.assertIsNotNone(adapters.looks_unusable_extract(parked_text, parked_html, 200))

        cfg = config.load()
        cfg.fetch_engines = ["fake_empty", "fake_parked"]
        adapters.REGISTRY["fetch"]["fake_empty"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
            u, u, 200, b"<html><body><script>/* parked */</script></body></html>", "text/html", "fake_empty"
        )
        adapters.REGISTRY["fetch"]["fake_parked"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
            u, u, 200, parked_html, "text/html", "fake_parked"
        )
        try:
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.read(cfg, "https://www.old-company.example", store=None)
            self.assertEqual(ctx.exception.result_status, verdict.STATUS_ORIGIN_ERROR)
        finally:
            adapters.REGISTRY["fetch"].pop("fake_empty", None)
            adapters.REGISTRY["fetch"].pop("fake_parked", None)

        # 같은 문구를 인용한 정상 기사(짧아도/길어도 모두 통과)
        quoting_article = (
            "보도 기사: 최근 바이오 기업들의 구 도메인이 만료되면서 접속 시 "
            "'is parked free, courtesy of GoDaddy.com' 같은 주차 안내 문구가 뜨는 사례가 늘고 있다. "
            "보안 전문가들은 이 문구가 뜨는 도메인은 공식 IR 페이지가 아니므로 투자자들이 유의해야 한다고 설명했다. "
            "회사 공식 공시는 거래소 전자공시시스템이나 신규 공식 도메인을 통해 확인하는 것이 안전하다."
        )
        quoting_html = f"<html><body><article><p>{quoting_article}</p></article></body></html>".encode("utf-8")
        self.assertIsNone(adapters.looks_unusable_extract(quoting_article, quoting_html, 200))

    def test_10_preview_teaser_marked_partial(self):
        """첫 문단 미리보기(This is a preview. Read the complete article on ...) -> 일부만 읽음."""
        preview_text = (
            "#EXPO31: Acme outlines plan for a quieter kind of garden pump\n"
            "SPRINGFIELD - Acme Pumps said Monday it has reached an agreement with the town...\n"
            "This is a preview. Read the complete article on Example News."
        )
        preview_html = f"<html><body><article><p>{preview_text}</p></article></body></html>".encode("utf-8")
        reason, _ = adapters.looks_partial_extract(preview_text, preview_html, "https://news.example.com/blog/test")
        self.assertEqual(reason, "preview_only")

        cfg = config.load()
        cfg.fetch_engines = ["fake_preview"]
        adapters.REGISTRY["fetch"]["fake_preview"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
            u, u, 200, preview_html, "text/html", "fake_preview"
        )
        try:
            res = core.read(cfg, "https://news.example.com/blog/test", store=None)
            self.assertTrue(res.get("partial"))
            self.assertEqual(res.get("partial_notice"), "일부만 읽음 가능")
            self.assertEqual(res.get("partial_reason"), "preview_only")
        finally:
            adapters.REGISTRY["fetch"].pop("fake_preview", None)

    def test_11_empty_body_fails_closed_and_short_body_stores_partial(self):
        """빈 본문/공백뿐인 본문은 무조건 실패(CLI rc=4·MCP 예외·store status=failed), short_body는 화면·보관 모두 partial 일치."""
        import sqlite3, tempfile
        from pathlib import Path
        from acollect import cli, mcp_server
        from acollect.store import Store

        def _latest_status(store_dir: Path, src_url: str) -> str:
            db = next(p for p in store_dir.iterdir() if p.suffix in (".sqlite", ".sqlite3", ".db"))
            with sqlite3.connect(str(db)) as c:
                row = c.execute("SELECT status FROM items WHERE source=? ORDER BY id DESC LIMIT 1", (src_url,)).fetchone()
                return row[0] if row else ""

        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "store"
            st = Store(st_dir)
            try:
                for eng, raw_html in (
                    ("fake_empty_html", b"<html><body></body></html>"),
                    ("fake_ws_html", b"<html><body>   \n\t  </body></html>"),
                ):
                    cfg = config.load()
                    cfg.fetch_engines = [eng]
                    cfg.store_root = st_dir
                    adapters.REGISTRY["fetch"][eng] = (lambda b=raw_html, e=eng: lambda u, t, m, deny_hosts=(): adapters.FetchResult(u, u, 200, b, "text/html", e))()
                    url = f"https://example.org/{eng}"
                    try:
                        with self.assertRaises(core.AllEnginesFailed) as ctx:
                            core.read(cfg, url, store=st)
                        self.assertEqual(ctx.exception.result_status, verdict.STATUS_TOOL_ERROR)
                        self.assertEqual(_latest_status(st_dir, url), verdict.STATUS_TOOL_ERROR)
                        mcp_out = mcp_server.call("read_page", {"url": url}, cfg)
                        self.assertFalse(mcp_out["ok"])
                        self.assertEqual(mcp_out["result_status"], verdict.STATUS_TOOL_ERROR)
                        orig_load = config.load
                        config.load = lambda _p=None, _cfg=cfg: _cfg
                        try:
                            rc, out = cli.run(["--no-store", "read", url])
                            self.assertEqual(rc, 4)
                            self.assertEqual(out["result_status"], verdict.STATUS_TOOL_ERROR)
                        finally:
                            config.load = orig_load
                    finally:
                        adapters.REGISTRY["fetch"].pop(eng, None)

                # short_body(< min_chars, 비어 있지 않음) -> 화면 partial=True + 보관 status='일부'
                cfg_s = config.load()
                cfg_s.fetch_engines = ["fake_short_text"]
                cfg_s.store_root = st_dir
                adapters.REGISTRY["fetch"]["fake_short_text"] = lambda u, t, m, deny_hosts=(): adapters.FetchResult(
                    u, u, 200, b"<html><body><p>Short valid announcement under 200 chars.</p></body></html>", "text/html", "fake_short_text"
                )
                try:
                    res = core.read(cfg_s, "https://example.org/short-partial", store=st)
                    self.assertTrue(res.get("partial"))
                    self.assertEqual(res.get("result_status"), verdict.STATUS_PARTIAL)
                    self.assertEqual(res.get("partial_notice"), "일부만 읽음 가능")
                    self.assertEqual(res.get("partial_reason"), "short_body")
                    self.assertEqual(_latest_status(st_dir, "https://example.org/short-partial"), verdict.STATUS_PARTIAL)
                finally:
                    adapters.REGISTRY["fetch"].pop("fake_short_text", None)
            finally:
                st.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
