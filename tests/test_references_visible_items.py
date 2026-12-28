"""참고문헌이 남았는지는 원본에서 보이는 항목이 글에 남았는지로만 정한다."""
from __future__ import annotations

import time
import unittest

from acollect import verdict
from acollect.adapters import extractors

BODY = "<p>" + "Detailed experimental methodology and results for protein folding. " * 20 + "</p>"
PROSE = "Detailed experimental methodology and results. " * 20
LONG = [f"Author{chr(97 + i)} J, Lee S. Folding of small protein number {i} in water at room temperature. Nature 20{10 + i}." for i in range(10)]
SHORT = ["Kim Trial 2020", "Park Trial 2021"]
ENGINES = ("extract_html_text", "extract_markdownify", "extract_trafilatura")
HIDE = ("hidden", "style='display:none'", "style='visibility: hidden'")
BOXES = ("<div id='references'>%s</div>", "<div id='ref-list-1'>%s</div>", "<div class='ref-list'>%s</div>", "<section class='x references'>%s</section>",
         "<div class='bibliography'>%s</div>", "<h2>References</h2>%s", "<section><header><h2>VI. References</h2></header><div>%s</div></section>")


def page(tail):
    return ("<html><head><title>S</title></head><body><article><h1>S</h1>" + BODY + tail + "</article></body></html>").encode()


def shapes(items):
    yield "ol", "<ol>" + "".join(f"<li>{x}</li>" for x in items) + "</ol>"
    yield "li-p", "<ul>" + "".join(f"<li><p>{x}</p><p>Article CAS</p></li>" for x in items) + "</ul>"
    yield "p", "".join(f"<p>[{i}] {x}</p>" for i, x in enumerate(items, 1))
    yield "br", "<p>" + "<br>".join(items) + "</p>"
    yield "table", "<table>" + "".join(f"<tr><td>{x}</td></tr>" for x in items) + "</table>"
    yield "dl", "<dl>" + "".join(f"<dt>{x}</dt>" for x in items) + "</dl>"


def reason(raw, md):
    return verdict.classify(markdown=md, raw_body=raw, content_type="text/html").reason


class KeptItemsDecide(unittest.TestCase):
    def test_every_box_and_shape_is_complete_only_when_its_items_survive(self):
        for box in BOXES:
            for items in (LONG, SHORT):
                for shape, inner in shapes(items):
                    raw = page(box % inner)
                    with self.subTest(box=box, shape=shape, first=items[0]):
                        self.assertEqual(reason(raw, PROSE), "missing_references")
                        self.assertEqual(reason(raw, PROSE + "\n\n## References\n\nOther text here."), "missing_references", "제목만으로는 안 된다")
                        self.assertEqual(reason(raw, PROSE + "\n\nSee " + items[0] + ".\n\nAs " + items[1] + " showed."), "missing_references", "언급만으로는 안 된다")
                        for engine in ENGINES[:2]:
                            md = getattr(extractors, engine)(raw, "https://e.org/p", "text/html")["markdown"]
                            self.assertEqual(reason(raw, md), "body_received", engine)

    def test_trafilatura_verdict_matches_what_it_returned(self):
        for box in BOXES:
            for shape, inner in shapes(LONG):
                raw = page(box % inner)
                doc = extractors.extract_trafilatura(raw, "https://e.org/p", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
                seen = [md.count(x[:45]) for x in LONG]
                with self.subTest(box=box, shape=shape):
                    self.assertLessEqual(max(seen), 1, "두 번 싣지 않는다")
                    self.assertEqual(reason(raw, md), "body_received" if min(seen) else "missing_references")

    def test_hidden_list_never_stands_in_for_an_empty_visible_section(self):
        lists = dict(shapes(LONG))
        for engine in ENGINES:
            for hide in HIDE:
                for shape, inner in lists.items():
                    for extra in (f"<div {hide}>{inner}</div>", f"<div {hide}><h2>References</h2>{inner}</div>", f"<div {hide} id='references'>{inner}</div>"):
                        for tail in ("<h2>References</h2><ol></ol>" + extra, extra + "<h2>References</h2>"):
                            raw = page(tail)
                            md = getattr(extractors, engine)(raw, "https://e.org/p", "text/html")["markdown"]
                            self.assertEqual(reason(raw, md), "missing_references", (engine, tail[:90]))
                self.assertEqual(reason(page(f"<div {hide} id='references'>{lists['ol']}</div>"), PROSE), "body_received", "보이는 구역이 없으면 빠진 것도 없다")

    def test_nine_in_ten_items_must_survive(self):
        raw = page("<h2>References</h2><ol>" + "".join(f"<li>{x}</li>" for x in LONG) + "</ol>")
        for n in range(11):
            md = PROSE + "\n\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(LONG[:n], 1))
            self.assertEqual(reason(raw, md), "body_received" if n >= 9 else "missing_references", n)

    def test_line_shapes_that_count_and_mentions_that_do_not(self):
        item, short = LONG[3], SHORT[0]
        for line in (item, f"- {item}", f"12. {item}", f"\\[4\\] {item}", f"[4](#c4) {item}", f"**{item}**", f"[{item}](https://e.org/a_(b))", f"- ^ {item}\n  [CrossRef](https://e.org)", f"| {item} |"):
            self.assertEqual(verdict.kept_references("앞 글\n" + line + "\n뒤 글", [item]), [True], line)
        for line in (f"See {item}", f"As in {item}, folding is fast.", item[:39], item[:-1], item.replace(". Nature", ".\nNature"), item + " CrossRef", f"We discuss {item} " + "and other things " * 9, item + " and more words follow here" * 6):
            self.assertEqual(verdict.kept_references(line, [item]), [False], line)
        for line, want in ((short, True), (f"- {short}.", False), (f"- {short}", True), (f"[1] {short}", True), (f"See {short}.", False), (f"{short} was small", False), ("Kim Trial 2020b", False)):
            self.assertEqual(verdict.kept_references(line, [short]), [want], line)

    def test_items_end_at_the_next_heading_or_parent(self):
        for inner, want in (("<p>Kim 2020</p><h2>Funding</h2><p>None</p>", ["Kim 2020"]), ("<div><p>Kim 2020</p><h3>Related</h3><p>광고</p></div><p>더</p>", ["Kim 2020"]),
                            ("Kim 2020<br>Nature", ["Kim 2020", "Nature"]), ("Kim <i>Nature</i> 2020", ["Kim Nature 2020"]), ("<p>Kim <i>Nature</i> 2020</p>끝 <b>글</b>", ["Kim Nature 2020", "끝 글"]), ("<nav>메뉴</nav><p>Kim 2020</p>", ["Kim 2020"]), ("<p>[1]</p><p>2.</p>", [])):
            found, items = extractors.html_references(f"<html><body><section><h2>References</h2>{inner}</section><p>바닥 글</p></body></html>")
            self.assertEqual((found, items), (True, want), inner)

    def test_large_lists_are_quick(self):
        items = [f"Author{i} K. A study of folding number {i} under many different conditions. Nature {i}." for i in range(3000)]
        raw = page("<h2>References</h2><ol>" + "".join(f"<li>{x}</li>" for x in items) + "</ol>")
        md = "plain line of text\n" * 20000 + "\n".join(items)
        began = time.process_time()
        self.assertEqual(reason(raw, md), "body_received")
        self.assertEqual(reason(raw, "plain line of text\n" * 20000), "missing_references")
        self.assertLess(time.process_time() - began, 20)


if __name__ == "__main__":
    unittest.main()
