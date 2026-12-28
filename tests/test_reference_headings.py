"""참고문헌 제목을 가리는 기준은 하나이고, 보이는 구역만 센다."""
from __future__ import annotations

import unittest

from acollect import verdict
from acollect.adapters import extractors

BODY = "<p>" + "Detailed experimental methodology and results for protein folding. " * 20 + "</p>"
ITEM = "Kim J, Lee S. Folding of small proteins in water. Nature 2020."
LIST = f"<ol><li>{ITEM}</li><li>Park H. Second cited paper on folding. Science 2021.</li></ol>"
NAMES = ("References", "8. References", "8 References", "8.1 References", "VI. References", "vi) Bibliography", "(8) References", "A. References",
         "IV: References", "References and Notes", "Notes &amp; References", "Literature Cited", "References (36)", "<b>References</b>",
         "<a href='#r'>VI. References</a>", "<em>VI.</em> References", "참고문헌", "7. 참고 문헌:", "VI.&nbsp;References", "Refer&shy;ences")
ENGINES = {name: getattr(extractors, name) for name in ("extract_html_text", "extract_markdownify", "extract_trafilatura")}


def judge(engine, tail, encoding="utf-8", content_type="text/html"):
    raw = ("<html><head><title>S</title></head><body><article><h1>S</h1>" + BODY + tail + "</article></body></html>").encode(encoding)
    doc = ENGINES[engine](raw, "https://e.org/p", content_type)
    return verdict.classify(markdown=doc["markdown"], raw_body=raw, http_status=200, content_type=content_type), doc["markdown"]


class OneHeadingRule(unittest.TestCase):
    def test_present_citations_are_complete_for_every_engine_level_and_name(self):
        for engine in ENGINES:
            for level in range(1, 7):
                for name in NAMES:
                    with self.subTest(engine=engine, level=level, name=name):
                        got, md = judge(engine, f"<h{level}>{name}</h{level}>{LIST}")
                        self.assertIn("Folding of small proteins", md)
                        self.assertEqual(md.count("Folding of small proteins"), 1, "두 번 싣지 않는다")
                        self.assertEqual((got.status, got.reason), (verdict.STATUS_RECEIVED, "body_received"))

    def test_empty_visible_section_is_partial_for_every_engine_level_and_name(self):
        for engine in ENGINES:
            for level in range(1, 7):
                for name in NAMES:
                    with self.subTest(engine=engine, level=level, name=name):
                        self.assertEqual(judge(engine, f"<h{level}>{name}</h{level}><ol></ol>")[0].reason, "missing_references")

    def test_unseen_sections_never_count(self):
        inner = "<h5>References</h5><ol></ol><div class='ref-list'></div>"
        for engine in ENGINES:
            for tail in (f"<!-- {inner} -->", "<!--><h5>References</h5>-->".replace("<!-->", "<!-- >"), f"<template>{inner}</template>",
                         f"<script type='text/x'>{inner}</script>", f"<style>/*{inner}*/</style>", f"<noscript>{inner}</noscript>",
                         f"<div hidden>{inner}</div>", f"<div style='color:red; display: none'>{inner}</div>",
                         f"<div style='visibility:hidden'>{inner}</div>", "<p data-x=\"<h5>References</h5> class='ref-list'\">글</p>"):
                with self.subTest(engine=engine, tail=tail[:40]):
                    self.assertEqual(judge(engine, tail)[0].reason, "body_received")

    def test_commented_section_does_not_hide_a_real_loss(self):
        for engine in ENGINES:
            got, _ = judge(engine, "<!-- <h5>References</h5> -->" + "<h2>VI. References</h2><!-- " + LIST + " -->")
            self.assertEqual(got.reason, "missing_references", engine)
        self.assertEqual(extractors.html_references(f"<html><body><div hidden class='ref-list'>{LIST}</div></body></html>"), (False, []))

    def test_dropped_citations_are_partial_even_when_named_in_the_prose(self):
        raw = ("<html><body><article>" + BODY + "<h2>VI. References</h2><ol><li>Kim 2020</li></ol></article></body></html>").encode()
        prose = "Detailed results. " * 40
        for md in (prose, prose + "as shown by Kim 2020 in the long discussion of folding.", prose + "\n\n## VI. References\n"):
            self.assertEqual(verdict.classify(markdown=md, raw_body=raw).reason, "missing_references")
        self.assertEqual(verdict.classify(markdown=prose + "\n\n- [Kim](https://e.org/a) 2020\n", raw_body=raw).reason, "body_received")

    def test_heading_inside_a_skipped_header_box(self):
        for engine in ENGINES:
            got, md = judge(engine, f"<section><header><h2>References</h2></header>{LIST}</section>")
            self.assertEqual(got.reason, "body_received" if ITEM[:20] in md else "missing_references", engine)

    def test_korean_page_in_the_old_encoding(self):
        for ct in ("text/html; charset=euc-kr", "text/html"):
            self.assertEqual(judge("extract_html_text", "<h5>참고문헌</h5><ol></ol>", "cp949", ct)[0].reason, "missing_references")
            self.assertEqual(judge("extract_html_text", f"<h5>참고문헌</h5>{LIST}", "cp949", ct)[0].reason, "body_received")

    def test_very_deep_and_large_pages_are_still_read(self):
        for lead in ("<div><p>x</p>" * 900, "<p>" + "<b>" * 900 + "x" + "</b>" * 900 + "</p>", "<p>x</p>" * 30000):
            for head in ("References", "<b>" * 900 + "References" + "</b>" * 900):
                found, items = extractors.html_references(f"<html><body>{lead}<h2>{head}</h2>{LIST}</body></html>")
                self.assertEqual((found, items[:1], len(items)), (True, [ITEM], 2))

    def test_other_headings_are_not_references(self):
        for name in ("Preferences", "References to other teams", "Cross references", "참고문헌 쓰는 법", "References API", "I references"):
            want = name == "I references"
            self.assertEqual(verdict.is_reference_heading(name), want, name)


if __name__ == "__main__":
    unittest.main()
