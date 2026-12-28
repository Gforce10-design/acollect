"""스트리밍 HTML 조각 조립, 회원 전용 안내 판정, 그림 설명 보존."""
from __future__ import annotations

import unittest

from acollect import verdict
from acollect.adapters import extractors


class TestStreamedHtmlJoin(unittest.TestCase):
    def test_non_streamed_html_returns_exact_original(self) -> None:
        html = "<html><body><article><h1>Title</h1><p>Normal page body without chunks.</p></article></body></html>"
        out = extractors.join_streamed_html(html)
        self.assertIs(out, html)

    def test_basic_streamed_chunk_moved_and_unhidden(self) -> None:
        html = (
            "<html><body><main>"
            "<h1>Opening Calendar</h1>"
            "<template id=\"B:0\"></template>TAIL_AFTER_SLOT"
            "<div hidden id=\"tooltip\">Hidden tooltip text</div>"
            "</main>"
            "<div hidden id=\"S:0\"><p>Expected opening date is July 17, 2031.</p></div>TAIL_AFTER_CHUNK"
            "</body></html>"
        )
        joined = extractors.join_streamed_html(html)
        self.assertNotIn('id="B:0"', joined)
        self.assertIn("Expected opening date is July 17, 2031.", joined)
        self.assertIn("TAIL_AFTER_SLOT", joined)
        self.assertIn("TAIL_AFTER_CHUNK", joined)
        # S:0은 숨김 해제되고, 다른 hidden 요소(tooltip)는 그대로 숨김 유지
        root = extractors._visible_root(html)
        self.assertIsNotNone(root)
        visible = extractors._node_text(root)
        self.assertIn("Expected opening date is July 17, 2031.", visible)
        self.assertNotIn("Hidden tooltip text", visible)

    def test_nested_and_out_of_order_chunks(self) -> None:
        # S:1이 DOM에서 S:0보다 앞에 있고, B:1 슬롯은 S:0 안에 중첩된 경우
        html = (
            "<html><body><main>"
            "<p>Intro</p>"
            "<template id=\"B:0\"></template>"
            "</main>"
            "<div hidden id=\"S:1\"><p>Inner nested detail paragraph.</p></div>"
            "<div hidden id=\"S:0\"><p>Outer chunk paragraph.</p><template id=\"B:1\"></template></div>"
            "</body></html>"
        )
        root = extractors._visible_root(html)
        self.assertIsNotNone(root)
        visible = extractors._node_text(root)
        self.assertIn("Intro", visible)
        self.assertIn("Outer chunk paragraph.", visible)
        self.assertIn("Inner nested detail paragraph.", visible)
        self.assertLess(visible.index("Outer chunk paragraph."), visible.index("Inner nested detail paragraph."))

    def test_unmatched_chunk_remains_hidden(self) -> None:
        html = (
            "<html><body><main>"
            "<template id=\"B:0\"></template>"
            "</main>"
            "<div hidden id=\"S:0\"><p>Matched chunk text.</p></div>"
            "<div hidden id=\"S:99\"><p>Unmatched secret chunk.</p></div>"
            "</body></html>"
        )
        root = extractors._visible_root(html)
        self.assertIsNotNone(root)
        visible = extractors._node_text(root)
        self.assertIn("Matched chunk text.", visible)
        self.assertNotIn("Unmatched secret chunk.", visible)

    def test_unmatched_only_returns_original_unchanged(self) -> None:
        html = (
            "<html><body><main><template id=\"B:1\"></template></main>"
            "<div hidden id=\"S:2\"><p>No match here</p></div></body></html>"
        )
        out = extractors.join_streamed_html(html)
        self.assertEqual(out, html)

    def test_malformed_html_does_not_crash(self) -> None:
        broken = "<template id='B:0'><div hidden id='S:0'><<<unclosed\x00"
        out = extractors.join_streamed_html(broken)
        self.assertIsInstance(out, str)
        self.assertTrue(len(out) > 0)

    def test_all_html_extractors_see_streamed_chunks(self) -> None:
        body_para = " ".join(["Clinical trial milestone details and regulatory filing history."] * 10)
        html = (
            "<html><head><title>Drug Review</title></head><body><article>"
            "<h1>Drug Review</h1>"
            "<p>Summary header paragraph for the clinical review page.</p>"
            "<template id=\"B:0\"></template>"
            "</article>"
            f"<div hidden id=\"S:0\"><p>{body_para}</p></div>"
            "</body></html>"
        ).encode("utf-8")
        r_html = extractors.extract_html_text(html, "https://example.com/drug", "text/html")
        r_md = extractors.extract_markdownify(html, "https://example.com/drug", "text/html")
        r_traf = extractors.extract_trafilatura(html, "https://example.com/drug", "text/html")
        for res in (r_html, r_md, r_traf):
            self.assertIn("Clinical trial milestone details", res["markdown"])


