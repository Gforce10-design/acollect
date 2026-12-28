"""구분자 보존, 비ASCII 주소 축약, 주소 칸(URL_KEYS)의 온전한 주소."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from acollect import adapters, config, core, netguard, store, transport
from acollect.adapters import searchers
from acollect.providers.research import scholarly


class TestDelimiterAndUrlKeys(unittest.TestCase):
    def test_01_non_ascii_delimiters_and_url_titled_fields(self):
        """(한글 도메인·한글 경로, 쉼표로 붙은 주소 둘, 세미콜론 뒤 상태, 주소만 있는 제목, 주소로 시작하는 요약)."""
        # 1) 한글 경로 + sig=
        c_ko_path = netguard.sanitize_text("https://ex.com/한글?sig=FAKE1")
        self.assertEqual(c_ko_path, "[링크: ex.com]")
        self.assertNotIn("FAKE1", c_ko_path)
        self.assertNotIn("한글", c_ko_path)

        # 2) 한글 도메인 + signature=
        c_ko_host = netguard.sanitize_text("https://한글.kr/x?signature=FAKE3")
        self.assertTrue(c_ko_host.startswith("[링크: xn--") and c_ko_host.endswith(".kr]"), c_ko_host)
        self.assertNotIn("FAKE3", c_ko_host)

        # 3) 쉼표로 붙은 주소 둘
        c_comma = netguard.sanitize_text("https://a.example/p?sig=F1,https://b.example/q?session=F2")
        self.assertEqual(c_comma, "[링크: a.example],[링크: b.example]")
        self.assertNotIn("F1", c_comma)
        self.assertNotIn("F2", c_comma)

        # 4) 세미콜론 뒤 상태 보존 + 세미콜론 뒤 민감 키 가림
        c_semi_state = netguard.sanitize_text("https://ex.com/a?sig=F1;status=ok")
        self.assertEqual(c_semi_state, "[링크: ex.com];status=ok")
        c_semi_secret = netguard.sanitize_text("https://ex.com/a;sig=FAKE_SEMI")
        self.assertEqual(c_semi_secret, "[링크: ex.com];sig=REDACTED")
        self.assertNotIn("FAKE_SEMI", c_semi_secret)

        # 5) 일본어 구두점(。、) 뒤 문장 보존
        c_jp = netguard.sanitize_text("見る https://ex.com/a。次 끝")
        self.assertEqual(c_jp, "見る [링크: ex.com]。次 끝")

        # 6) 주소만 있는 제목·주소로 시작하는 요약은 URL_KEYS가 아니므로 sanitize_text 적용
        payload = netguard.sanitize_payload({
            "url": "https://example.org/doc?api_key=S1#frag",
            "title": "https://example.org/secret/path?sig=FAKE_T",
            "snippet": "https://example.org/a 뒤 설명 문장입니다",
            "markdown": "# 원문\nhttps://example.org/keep?x=1",
        })
        self.assertEqual(payload["url"], "https://example.org/doc?api_key=REDACTED")
        self.assertEqual(payload["title"], "[링크: example.org]")
        self.assertEqual(payload["snippet"], "[링크: example.org] 뒤 설명 문장입니다")
        self.assertEqual(payload["markdown"], "# 원문\nhttps://example.org/keep?x=1")

    def test_02_all_sensitive_query_keys_after_non_ascii_and_semicolon_and_idempotent(self):
        """SENSITIVE_QUERY_KEYS 모든 이름을 비ASCII 경로 뒤와 세미콜론 뒤에 붙인 경우 가짜 값 미잔존 + 2회 멱등성."""
        for idx, key in enumerate(sorted(netguard.SENSITIVE_QUERY_KEYS)):
            fake1, fake2 = f"FAKE_NA_{idx}", f"FAKE_SC_{idx}"
            raw1 = f"참고 https://ex.com/한글경로?{key}={fake1} 끝"
            raw2 = f"참고 https://ex.com/a;{key}={fake2} 끝"
            for raw, fake in ((raw1, fake1), (raw2, fake2)):
                once = netguard.sanitize_text(raw)
                twice = netguard.sanitize_text(once)
                self.assertNotIn(fake, once, f"leaked {fake!r} for key={key} -> {once!r}")
                self.assertEqual(once, twice, f"not idempotent for key={key}")

    def test_03_all_provider_url_keys_keep_full_urls(self):
        """연구 공급원(OpenAlex·Unpaywall·Crossref·EuropePMC)·OA·검색·읽기·보관의 주소 칸이 호스트로 줄지 않고 온전한 URL을 유지한다."""
        oa_sample = scholarly.pick_openalex({
            "title": "Paper https://ex.com/t",
            "publication_year": 2024,
            "type": "article",
            "doi": "https://doi.org/10.1000/xyz",
            "ids": {"openalex": "https://openalex.org/W12345", "doi": "https://doi.org/10.1000/xyz"},
            "open_access": {"is_oa": True, "oa_status": "gold", "oa_url": "https://repo.org/p.pdf?token=S1"},
            "locations": [{
                "source": {"display_name": "Nature"},
                "is_oa": True,
                "pdf_url": "https://repo.org/p.pdf",
                "landing_page_url": "https://repo.org/landing",
                "license": "cc-by",
                "version": "publishedVersion",
            }],
        })
        c_oa = netguard.sanitize_payload(oa_sample)
        self.assertEqual(c_oa["doi"], "https://doi.org/10.1000/xyz")
        self.assertEqual(c_oa["ids"]["openalex"], "https://openalex.org/W12345")
        self.assertEqual(c_oa["ids"]["doi"], "https://doi.org/10.1000/xyz")
        self.assertEqual(c_oa["oa_url"], "https://repo.org/p.pdf?token=REDACTED")
        self.assertEqual(c_oa["locations"][0]["pdf_url"], "https://repo.org/p.pdf")
        self.assertEqual(c_oa["locations"][0]["landing"], "https://repo.org/landing")
        self.assertEqual(c_oa["title"], "Paper [링크: ex.com]")

        up_sample = scholarly.pick_unpaywall({
            "title": "https://ex.com/title-only",
            "year": 2024,
            "journal_name": "J",
            "is_oa": True,
            "oa_status": "green",
            "oa_locations": [{"host_type": "repository", "version": "submittedVersion", "license": "cc-by",
                              "url_for_pdf": "https://arxiv.org/pdf/2401.00001.pdf",
                              "url_for_landing_page": "https://arxiv.org/abs/2401.00001"}],
        })
        c_up = netguard.sanitize_payload(up_sample)
        self.assertEqual(c_up["title"], "[링크: ex.com]")
        self.assertEqual(c_up["locations"][0]["pdf_url"], "https://arxiv.org/pdf/2401.00001.pdf")
        self.assertEqual(c_up["locations"][0]["landing"], "https://arxiv.org/abs/2401.00001")

        cr_sample = scholarly.pick_crossref({
            "message": {
                "title": ["Crossref Paper"],
                "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
            }
        })
        c_cr = netguard.sanitize_payload(cr_sample)
        self.assertEqual(c_cr["license"], ["https://creativecommons.org/licenses/by/4.0/"])

        # links 하위 주소 및 POLICY source 주소
        c_misc = netguard.sanitize_payload({
            "final_url": "https://example.org/final",
            "source": "https://help.openalex.org/api/authentication/",
            "links": {"self": "https://zenodo.org/api/files/1"},
            "dropped_invalid_urls": ["http://[::1]/x"],
        })
        self.assertEqual(c_misc["final_url"], "https://example.org/final")
        self.assertEqual(c_misc["source"], "https://help.openalex.org/api/authentication/")
        self.assertEqual(c_misc["links"]["self"], "https://zenodo.org/api/files/1")
        self.assertEqual(c_misc["dropped_invalid_urls"], [netguard.INVALID_URL_PLACEHOLDER])

    def test_04_search_response_and_store_count_and_urls_match_with_url_titles(self):
        """주소가 제목·요약에 들어간 검색에서도 응답과 보관본의 건수·url이 일치하고 제목·요약은 호스트 축약된다."""
        payload = json.dumps({
            "results": [
                {"title": "https://ex.com/한글?sig=FAKE1", "url": "https://example.org/1?sig=S1#f",
                 "content": "https://ex.com/a;status=ok 뒤 설명", "engines": ["b"]},
            ],
            "unresponsive_engines": [],
        }).encode()
        req = lambda u, **kw: transport.TransportResponse(u, u, 200, payload, "application/json", {}, False)
        cfg = config.load()
        cfg.search_min_interval = 0.0
        adapters.REGISTRY["search"]["_t_find"] = lambda q, **kw: searchers.search_searxng(q, requester=req, **kw)
        with tempfile.TemporaryDirectory() as td:
            st = store.Store(Path(td))
            try:
                cfg.search_engines = ["_t_find"]
                out = core.find(cfg, "mixed", limit=5, store=st)
                self.assertEqual(len(out["results"]), 1)
                self.assertEqual(out["results"][0]["url"], "https://example.org/1?sig=REDACTED")
                self.assertEqual(out["results"][0]["title"], "[링크: ex.com]")
                self.assertEqual(out["results"][0]["snippet"], "[링크: ex.com];status=ok 뒤 설명")
                row = st.db.execute("SELECT md_path FROM items WHERE kind='find' ORDER BY id DESC LIMIT 1").fetchone()
                stored = json.loads(Path(row[0]).read_text(encoding="utf-8"))
                self.assertEqual(len(stored), len(out["results"]))
                self.assertEqual([r["url"] for r in stored], [r["url"] for r in out["results"]])
            finally:
                st.close()
                adapters.REGISTRY["search"].pop("_t_find", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
