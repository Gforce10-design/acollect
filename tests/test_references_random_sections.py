"""판정과 덧붙이기가 참고문헌 구역을 한 번만, 같은 방법으로 읽는지 무작위 구역으로 본다."""
from __future__ import annotations

import random
import re
import unittest
from unittest import mock

from acollect import verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20
KIM = "Kim Trial 2020"


def page(tail):
    return ("<html><head><title>S</title></head><body><article><h1>S</h1><p>" + PROSE + "</p>" + tail + "</article></body></html>").encode()


def reason(raw, md):
    return verdict.classify(markdown=md, raw_body=raw, content_type="text/html").reason


class Maker:
    """참고문헌 구역을 만들면서 정답(항목 글, 목록 항목인가)을 함께 적는다."""

    def __init__(self, seed):
        self.r, self.n, self.truth, self.listed = random.Random(seed), 0, [], []

    def wrap(self, inner):
        for _ in range(self.r.randint(0, 3)):
            inner = self.r.choice(("<div>%s</div>", "<section>%s</section>", "<div class='c'>\n%s\n</div>", "<div><!-- <li>주석 1999</li> -->%s</div>")) % inner
        return inner

    def dress(self, words):
        """글자는 그대로 두고 꾸밈 태그만 입힌다."""
        kind = self.r.randrange(6)
        first, _, rest = words.partition(" ")
        return (words, f"<i>{first}</i> {rest}", f"<span><b>{words}</b></span>", f"{first} <a href='#c{self.n}'>{rest}</a>", f"<a href='https://e.org/{self.n}'>{words}</a>",
                f"<span>{first}</span> <em>{rest}</em>")[kind]

    def name(self, dated=True):
        self.n += 1
        who = f"Writer{chr(96 + self.n % 26 + 1)}{'x' * (self.n // 26)}"
        return self.r.choice((f"{who} Trial", f"{who} J, Lee S. A long study of folding in water at room temperature. Journal of Tests")) + (f" {1990 + self.n % 35}" if dated else "")

    def listing(self):
        out = []
        for _ in range(self.r.randint(1, 4)):
            words = self.name(self.r.random() < 0.8)
            self.truth.append(words)
            self.listed.append(words)
            body = self.dress(words)
            out.append(self.r.choice(("<li>%s</li>", "<li><p>%s</p></li>", "<li><div><span>%s</span></div></li>", "<li id='r'>\n  %s\n</li>")) % body)
        tag = self.r.choice(("ol", "ul"))
        return f"<{tag}>{''.join(out)}</{tag}>"

    def loose(self):
        words, style = self.name(True), self.r.randrange(8)
        self.truth.append(words)
        body = self.dress(words)
        if style == 6:  # 줄 전체를 감싼 링크, 연도 없음
            self.truth[-1] = words = self.name(False)
            return f"<a href='https://e.org/{self.n}'><p>{words}</p></a>"
        if style == 7:
            self.truth[-1] = words = self.name(False)
            return f"<div><a href='https://e.org/{self.n}'><div><p><b>{words}</b></p></div></a></div>"
        return ("<p>%s</p>", "<div>%s</div>", "<blockquote><p>%s</p></blockquote>", "<table><tr><td>%s</td></tr></table>", "<dl><dt>%s</dt></dl>", "<p>%s<br></p>")[style] % body

    def noise(self):
        return self.r.choice(("<p><a href='https://e.org/d'>Download references</a></p>", "<div hidden><ul><li>숨김 2001</li></ul></div>", "<!-- <ol><li>주석 2002</li></ol> -->",
                              "<script>var a='<li>코드 2003</li>'</script>", "<p>  </p>", "<div style='display:none'>숨김 2004</div>"))

    def section(self):
        """목록이 먼저 오고, 그 뒤에 목록·목록 밖 항목·단추가 섞인다."""
        parts = [self.listing()]
        for _ in range(self.r.randint(0, 3)):
            parts.append(self.r.choice((self.listing, self.loose, self.loose, self.noise))())
        inner = "".join(self.wrap(p) for p in parts)
        title = self.r.choice(("References", "VI. References", "참고문헌", "<span>Bibliography</span>", "Works Cited"))
        level = self.r.randint(2, 6)
        heading = f"<h{level}>{title}</h{level}>"
        shape = self.r.randrange(6)
        made = (heading + self.wrap(inner), f"<div>{heading}</div>{inner}", f"<section><header>{heading}</header>{self.wrap(inner)}</section>", f"<div id='references'>{self.wrap(inner)}</div>",
                f"<section class='ref-list'>{heading}{inner}</section>", f"<div class='x bibliography'>{inner}</div>")[shape]
        return made + self.r.choice(("<h2>다음 절</h2><p>본문 2005</p>", "<h3>Funding</h3><ul><li>기금 2006</li></ul>"))


