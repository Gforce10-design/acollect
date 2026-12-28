"""유료 안내 링크가 있는 글의 3,000자 기준."""
from __future__ import annotations

import unittest

from acollect import verdict


class TestLockedLinkThreshold(unittest.TestCase):
    def _raw(self) -> bytes:
        return b"<article><p>" + b"a" * 800 + b"</p></article>"

    def test_2999_vs_3000_non_link_chars_boundary(self):
        link = "[Unlock full access](https://example.com/subscribe)"
        md_2999 = "A" * 2999 + link
        md_3000 = "A" * 3000 + link

        v1 = verdict.classify(markdown=md_2999, raw_body=self._raw(), url="https://example.com/a", content_type="text/html")
        self.assertEqual(v1.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v1.reason, "locked_section")

        v2 = verdict.classify(markdown=md_3000, raw_body=self._raw(), url="https://example.com/a", content_type="text/html")
        self.assertEqual(v2.status, verdict.STATUS_RECEIVED)
        self.assertEqual(v2.reason, "body_received")
        self.assertEqual(v2.notice, "유료 안내 링크가 있음")

    def test_multiple_ad_links_long_body_stays_complete_with_notice(self):
        ads = (
            "\n[Unlock Pro insights](https://markets.example.com/pro/pricing?utm_source=1)\n"
            "[Upgrade to Premium](https://markets.example.com/subscribe)\n"
            "[Unlock full membership](https://markets.example.com/membership)\n"
        )
        md_long = ("The company reported interim Phase 1/2a trial results. " * 65) + ads
        self.assertGreaterEqual(verdict._non_link_visible_chars(md_long), 3000)
        v = verdict.classify(markdown=md_long, raw_body=self._raw(), url="https://markets.example.com/news/acme", content_type="text/html")
        self.assertEqual(v.status, verdict.STATUS_RECEIVED)
        self.assertEqual(v.notice, "유료 안내 링크가 있음")

    def test_link_heavy_body_counts_only_non_link_chars(self):
        # 전체 길이는 4,000자가 넘지만 링크를 통째로 빼면 3,000자 미만 -> 일부(locked_section)
        many_links = " ".join(f"[Related article headline number {i}](https://example.com/p/{i})" for i in range(80))
        md = "Short intro. " * 30 + many_links + "\n[Upgrade to Premium](https://example.com/subscribe)"
        self.assertGreater(len(md), 4000)
        self.assertLess(verdict._non_link_visible_chars(md), 3000)
        v = verdict.classify(markdown=md, raw_body=self._raw(), url="https://example.com/a", content_type="text/html")
        self.assertEqual(v.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v.reason, "locked_section")

    def test_collapsed_section_still_partial_even_when_long_and_has_locked_link(self):
        md = (
            "A" * 3500
            + "\n[Unlock Pro](https://example.com/pricing)\n"
            + "[책소개 더보기](javascript:void(0);)"
        )
        v = verdict.classify(markdown=md, raw_body=self._raw(), url="https://example.com/book", content_type="text/html")
        self.assertEqual(v.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v.reason, "collapsed_section")

    def test_short_digest_and_long_article(self):
        # 짧은 요약 쪽(링크를 뺀 글 < 3,000자) -> 일부(locked_section)
        short_md = (
            "# Town Libraries Lengthening Hours in Step\n\n"
            "Librarians expect the Aoba branch to open 15 hours a week, while the Wakaba branch would reach 27 hours.\n\n"
            "Summary by [Example Times](https://times.example.com/News/biz/archives/2031/04/10/1000000001)\n\n"
            "### Bias Distribution\n- 50% Left, 50% Center\n\n"
            "[RatingTo view rating data please Upgrade to Premium](https://digest.example.com/subscribe)"
        )
        v5 = verdict.classify(markdown=short_md, raw_body=self._raw(), url="https://digest.example.com/article/aoba-wakaba", content_type="text/html")
        self.assertEqual(v5.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v5.reason, "locked_section")

        # 긴 기사(본문 3,000자 이상 + 중간 광고 링크) -> 받음 + 알림
        long_md = (
            "Acme sales wobble after garden pump trial, undoing a 50% rise.\n\n"
            + ("The sudden turn came despite cheerful early readings from the second GARDEN street trial of pumps. " * 40)
            + "\n\n**[Unlock key market notes by upgrading to ExamplePro. Get 50% off today!](https://markets.example.com/pro/pricing?utm_source=news1)**\n\n"
            + ("The owner noted that two more streets are scheduled to try the pump in the next quarter. " * 10)
        )
        v_long = verdict.classify(markdown=long_md, raw_body=self._raw(), url="https://markets.example.com/news/stock-market-news/acme", content_type="text/html")
        self.assertEqual(v_long.status, verdict.STATUS_RECEIVED)
        self.assertEqual(v_long.reason, "body_received")
        self.assertEqual(v_long.notice, "유료 안내 링크가 있음")

        # 짧은 요약 쪽의 할인 변형(/checkout/plan, 경로 조건 없음) -> 일부(locked_section)
        short_checkout = short_md.replace(
            "[RatingTo view rating data please Upgrade to Premium](https://digest.example.com/subscribe)",
            "[Unlock — 30% off](https://digest.example.com/checkout/plan?cp=SAMPLE30)",
        )
        v5c = verdict.classify(markdown=short_checkout, raw_body=self._raw(), url="https://digest.example.com/article/aoba-wakaba", content_type="text/html")
        self.assertEqual(v5c.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v5c.reason, "locked_section")

    def test_long_body_with_ad_link_and_missing_references_stays_partial(self):
        raw_with_refs = (
            "<html><body><article><p>" + ("Long scientific paragraph text. " * 120) + "</p>"
            "<h2>References</h2><ol>"
            "<li>Smith J. Quiet Garden Pumps. Pumps 2024;1:1-10.</li>"
            "<li>Lee K. Street Trial Benchmarks. Streets 2025;2:11-20.</li>"
            "</ol></article></body></html>"
        ).encode("utf-8")
        md_no_refs = (
            ("Long scientific paragraph text. " * 120)
            + "\n\n[Unlock full access](https://example.com/checkout/pro)"
        )
        self.assertGreaterEqual(verdict._non_link_visible_chars(md_no_refs), 3000)
        v = verdict.classify(markdown=md_no_refs, raw_body=raw_with_refs, url="https://example.com/paper/1", content_type="text/html")
        self.assertEqual(v.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v.reason, "missing_references")


if __name__ == "__main__":
    unittest.main()
