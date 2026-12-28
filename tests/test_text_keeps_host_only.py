"""sanitize_text가 주소를 [링크: 호스트]로 줄이는 것과, 검색 보관 JSON이 깨지지 않는 것."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from acollect import adapters, config, core, netguard, store, transport
from acollect.adapters import searchers

from url_shapes import ORDINARY


class TestHostOnlySanitizeText(unittest.TestCase):
    def test_01_labels_and_userinfo_in_urls_never_leak(self):
        """주소 안의 라벨 값(?api_key=, password: 등)과 user:pass가 출력에 남지 않는다."""
        cases = [
            ("참고 https://u1:p1@ex.com/a?api_key=SYNTH_KEY_1#frag", "SYNTH_KEY_1", "u1", "p1", "[링크: ex.com]"),
            ("오류 password:SYNTH(a)[b] https://u2:p2@ex.org/p?token=SYNTH_TOK", "SYNTH_TOK", "u2", "p2", "[링크: ex.org]"),
            ("헤더 x-api-key:SYNTH_HDR(1) url=https://ex.net/x?secret=SYNTH_SEC", "SYNTH_SEC", "SYNTH_HDR", "(1)", "[링크: ex.net]"),
            ("https://ex.com/a?password=SYNTH_PASS&k=1", "SYNTH_PASS", "password=", "k=1", "[링크: ex.com]"),
        ]
        for raw, *forbidden_and_expected in cases:
            expected_tag = forbidden_and_expected[-1]
            forbidden = forbidden_and_expected[:-1]
            out = netguard.sanitize_text(raw)
            self.assertIn(expected_tag, out, f"missing {expected_tag!r} in {out!r}")
            self.assertNotIn("http://", out)
            self.assertNotIn("https://", out)
            for secret in forbidden:
                self.assertNotIn(secret, out, f"leaked {secret!r} in {out!r}")

    def test_02_tricky_boundaries_produce_no_malformed_destination_url(self):
        """꺾쇠·괄호 마크다운, 일본어 문장 속 주소, IPv6 리터럴 모두 틀린 목적지 주소를 만들지 않는다."""
        cases = [
            ("[문서](<https://ex.com/a#x)>)", "[문서](<[링크: ex.com]"),
            ("[문서](https://ex.com/a_(b)#c!)", "[문서]([링크: ex.com]"),
            ("公式発表https://ex.com/aです", "公式発表[링크: ex.com]"),
            ("公式発表https://ex.com/a?token=SYNTH1です", "公式発表[링크: ex.com]"),
            ("대상 http://[::1]/x 끝", "대상 [링크] 끝"),
            ("호스트점 https://ex.com./path", "호스트점 [링크: ex.com]"),
            ("이중점 https://ex.com../path", "이중점 [링크]"),
        ]
        for raw, expected in cases:
            out = netguard.sanitize_text(raw)
            self.assertEqual(out, expected, f"raw={raw!r} -> {out!r}")
            self.assertNotIn("http://", out)
            self.assertNotIn("https://", out)

    def test_03_sanitize_text_is_idempotent(self):
        """sanitize_text를 두 번 돌려도 결과가 같다."""
        samples = [
            "참고: [문서](<https://ex.com/a#x)>)",
            "[문서](https://ex.com/a_(b)#c!)",
            "公式発表https://ex.com/aです",
            "연결 http://[::1]/x 실패 password=SYNTH(1)[2]",
            "https://u:p@ex.com/a?api_key=SYNTH#frag",
            "일반 문장입니다.",
        ]
        for s in samples:
            once = netguard.sanitize_text(s)
            twice = netguard.sanitize_text(once)
            self.assertEqual(once, twice, f"not idempotent: {once!r} != {twice!r}")

    def test_04_search_stored_json_matches_response_count_and_urls(self):
        """검색 보관본을 json.loads로 읽었을 때 결과 건수와 url 칸이 응답과 같다."""
        payload = json.dumps({
            "results": [
                {"title": "공식 보도 https://u:p@ex.com/t?token=S1", "url": "https://example.org/news/1?api_key=SECRET1#frag", "content": "요약 [문서](<https://ex.com/a#x)>)", "engines": ["b"]},
                {"title": "두 번째 기사", "url": "https://example.net/news/2?p=1", "content": "公式発表https://ex.net/xです", "engines": ["b"]},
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
                self.assertTrue(out["ok"])
                self.assertEqual(len(out["results"]), 2)
                row = st.db.execute("SELECT md_path FROM items WHERE kind='find' ORDER BY id DESC LIMIT 1").fetchone()
                self.assertIsNotNone(row)
                stored_list = json.loads(Path(row[0]).read_text(encoding="utf-8"))
                self.assertEqual(len(stored_list), len(out["results"]))
                self.assertEqual([r["url"] for r in stored_list], [r["url"] for r in out["results"]])
                self.assertEqual(stored_list[0]["url"], "https://example.org/news/1?api_key=REDACTED")
                self.assertEqual(stored_list[1]["url"], "https://example.net/news/2?p=1")
                self.assertIn("[링크: ex.com]", stored_list[0]["title"])
                self.assertNotIn("SECRET1", json.dumps(stored_list))
            finally:
                st.close()
                adapters.REGISTRY["search"].pop("_t_find", None)

    def test_05_markdown_body_preserved_verbatim(self):
        """markdown 본문은 sanitize_payload와 store.save(kind='read') 모두 원문 그대로 유지된다."""
        md = "# 제목\n[링크](https://example.org/a_(b)#c!)\n본문 https://example.org/x?a=1"
        cleaned = netguard.sanitize_payload({"url": "https://example.org/p#frag", "title": "제목 https://ex.com/a", "markdown": md})
        self.assertEqual(cleaned["markdown"], md)
        self.assertEqual(cleaned["url"], "https://example.org/p")
        self.assertEqual(cleaned["title"], "제목 [링크: ex.com]")
        with tempfile.TemporaryDirectory() as td:
            st = store.Store(Path(td))
            try:
                saved = st.save(kind="read", source="https://example.org/p#frag", engine="urllib", status="일부", text=md, title="제목")
                self.assertEqual(Path(saved["md_path"]).read_text(encoding="utf-8"), md)
            finally:
                st.close()

    def test_06_ordinary_urls_stay_whole_in_url_fields(self):
        """주소 칸에 든 흔한 모양의 주소는 줄지 않고, 같은 주소가 문장에 있으면 호스트만 남는다."""
        for u in ORDINARY:
            cleaned = netguard.sanitize_payload({"url": u, "title": u})
            self.assertEqual(cleaned["url"], netguard.sanitize_url(u))
            self.assertTrue(cleaned["title"].startswith(f"[링크: {netguard.parse_http_url(u).host}]"), cleaned["title"])
            self.assertNotIn("http", cleaned["title"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