class TestMemberOnlyVerdict(unittest.TestCase):
    def _make_markdown(self, cue: str, target_len: int) -> str:
        prefix = f"# Drug Milestone\n\n{cue}\n\n"
        pad_needed = target_len - len(prefix)
        self.assertGreaterEqual(pad_needed, 0)
        return prefix + ("a" * pad_needed)

    def test_member_only_cues_boundary_2999_vs_3000(self) -> None:
        raw = b"<html><body><article><p>Body</p></article></body></html>"
        for cue in (
            "Available For Members only in dashboard.",
            "Members Only data section below.",
            "Create a Free Account to view full details.",
            "Create Free Account to continue.",
        ):
            md_2999 = self._make_markdown(cue, 2999)
            self.assertEqual(verdict._non_link_visible_chars(md_2999), 2999)
            v_short = verdict.classify(
                markdown=md_2999,
                raw_body=raw,
                http_status=200,
                url="https://example.com/item",
                content_type="text/html",
            )
            self.assertEqual(v_short.status, verdict.STATUS_PARTIAL, cue)
            self.assertEqual(v_short.reason, "locked_section", cue)

            md_3000 = self._make_markdown(cue, 3000)
            self.assertEqual(verdict._non_link_visible_chars(md_3000), 3000)
            v_long = verdict.classify(
                markdown=md_3000,
                raw_body=raw,
                http_status=200,
                url="https://example.com/item",
                content_type="text/html",
            )
            self.assertEqual(v_long.status, verdict.STATUS_RECEIVED, cue)
            self.assertEqual(v_long.notice, "유료 안내 링크가 있음", cue)

    def test_collapsed_section_takes_precedence_over_long_member_notice(self) -> None:
        raw = b"<html><body><article><p>Body</p></article></body></html>"
        md = self._make_markdown("Members Only notice with [더보기](javascript:void(0)) link.", 3500)
        v = verdict.classify(
            markdown=md,
            raw_body=raw,
            http_status=200,
            url="https://example.com/item",
            content_type="text/html",
        )
        self.assertEqual(v.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v.reason, "collapsed_section")


