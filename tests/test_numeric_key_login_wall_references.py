"""숫자 key, 로그인 벽의 공개 첫 문장, 참고문헌:
1. 주소·본문 글·JSON 안의 주소에서 이름이 정확히 'key'이고 값이 숫자 6~30자리일 때만 보존
   (인코딩된 이름, 경계 길이 5·6·30·31자리, 글자 섞임, api_key/token 등 다른 이름 포함)
2. 로그인 벽: 분류는 「차단」 그대로 두고 공개 제목과 첫 문장만 partial_preview에 별도 보관
3. 논문 참고문헌: 같은 페이지 HTML의 ref-list를 로컬 추출해 본문 뒤에 함께 제공, 없으면 「일부」
4. 빈 참고문헌 뒤 4단계 제목(<h4>)과 빈 목록 표시('-', '1.')를 항목으로 세지 않음
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

from acollect import adapters, config, core, mcp_server, netguard, verdict
from acollect.adapters import extractors


class TestNumericArticleKeyRedaction(unittest.TestCase):
    def test_sanitize_url_numeric_key_boundaries_and_encoded_names(self):
        # 6자리·30자리·일반 기사 번호는 보존
        self.assertEqual(
            netguard.sanitize_url("https://news.example.com/front/newsview.asp?key=20260209123456"),
            "https://news.example.com/front/newsview.asp?key=20260209123456",
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?key=" + "1" * 6),
            "https://example.com/a?key=" + "1" * 6,
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?key=" + "9" * 30),
            "https://example.com/a?key=" + "9" * 30,
        )
        # 경계 밖(5자리·31자리) 및 글자 섞임은 가림
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?key=" + "1" * 5),
            "https://example.com/a?key=REDACTED",
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?key=" + "9" * 31),
            "https://example.com/a?key=REDACTED",
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?key=20260209a"),
            "https://example.com/a?key=REDACTED",
        )
        # api_key, token 등 다른 이름은 숫자여도 가림
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?api_key=20260209123456&token=12345678"),
            "https://example.com/a?api_key=REDACTED&token=REDACTED",
        )
        # 인코딩된 이름 (%6bey = key, %61pi_key = api_key)
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?%6bey=20260209123456"),
            "https://example.com/a?key=20260209123456",
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?%6bey=secret1234"),
            "https://example.com/a?key=REDACTED",
        )
        self.assertEqual(
            netguard.sanitize_url("https://example.com/a?%61pi_key=20260209123456"),
            "https://example.com/a?api_key=REDACTED",
        )

    def test_sanitize_text_numeric_key_boundaries(self):
        self.assertEqual(netguard.sanitize_text("기사 key=20260209123456 참고"), "기사 key=20260209123456 참고")
        self.assertEqual(netguard.sanitize_text("key=" + "1" * 6), "key=" + "1" * 6)
        self.assertEqual(netguard.sanitize_text("key=" + "2" * 30), "key=" + "2" * 30)
        self.assertEqual(netguard.sanitize_text("key=" + "1" * 5), "key=REDACTED")
        self.assertEqual(netguard.sanitize_text("key=" + "2" * 31), "key=REDACTED")
        self.assertEqual(netguard.sanitize_text("key=202602a"), "key=REDACTED")
        self.assertEqual(netguard.sanitize_text("api_key=20260209123456 token=12345678"), "api_key=REDACTED token=REDACTED")

    def test_sanitize_json_embedded_url_numeric_key_and_encoded_names(self):
        payload = json.dumps({
            "ok6": "https://example.com/n?key=" + "1" * 6,
            "ok30": "https://example.com/n?key=" + "9" * 30,
            "enc_ok": "https://news.example.com/front/newsview.asp?%6bey=20260209123456",
            "short5": "https://example.com/n?key=" + "1" * 5,
            "long31": "https://example.com/n?key=" + "9" * 31,
            "alpha": "https://example.com/n?key=202602a",
            "enc_alpha": "https://example.com/n?%6bey=202602a",
            "api_num": "https://example.com/n?%61pi_key=20260209123456",
            "tok_num": "https://example.com/n?token=20260209123456",
        }, ensure_ascii=False)
        cleaned = json.loads(netguard.sanitize_json_text(payload))
        self.assertEqual(cleaned["ok6"], "https://example.com/n?key=" + "1" * 6)
        self.assertEqual(cleaned["ok30"], "https://example.com/n?key=" + "9" * 30)
        self.assertEqual(cleaned["enc_ok"], "https://news.example.com/front/newsview.asp?%6bey=20260209123456")
        self.assertEqual(cleaned["short5"], "https://example.com/n?key=REDACTED")
        self.assertEqual(cleaned["long31"], "https://example.com/n?key=REDACTED")
        self.assertEqual(cleaned["alpha"], "https://example.com/n?key=REDACTED")
        self.assertEqual(cleaned["enc_alpha"], "https://example.com/n?%6bey=REDACTED")
        self.assertEqual(cleaned["api_num"], "https://example.com/n?%61pi_key=REDACTED")
        self.assertEqual(cleaned["tok_num"], "https://example.com/n?token=REDACTED")


class TestLoginWallPublicLead(unittest.TestCase):
    def test_login_wall_stays_blocked_with_title_and_first_sentence_only(self):
        html = (
            "<html><head><title>Acme reports interim garden pump trial data</title></head>"
            "<body><h1>Acme reports interim garden pump trial data</h1>"
            "<p><a href='https://social.example/share'>Tweet</a></p>"
            "<p>Acme Corporation reported interim noise readings from its Phase 1/2a street trial. "
            "Second sentence should not leak here.</p>"
            "<p><strong>This is a premium only article. Please sign in to continue.</strong></p>"
            "<form><input type='password' name='pw'></form></body></html>"
        ).encode("utf-8")
        fake_res = adapters.FetchResult(
            url="https://news.example.com/pumps/test/1.html",
            final_url="https://news.example.com/pumps/test/1.html",
            status=200,
            content_type="text/html; charset=utf-8",
            body=html,
            engine="curl_cffi",
        )
        from dataclasses import replace
        cfg = replace(config.load(), fetch_engines=("curl_cffi",), extract_engines=("html_text",))
        with mock.patch.object(netguard, "check_and_pin_url", return_value=None), \
             mock.patch.object(core, "_fetch_one", return_value=fake_res):
            out = mcp_server.call("read_page", {"url": fake_res.url}, cfg, use_store=False)

        self.assertFalse(out["ok"])
        self.assertEqual(out["result_status"], verdict.STATUS_BLOCKED)
        self.assertEqual(out["error"], "login_wall")
        self.assertNotIn("markdown", out)
        self.assertNotIn("partial_preview", out)
        pp = out.get("wall_preview")
        self.assertIsNotNone(pp)
        self.assertEqual(pp["reason"], "login_wall_public_lead")
        self.assertEqual(pp["title"], "Acme reports interim garden pump trial data")
        self.assertEqual(
            pp["first_sentence"],
            "Acme Corporation reported interim noise readings from its Phase 1/2a street trial.",
        )
        self.assertNotIn("Second sentence", pp["first_sentence"])
        self.assertNotIn("markdown", pp)


class TestReferencesExtractionAndEmptyCheck(unittest.TestCase):
    def test_trafilatura_appends_same_page_ref_list(self):
        html = (
            "<html><head><title>Wetland-1 Paper</title></head><body>"
            "<article><h1>Wetland-1 Paper</h1>"
            "<p>" + ("Methods for counting resting birds have advanced rapidly. " * 20) + "</p>"
            "<div class='section ref-list' id='ref-list-1'><h2>References</h2>"
            "<ol class='cit-list'><li><span>[1].</span><a>↵</a><div>Rowan Hale, Counting herons 2024.</div></li>"
            "<li><span>[2].</span><div>Harper et al., HeronCount2, Wetlands 2021.</div></li></ol></div></article>"
            "</body></html>"
        ).encode("utf-8")
        doc = extractors.extract_trafilatura(html, "https://papers.example.org/content/10.1234/test.full", "text/html")
        self.assertIn("Rowan Hale, Counting herons 2024.", doc["appendix"])
        self.assertIn("Harper et al., HeronCount2, Wetlands 2021.", verdict.with_appendix(doc["markdown"], doc["appendix"]))  # 기사 안에 있어 본문에 이미 남는다
        v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=html, http_status=200, url="https://papers.example.org/content/10.1234/test.full")
        self.assertEqual(v.status, verdict.STATUS_RECEIVED)
        # 기사 밖에 있는 목록은 덧붙이지 않는다. 말없이 빠뜨리지 않고 「일부」로 알린다
        outside = html.replace(b"</article>", b"").replace(b"<div class='section ref-list'", b"</article><div class='section ref-list'")
        doc = extractors.extract_trafilatura(outside, "https://papers.example.org/content/10.1234/test.full", "text/html")
        v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=outside, http_status=200)
        self.assertEqual((doc["appendix"], v.status, v.reason), ("", verdict.STATUS_PARTIAL, "missing_references"))

    def test_empty_references_before_h4_or_empty_bullet_stays_partial(self):
        body_para = "<p>" + ("Detailed experimental methodology and results for protein folding. " * 12) + "</p>"
        html_h4 = (
            "<html><head><title>Study</title></head><body><article>"
            f"{body_para}"
            "<h2>References</h2>"
            "<h4>Conclusion</h4><p>Summary of findings.</p>"
            "</article></body></html>"
        ).encode("utf-8")
        doc_h4 = extractors.extract_html_text(html_h4, "https://example.org/p1", "text/html")
        self.assertIn("#### Conclusion", doc_h4["markdown"])
        v_h4 = verdict.classify(markdown=doc_h4["markdown"], raw_body=html_h4, http_status=200)
        self.assertEqual(v_h4.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v_h4.reason, "missing_references")

        html_empty_li = (
            "<html><head><title>Study</title></head><body><article>"
            f"{body_para}"
            "<h2>References</h2><ul><li></li><li>   </li></ul>"
            "</article></body></html>"
        ).encode("utf-8")
        doc_li = extractors.extract_html_text(html_empty_li, "https://example.org/p2", "text/html")
        v_li = verdict.classify(markdown=doc_li["markdown"], raw_body=html_empty_li, http_status=200)
        self.assertEqual(v_li.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v_li.reason, "missing_references")


if __name__ == "__main__":
    unittest.main()