class RandomSections(unittest.TestCase):
    def test_count_verdict_and_restore_agree_with_the_answer_key(self):
        for seed in range(1500):
            made = Maker(seed)
            tail = "".join(made.section() for _ in range(made.r.randint(1, 3)))
            raw = page(tail)
            found, items = extractors.html_references(raw.decode())
            flat = [" ".join(x.split()) for x in items]
            self.assertTrue(found, (seed, tail))
            self.assertEqual(sorted(flat), sorted(made.truth), (seed, tail))
            self.assertEqual(reason(raw, PROSE), "missing_references", (seed, tail))
            for engine in ("extract_html_text", "extract_markdownify"):
                self.assertEqual(reason(raw, getattr(extractors, engine)(raw, "https://e.org", "text/html")["markdown"]), "body_received", (seed, engine, tail))
            keep = [x for x in made.truth if x not in made.listed or made.r.random() < 0.5]
            with mock.patch("trafilatura.extract", return_value=PROSE + "\n\n" + "\n\n".join(keep)):
                doc = extractors.extract_trafilatura(raw, "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
            lines = [re.sub(r"^- ", "", x) for x in md.splitlines()]
            self.assertEqual([lines.count(x) for x in made.truth], [1] * len(made.truth), (seed, tail))
            self.assertEqual(reason(raw, md), "body_received", (seed, tail))


class OneLineServesOneItem(unittest.TestCase):
    SAME = "Harper J, Ellis R, Prentice A, Grove T, Fielding M, Rosenthal O. "

    def test_a_sibling_paper_does_not_stand_in(self):
        for a, b in ((self.SAME + "Highly careful counting. Nature 2021", self.SAME + "Applying the counting model. Herons 2021"),
                     (self.SAME + "Highly careful counting. Nature 2021", self.SAME + "Highly careful counting. Nature 2022"),
                     ("Kim A. " + "Folding of proteins in water at room temperature. Nature 2020", "Lee B. " + "Folding of proteins in water at room temperature. Nature 2020"),
                     (self.SAME + "Highly careful counting", self.SAME + "Highly careful counting. Nature 2021")):
            self.assertEqual(verdict.kept_references(f"- {a}\n\n- {b}", [a, b]), [True, True])
            for left, want in ((a, [True, False]), (b, [False, True])):
                self.assertEqual(verdict.kept_references(f"글\n\n- {left}\n\n글", [a, b]), want, left)
                self.assertEqual(verdict.kept_references(f"글\n\n- {left}\n\n글", [b, a]), want[::-1], left)

    def test_button_lines_may_come_or_go(self):
        item = self.SAME + "Highly careful counting. Nature 2021"
        self.assertEqual(verdict.kept_references(item + "\n\n[CrossRef](https://e.org) Google Scholar", [item]), [True])
        for md in (item, item + " CrossRef Google Scholar", "7.\n\n" + item, "7. " + item + "\nCrossRef\nGoogle Scholar"):
            self.assertEqual(verdict.kept_references(md, ["7.\n" + item + "\nCrossRef\nGoogle Scholar"]), [True], md)


class LeadingMarks(unittest.TestCase):
    def test_back_reference_numbers_do_not_matter(self):
        for line in ("4. [1](#a) [2](#b) Selby DJ. Folding 2003", "- ↑ 1 2 Selby DJ. Folding 2003", "- ^ 1 2 Selby DJ. Folding 2003")[1:]:
            self.assertEqual(verdict.kept_references(line, ["1 2 Selby DJ. Folding 2003"]), [True], line)
        self.assertEqual(verdict.kept_references("2003 Folding", ["2004 Folding"]), [False])


class SureOnlyWhenNothingStandsBetween(unittest.TestCase):
    def test_lists_after_other_words_are_counted_but_not_added(self):
        for between, sure in (("", True), ("<p> </p>", True), ("<div></div>", True), ("<p>Choi 2019</p>", True), ("<p>없음</p>", False), ("<nav>메뉴</nav>", False), ("글", False),
                              ("<p>Share this</p>", False), ("<p><a href='/d'>Download references</a></p>", True), ("<p>참고문헌 내려받기</p>", True), ("<p>Show related articles</p>", False)):
            for wrap in ("%s", "<div>%s</div>", "<div><section>%s</section></div>"):
                tail = "<h2>References</h2>" + between + wrap % f"<ol><li>{KIM}</li></ol>"
                self.assertIn(KIM, extractors.html_references(page(tail).decode())[1], tail)
                self.assertEqual(KIM in extractors._extract_html_references(page(tail).decode()), sure, tail)


if __name__ == "__main__":
    unittest.main()
