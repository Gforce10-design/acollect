"""CJK 문장 경계(。、)에서 나누기, 겹친 사전의 칸 이름, 공급자별 주소 칸."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from acollect import adapters, config, core, netguard, store, transport
from acollect.adapters import searchers
from acollect.providers.research import scholarly

from url_shapes import ORDINARY


class TestCjkSplitAndNestedKeys(unittest.TestCase):
    def test_01_cjk_boundary_with_korean_path_and_fake_sig(self):
        """한글 경로 + 가짜 sig + 。/、 + 다음 문장 또는 다음 링크 모두 보존되고 가짜 값은 사라진다."""
        c1 = netguard.sanitize_text("https://ex.com/한글?sig=FAKE1。다음 문장입니다")
        self.assertEqual(c1, "[링크: ex.com]。다음 문장입니다")
        self.assertNotIn("FAKE1", c1)

        c2 = netguard.sanitize_text("https://ex.com/한글?sig=FAKE1。https://next.example/doc?token=FAKE2")
        self.assertEqual(c2, "[링크: ex.com]。[링크: next.example]")
        self.assertNotIn("FAKE1", c2)
        self.assertNotIn("FAKE2", c2)

        c3 = netguard.sanitize_text("https://ex.com/한글?signature=FAKE3、次リンクhttps://b.example/p")
        self.assertEqual(c3, "[링크: ex.com]、次リンク[링크: b.example]")
        self.assertNotIn("FAKE3", c3)

        # 2회 멱등성
        for out in (c1, c2, c3):
            self.assertEqual(netguard.sanitize_text(out), out)

    def test_02_nested_links_locations_source_and_openalex_ids_map(self):
        """links·locations·source 묶음 안의 주소 칸은 유지되고 title·summary·error는 호스트만 남는다. OpenAlex ids는 안쪽 전부 주소."""
        sample = {
            "links": {
                "self": "https://zenodo.org/api/files/1?token=S1",
                "href": "https://zenodo.org/record/1/files/a.pdf",
                "title": "https://example.org/secret/path?sig=FAKE_T",
                "summary": "https://example.org/a 뒤 요약",
            },
            "locations": [
                {
                    "pdf_url": "https://repo.org/p.pdf",
                    "landing": "https://repo.org/landing",
                    "title": "https://repo.org/doc/title-url",
                    "error": "https://repo.org/err?sig=FAKE_E 실패",
                }
            ],
            "source": {
                "url": "https://api.openalex.org/sources/S1",
                "title": "https://example.org/source-title-url",
            },
            "ids": {
                "openalex": "https://openalex.org/W12345",
                "doi": "https://doi.org/10.1000/xyz",
                "custom_repo": "https://custom.repo.org/item/99?api_key=S2",
                "pmid": "12345678",
            },
            "markdown": "# 원문\nhttps://example.org/keep?x=1",
        }
        cleaned = netguard.sanitize_payload(sample)
        # 주소 칸은 온전한 URL 유지(민감 쿼리만 REDACTED)
        self.assertEqual(cleaned["links"]["self"], "https://zenodo.org/api/files/1?token=REDACTED")
        self.assertEqual(cleaned["links"]["href"], "https://zenodo.org/record/1/files/a.pdf")
        self.assertEqual(cleaned["locations"][0]["pdf_url"], "https://repo.org/p.pdf")
        self.assertEqual(cleaned["locations"][0]["landing"], "https://repo.org/landing")
        self.assertEqual(cleaned["source"]["url"], "https://api.openalex.org/sources/S1")
        # OpenAlex ids 묶음 안쪽은 키 이름과 무관하게 주소 유지
        self.assertEqual(cleaned["ids"]["openalex"], "https://openalex.org/W12345")
        self.assertEqual(cleaned["ids"]["doi"], "https://doi.org/10.1000/xyz")
        self.assertEqual(cleaned["ids"]["custom_repo"], "https://custom.repo.org/item/99?api_key=REDACTED")
        self.assertEqual(cleaned["ids"]["pmid"], "12345678")
        # 묶음 안의 문장 칸(title·summary·error)은 호스트만 남음
        self.assertEqual(cleaned["links"]["title"], "[링크: example.org]")
        self.assertEqual(cleaned["links"]["summary"], "[링크: example.org] 뒤 요약")
        self.assertEqual(cleaned["locations"][0]["title"], "[링크: repo.org]")
        self.assertEqual(cleaned["locations"][0]["error"], "[링크: repo.org] 실패")
        self.assertEqual(cleaned["source"]["title"], "[링크: example.org]")
        # markdown 원문 보존 + 2회 멱등성
        self.assertEqual(cleaned["markdown"], sample["markdown"])
        self.assertEqual(netguard.sanitize_payload(cleaned), cleaned)

    def test_03_search_response_and_store_parity_with_cjk_and_nested_fields(self):
        """검색 응답과 보관본의 건수·url·제목·요약이 일치한다."""
        payload = json.dumps({
            "results": [
                {
                    "title": "https://ex.com/한글?sig=FAKE1。다음 제목",
                    "url": "https://example.org/doc/1?sig=S1#frag",
                    "content": "https://ex.com/경로?session=FAKE2。https://b.example/ok",
                    "engines": ["b"],
                },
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
                self.assertEqual(out["results"][0]["url"], "https://example.org/doc/1?sig=REDACTED")
                self.assertEqual(out["results"][0]["title"], "[링크: ex.com]。다음 제목")
                self.assertEqual(out["results"][0]["snippet"], "[링크: ex.com]。[링크: b.example]")
                row = st.db.execute("SELECT md_path FROM items WHERE kind='find' ORDER BY id DESC LIMIT 1").fetchone()
                stored = json.loads(Path(row[0]).read_text(encoding="utf-8"))
                self.assertEqual(stored, out["results"])
            finally:
                st.close()
                adapters.REGISTRY["search"].pop("_t_find", None)

    def test_04_provider_contracts_and_ordinary_urls_keep_url_fields_intact(self):
        """공급자 계약의 주소 칸과 흔한 모양의 주소가 호스트로 줄지 않는다."""
        for prov in scholarly.PROVIDERS:
            cleaned = netguard.sanitize_payload({k: v for k, v in prov.items() if k != "run"})
            self.assertTrue(cleaned["source"].startswith("https://"), f"provider source shrunk: {cleaned['source']}")
            self.assertTrue(cleaned["policy"]["source"].startswith("https://"), f"policy source shrunk: {cleaned['policy']['source']}")
        for u in ORDINARY:
            self.assertEqual(netguard.sanitize_payload({"url": u})["url"], netguard.sanitize_url(u))


if __name__ == "__main__":
    unittest.main(verbosity=2)
