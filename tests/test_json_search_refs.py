"""JSON 읽기와 비밀값 가림, 검색 언어·OR·순위, 빠진 참고문헌."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from acollect import adapters, core, netguard, policy, verdict  # noqa: E402
from acollect.adapters import searchers  # noqa: E402
from acollect.config import Config  # noqa: E402


class TestJsonSearchRefs(unittest.TestCase):
    def test_01_json_extract_and_secret_redaction_valid_and_truncated(self):
        secret_api = "sk_" + "live_" + "SECRET_API_VALUE_999"  # 가짜 값
        secret_tok = "tok_SECRET_ACCESS_888"
        secret_bearer = "Bearer_SECRET_777"
        raw_obj = {
            "symbol": "000001",
            "closePrice": 72500,
            "api_key": secret_api,
            "nested": {
                "access_token": secret_tok,
                "note": f"Authorization: Bearer {secret_bearer} and https://u:pw123@example.com/p?token=qtok99",
            },
        }
        res = adapters.FetchResult(
            url="https://api.example.com/quote",
            final_url="https://api.example.com/quote",
            status=200,
            body=json.dumps(raw_obj).encode("utf-8"),
            content_type="application/json; charset=utf-8",
            headers={},
            engine="urllib",
            truncated=False,
        )
        cfg = Config(
            store_root=Path("/tmp"),
            fetch_engines=["urllib"],
            extract_engines=["html_text"],
            search_engines=["searxng"],
            searxng_url="http://127.0.0.1:8888",
            timeout=10,
            max_bytes=1024 * 1024,
        )
        doc, ext = core._extract(cfg, res)
        self.assertEqual(ext, "json")
        md = doc["markdown"]
        self.assertIn("72500", md)
        for leaked in (secret_api, secret_tok, secret_bearer, "pw123", "qtok99"):
            self.assertNotIn(leaked, md)
        parsed = json.loads(md)
        self.assertEqual(parsed["api_key"], "REDACTED")
        self.assertEqual(parsed["nested"]["access_token"], "REDACTED")

        # Truncated/malformed JSON is withheld and is a tool error
        trunc_raw = '{"symbol":"000001","api_key":"sk_trunc_secret_123","password":"pw_trunc_456","closePrice":'
        redacted_trunc = netguard.sanitize_json_text(trunc_raw)
        self.assertNotIn("sk_trunc_secret_123", redacted_trunc)
        self.assertNotIn("pw_trunc_456", redacted_trunc)
        self.assertEqual(redacted_trunc, "", "구조를 읽을 수 없으면 본문을 싣지 않는다")

        v_ok = verdict.classify(markdown=md, raw_body=res.body, http_status=200, url=res.final_url, content_type=res.content_type, truncated=False)
        self.assertEqual(v_ok.status, verdict.STATUS_RECEIVED)
        v_tr = verdict.classify(markdown=redacted_trunc, raw_body=trunc_raw.encode(), http_status=200, url=res.final_url, content_type=res.content_type, truncated=True)
        self.assertEqual((v_tr.status, v_tr.reason), (verdict.STATUS_TOOL_ERROR, "json_truncated"))

    def test_02_json_keeps_deny_hosts_and_ssrf_guard(self):
        cfg = Config(
            store_root=Path("/tmp"),
            fetch_engines=["urllib"],
            extract_engines=["html_text"],
            search_engines=["searxng"],
            searxng_url="http://127.0.0.1:8888",
            timeout=10,
            max_bytes=1024 * 1024,
            deny_hosts=["blocked.example.com"],
        )
        with self.assertRaises(policy.Denied):
            core.read(cfg, "https://blocked.example.com/api.json")
        with self.assertRaises(policy.Denied):
            core.read(cfg, "http://127.0.0.1:8000/api/status")

    def test_03_search_language_detection_multi_or_and_rerank(self):
        self.assertEqual(searchers._detect_language("푸른시 2031년 첫 운영위원회"), "ko")
        self.assertEqual(searchers._detect_language("山田館長 会見 4月10日 テレビ 動画"), "ja")
        self.assertEqual(searchers._detect_language("Acme Garden Pump Phase 3 plan"), "en")

        # OR keyword is dropped, search words are never dropped
        q_multi = "山田館長 会見 4月10日 一問一答 青葉通信 OR 若葉新聞 OR 双葉 OR 紅葉 2031 開館延長 主なやりとり"
        self.assertEqual(
            core._normalize_search_query(q_multi),
            "山田館長 会見 4月10日 一問一答 青葉通信 若葉新聞 双葉 紅葉 2031 開館延長 主なやりとり",
        )
        q_single = "山田館長 会見 2031年4月10日 見本 生放送 OR 動画"
        self.assertEqual(
            core._normalize_search_query(q_single),
            "山田館長 会見 2031年4月10日 見本 生放送 動画",
        )

        # Bare homepage penalized below matching article
        res = [
            {"title": "若葉新聞デジタル", "url": "https://wakaba.example/", "snippet": "ニュース"},
            {"title": "山田館長 会見 4月10日 開館延長", "url": "https://news.example.com/articles/123.html", "snippet": "山田館長 会見"},
        ]
        ranked = core._rerank_search_results("山田館長 会見 4月10日", res)
        self.assertEqual(ranked[0]["url"], "https://news.example.com/articles/123.html")

    def test_04_missing_references_classified_as_partial(self):
        body_prose = "This paper introduces a simple way to count the birds that rest on coastal wetlands. " * 12
        html_with_refs = (
            f"<html><body><article><h1>Paper Title</h1><p>{body_prose}</p>"
            "<div class='section ref-list' id='ref-list-1'><h2>References</h2><ol><li>Ref 1</li></ol></div>"
            "</article></body></html>"
        ).encode("utf-8")

        # Markdown missing References -> STATUS_PARTIAL (missing_references)
        v_missing = verdict.classify(
            markdown="# Paper Title\n\n" + body_prose,
            raw_body=html_with_refs,
            http_status=200,
            url="https://papers.example.org/content/10.1234/example",
            content_type="text/html; charset=utf-8",
        )
        self.assertEqual(v_missing.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v_missing.reason, "missing_references")
        self.assertIn("참고문헌", v_missing.notice or "")

        # Markdown containing References -> STATUS_RECEIVED
        v_full = verdict.classify(
            markdown="# Paper Title\n\n" + body_prose + "\n\n## References\n\n1. Ref 1",
            raw_body=html_with_refs,
            http_status=200,
            url="https://papers.example.org/content/10.1234/example",
            content_type="text/html; charset=utf-8",
        )
        self.assertEqual(v_full.status, verdict.STATUS_RECEIVED)


if __name__ == "__main__":
    unittest.main()
