"""목록 밖의 한 줄이 참고문헌인지 가리는 경우와 그 이웃."""
from __future__ import annotations

import itertools
import unittest
from unittest import mock

from acollect import verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20
KIM = "Kim Trial 2020"
AREAS = {"h2": "<h2>References</h2><ol>%s</ol><h2>다른 절</h2><p>글</p>", "id": "<div id='references'><ul>%s</ul></div>", "class": "<section class='bibliography'><h3>Bibliography</h3><ol>%s</ol></section>",
         "ref-list": "<div class='ref-list'><ol>%s</ol></div>", "ol": "<ol class='references'>%s</ol>"}


def page(tail):
    return ("<html><head><title>S</title></head><body><article><h1>S</h1><p>" + PROSE + "</p>" + tail + "</article></body></html>").encode()


def items(tail):
    return extractors.html_references(page(tail).decode())[1]


def reason(raw, md):
    return verdict.classify(markdown=md, raw_body=raw, content_type="text/html").reason


class LinkTargetsAreAddresses(unittest.TestCase):
    def test_linked_reference_beside_a_list_counts(self):
        for line, text in ((" <p>Park Trial <a href='https://doi.org/10.1/x'>Full text</a></p>", "Park Trial Full text"), ("<p>Park Trial <a href='/paper/9'>Full text</a></p>", "Park Trial Full text"),
                           ("<p><a href='https://doi.org/10.1/x'>Park Trial</a></p>", "Park Trial"), ("<div><a href='//e.org/p'><i>Park</i> Trial</a></div>", "Park Trial"),
                           ("<table><tr><td>Park Trial</td><td><a href='http://e.org/a.pdf'>PDF</a></td></tr></table>", "Park Trial PDF")):
            for tail in (f"<ol><li>{KIM}</li></ol>{line}", f"{line}<ol><li>{KIM}</li></ol>"):
                raw = page("<h2>References</h2>" + tail)
                with self.subTest(tail):
                    self.assertEqual(sorted(items("<h2>References</h2>" + tail)), [KIM, text])
                    self.assertEqual(reason(raw, PROSE + "\n\n- " + KIM), "missing_references")
                    for engine in ("extract_html_text", "extract_markdownify"):
                        self.assertEqual(reason(raw, getattr(extractors, engine)(raw, "https://e.org", "text/html")["markdown"]), "body_received", engine)

    def test_linked_reference_without_a_list_counts(self):
        self.assertEqual(items("<h2>References</h2><p><a href='https://doi.org/10.1/x'>Park Trial</a></p><p><a href='https://e.org/r'>Download references</a></p>"), ["Park Trial"])

    def test_buttons_stay_out_wherever_they_point(self):
        for text in ("Download references", "Export citation", "Share this article", "Copy link", "View all", "Next", "Back to top", "공유", "참고문헌 내려받기"[5:], "더 보기"):
            for href in ("#", "https://e.org/x", "/x", "javascript:void(0)"):
                for line in (f"<p><a href='{href}'>{text}</a></p>", f"<p>{text} <a href='{href}'>X</a></p>"):
                    self.assertEqual(items(f"<h2>References</h2><ol><li>{KIM}</li></ol>{line}"), [KIM], line)
        for line in ("<p>본문 끝 <a href='#top'>위로</a></p>", "<p>문의 <a href='mailto:a@e.org'>편집부</a></p>"):
            self.assertEqual(items(f"<h2>References</h2><ol><li>{KIM}</li></ol>{line}"), [KIM], line)


class EverySectionIsRestored(unittest.TestCase):
    def test_lost_lists_of_every_section_pair_are_added_once(self):
        for one, two in itertools.product(AREAS, repeat=2):
            for kept in ((), (0,), (1,), (0, 1)):
                names = [KIM, "Park Trial 2021"]
                raw = page(AREAS[one] % f"<li>{names[0]}</li>" + "<p>사이 글</p>" + AREAS[two] % f"<li>{names[1]}</li>")
                given = PROSE + "".join(f"\n\n- {names[i]}" for i in kept)
                with mock.patch("trafilatura.extract", return_value=given), self.subTest(one=one, two=two, kept=kept):
                    doc = extractors.extract_trafilatura(raw, "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
                    self.assertEqual([md.count(x) for x in names], [1, 1])
                    self.assertEqual(reason(raw, md), "body_received")

    def test_everything_added_is_also_counted(self):
        for one, two in itertools.product(AREAS, repeat=2):
            tail = AREAS[one] % f"<li>{KIM}</li><li>Lee note</li>" + AREAS[two] % "<li>Park Trial 2021</li>"
            added = extractors._extract_html_references(page(tail).decode())
            self.assertEqual(sorted(added), sorted(items(tail)), (one, two))


if __name__ == "__main__":
    unittest.main()