class TestFigureCaptions(unittest.TestCase):
    def test_missing_figcaptions_and_fig_caption_class_preserved_without_duplicates(self) -> None:
        article_body = " ".join(
            ["We benchmarked protein folding accuracy across multiple structural biology datasets and experimental ligands."] * 8
        )
        html = (
            "<html><head><title>Benchmark Study</title></head><body>"
            "<nav><figcaption>Nav caption should be ignored</figcaption></nav>"
            "<aside><div class=\"fig-caption\">Aside caption should be ignored</div></aside>"
            "<div class=\"article fulltext-view\">"
            "<h1>Benchmark Study</h1>"
            f"<p>{article_body}</p>"
            "<figure><img src=\"f1.png\"><figcaption>Figure 1: Counting accuracy reaches 64 percent on sample ponds.</figcaption></figure>"
            "<figure><img src=\"f1dup.png\"><figcaption>Figure 1: Counting accuracy reaches 64 percent on sample ponds.</figcaption></figure>"
            "<div class=\"fig-caption\"><p>Figure 2: Mixed flock evaluation across 120 ponds.</p></div>"
            "<div class=\"fig-caption\" hidden><p>Hidden figure caption should not appear.</p></div>"
            "<p>The closing paragraph of this story comes after every figure and table.</p>"
            "</div>"
            "<footer><figcaption>Footer caption should be ignored</figcaption></footer>"
            "</body></html>"
        )
        res = extractors.extract_trafilatura(html.encode("utf-8"), "https://example.org/paper", "text/html")
        md = verdict.with_appendix(res["markdown"], res["appendix"])
        self.assertIn("Figure 1: Counting accuracy reaches 64 percent on sample ponds.", md)
        self.assertIn("Figure 2: Mixed flock evaluation across 120 ponds.", md)
        self.assertEqual(md.count("Figure 1: Counting accuracy reaches 64 percent on sample ponds."), 1)
        self.assertEqual(md.count("Figure 2: Mixed flock evaluation across 120 ponds."), 1)
        self.assertNotIn("Nav caption should be ignored", md)
        self.assertNotIn("Aside caption should be ignored", md)
        self.assertNotIn("Footer caption should be ignored", md)
        self.assertNotIn("Hidden figure caption should not appear.", md)

    def test_caption_already_in_markdown_not_appended(self) -> None:
        html = (
            "<html><body><article>"
            "<p>A body paragraph long enough to be found again in the extracted text.</p>"
            "<figcaption>Existing caption text.</figcaption>"
            "</article></body></html>"
        )
        md = "A body paragraph long enough to be found again in the extracted text.\n\nExisting *caption* text."
        self.assertEqual(extractors.shown_captions(html, md), ([], ["Existing caption text."], True))
        self.assertEqual(extractors._captions_appendix(html, md), "")

    def test_appended_captions_do_not_bypass_iframe_short_body(self) -> None:
        raw = b"<html><body><iframe src='https://example.com/ad'></iframe><p>Short preview</p></body></html>"
        md = "a" * 440
        v = verdict.classify(
            markdown=md,
            appendix=verdict.CAPTIONS_HEADING + "- " + "b" * 100,
            raw_body=raw,
            http_status=200,
            url="https://example.com/paywalled",
            content_type="text/html",
        )
        self.assertEqual(v.status, verdict.STATUS_PARTIAL)
        self.assertEqual(v.reason, "iframe_short_body")

    def test_table_captions_kept_by_every_extractor(self) -> None:
        body = " ".join(["We benchmarked protein folding accuracy across several structural biology datasets."] * 10)
        html = (
            "<html><body><article><h1>Study</h1>"
            f"<p>{body}</p>"
            "<div class=\"table-caption\"><span>Table 1</span> <p>Fraction of predictions within two angstroms.</p></div>"
            "<table><caption>Table 2 Values with a*b*c and x_1_ marks | pipes.</caption><tr><td>1</td><td>2</td></tr></table>"
            "<p>The closing paragraph of this story comes after every figure and table.</p>"
            "</article></body></html>"
        ).encode("utf-8")
        for name in ("extract_trafilatura", "extract_markdownify", "extract_html_text"):
            doc = getattr(extractors, name)(html, "https://example.org/p", "text/html")
            md = verdict.with_appendix(doc["markdown"], doc["appendix"])
            ours, left, _ = extractors.shown_captions(html.decode(), doc["markdown"])
            caps = ours + left
            self.assertEqual(len(caps), 2, name)
            self.assertEqual(verdict.lost_captions(md, caps), [], name)
            v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=html, http_status=200,
                                 url="https://example.org/p", content_type="text/html")
            self.assertEqual((v.status, v.reason), (verdict.STATUS_RECEIVED, "body_received"), name)

    def test_missing_caption_is_partial(self) -> None:
        body = " ".join(["A complete sentence about the trial."] * 30)
        for cap in ("<figcaption>Figure 9 lost words.</figcaption>",
                    "<div class='fig-caption'>Figure 9 lost words.</div>",
                    "<div class='table-caption'>Table 9 lost words.</div>",
                    "<table><caption>Table 9 lost words.</caption></table>"):
            raw = f"<html><body><article><p>{body}</p>{cap}<p>{body}</p></article></body></html>".encode()
            v = verdict.classify(markdown=body + "\n\n" + body, raw_body=raw, http_status=200,
                                 url="https://example.org/p", content_type="text/html")
            self.assertEqual((v.status, v.reason), (verdict.STATUS_PARTIAL, "missing_captions"), cap)

    def test_captions_outside_article_are_ignored_when_article_exists(self) -> None:
        html = ("<html><body><article><p>A body paragraph long enough to be found again in the extracted text.</p><figcaption>Inside.</figcaption><p>The closing paragraph of this story comes after every figure and table.</p></article>"
                "<div><figcaption>Related story photo.</figcaption></div></body></html>")
        self.assertEqual(extractors.shown_captions(html, "A body paragraph long enough to be found again in the extracted text.\n\nThe closing paragraph of this story comes after every figure and table."),
                         (["Inside."], ["Related story photo."], True))

    def test_appended_captions_do_not_lift_length_limits(self) -> None:
        caps = verdict.CAPTIONS_HEADING + "- " + "b" * 900
        raw = b"<html><body><article><p>Body</p></article></body></html>"
        locked = verdict.classify(markdown="Members only\n\n" + "a" * 2900, appendix=caps, raw_body=raw,
                                  url="https://example.com/i", content_type="text/html")
        self.assertEqual((locked.status, locked.reason), (verdict.STATUS_PARTIAL, "locked_section"))
        plain = verdict.classify(markdown="a" * 250, appendix=caps, raw_body=b"<html><body><p>B</p></body></html>",
                                 url="https://example.com/i", content_type="text/html")
        self.assertEqual(plain.status, verdict.STATUS_UNVERIFIED)


if __name__ == "__main__":
    unittest.main()
