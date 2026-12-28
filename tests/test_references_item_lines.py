"""참고문헌 항목이 여러 줄로 나뉜 경우와 그 이웃."""
from __future__ import annotations

import itertools
import unittest
from unittest import mock

from acollect import verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20
LONG = [f"Author{chr(97 + i)} J, Lee S. Folding of small protein number {i} in water at room temperature. Nature 20{10 + i}." for i in range(10)]
KIM, PARK = "Kim Trial 2020", "Park Trial 2021"
AS = {"li": "<ol><li>%s</li></ol>", "p": "<p>%s</p>", "table": "<table><tr><td>%s</td></tr></table>", "dl": "<dl><dt>%s</dt></dl>", "div": "<div>%s</div>", "br": "%s<br>",
      "link": "<p><a href='https://e.org'>%s</a></p>"}


def page(tail):
    return ("<html><head><title>S</title></head><body><article><h1>S</h1><p>" + PROSE + "</p>" + tail + "</article></body></html>").encode()


def seen(tail):
    return extractors.html_references(page(tail).decode())


def reason(raw, md):
    return verdict.classify(markdown=md, raw_body=raw, content_type="text/html").reason


class EveryShownItemCounts(unittest.TestCase):
    def test_every_mix_of_two_shapes_counts_both(self):
        for wrap in ("<h2>References</h2>%s", "<div id='references'>%s</div>", "<section class='ref-list'><h2>References</h2><div>%s</div></section>"):
            for one, two in itertools.product(AS, repeat=2):
                raw = page(wrap % (AS[one] % KIM + AS[two] % PARK))
                with self.subTest(wrap=wrap, one=one, two=two):
                    self.assertEqual(sorted(extractors.html_references(raw.decode())[1]), [KIM, PARK])
                    self.assertEqual(reason(raw, PROSE + f"\n\n- {KIM}\n\n- {PARK}"), "body_received")
                    for only in (KIM, PARK):
                        self.assertEqual(reason(raw, PROSE + f"\n\n- {only}"), "missing_references")
                    for engine in ("extract_html_text", "extract_markdownify"):
                        self.assertEqual(reason(raw, getattr(extractors, engine)(raw, "https://e.org", "text/html")["markdown"]), "body_received", engine)

    def test_every_section_counts(self):
        tail = f"<h2>References</h2><ol><li>{KIM}</li></ol><h2>본문</h2><p>글</p><h2>Bibliography</h2><p>{PARK}</p><div class='references'><ul><li>Choi Trial 2022</li></ul></div>"
        self.assertEqual(sorted(seen(tail)[1]), ["Choi Trial 2022", KIM, PARK])
        self.assertEqual(reason(page(tail), PROSE + f"\n\n{KIM}\n\nChoi Trial 2022"), "missing_references")

    def test_buttons_and_page_furniture_are_not_items(self):
        for extra in ("<p><a href='#'>Download references</a></p>", "<p>Share this article</p>", "<p>© 2024 Publisher</p>", "<div><a>Next</a></div>", "<footer>2024 바닥</footer>"):
            self.assertEqual(seen(f"<h2>References</h2><ol><li>{KIM}</li></ol>{extra}")[1], [KIM], extra)


class OneLineMeansOneLine(unittest.TestCase):
    def test_lines_join_only_where_the_source_breaks(self):
        for md, item, want in (
                ("Kim\n\nTrial 2020", KIM, False), ("Kim\nTrial 2020", KIM, False), ("- Kim\n- Trial 2020", KIM, False), (KIM, KIM, True),
                ("Kim\n\nTrial 2020", "Kim\nTrial 2020", True), (KIM, "Kim\nTrial 2020", True), ("Kim Trial\n2020", "Kim\nTrial 2020", False),
                ("Kim\n\nTrial 2020 and more", "Kim\nTrial 2020", False),
                (LONG[0][:44] + "\n\n" + LONG[0][44:], LONG[0], False), (LONG[0][:20] + "\n\n" + LONG[0][20:46] + "\n\n" + LONG[0][46:], LONG[0], False),
                (LONG[0][:44], LONG[0] + " extra words here" * 4, False)):
            self.assertEqual(verdict.kept_references("앞 글\n\n" + md + "\n\n뒤 글", [item]), [want], (md, item))

    def test_source_breaks_inside_one_item_survive_every_engine(self):
        for inner in ("<p>Kim Trial 2020</p><p>Article CAS</p>", "Kim\n   Trial\n 2020", "Kim<br>Trial 2020", "<div>Kim <i>Trial</i></div> 2020", "Kim Trial <b>2020</b><ul><li>note</li></ul>"):
            raw = page(f"<h2>References</h2><ol><li>{inner}</li></ol>")
            self.assertEqual(len(extractors.html_references(raw.decode())[1]), 1, inner)
            for engine in ("extract_html_text", "extract_markdownify", "extract_trafilatura"):
                self.assertEqual(reason(raw, getattr(extractors, engine)(raw, "https://e.org", "text/html")["markdown"]), "body_received", (engine, inner))


class EveryLostItemIsAdded(unittest.TestCase):
    def test_any_number_of_lost_items_is_added_once(self):
        raw = page("<h2>References</h2><ol>" + "".join(f"<li>{x}</li>" for x in LONG) + "</ol>")
        for kept in range(11):
            given = PROSE + "\n\n## References\n\n" + "\n".join(f"- {x}" for x in LONG[:kept])
            with mock.patch("trafilatura.extract", return_value=given):
                doc = extractors.extract_trafilatura(raw, "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
            self.assertEqual([md.count(x) for x in LONG], [1] * 10, kept)
            self.assertEqual(reason(raw, md), "body_received")
            if kept == 10:
                self.assertEqual(md, given)


if __name__ == "__main__":
    unittest.main()
