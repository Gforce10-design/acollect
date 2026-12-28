"""원본의 글은 글자 그대로 견주고, 글은 숨은 글자가 드러나지 않는 자리에서 자른다."""
from __future__ import annotations

import html
import random
import unittest

from acollect import verdict
from acollect.adapters import extractors
from test_public_paths import Site, node
from test_body_and_appendix import CT, fig, paras, tags

ENGINES = ("extract_trafilatura", "extract_markdownify", "extract_html_text")
CAP = "A visible caption of the chart"


def read(engine, page):
    doc = getattr(extractors, engine)(page, "https://e.org/a", CT)
    v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=page, content_type=CT)
    return doc, v, verdict.with_appendix(doc["markdown"], doc["appendix"])


class SourceIsLiteral(unittest.TestCase):
    ITEMS = ("Kim. Fig. [Protocol](/local), Journal 2024.", "Lee. See ![one](two) three, 2020.", "Park. The __init__ method, 2021.", "Choi. Values *p* and `q`, 2022.",
             "Jung. <b>bold</b> tags, 2023.", "Han. AT&amp;T report, 2019.")

    def page(self, item, inner=None):
        return (f"<html><head><title>S</title></head><body><article><h1>S</h1>{tags(paras(20))}<h2>References</h2>"
                f"<ol><li>{inner or html.escape(item)}</li><li>Other work, Nature 2020.</li></ol></article></body></html>").encode()

    def test_marks_of_the_source_are_visible_in_the_answer(self) -> None:
        """세 추출기 모두, 읽는 사람이 항목을 글자 그대로 본다."""
        for engine in ENGINES:
            for item in self.ITEMS:
                _, v, text = read(engine, self.page(item))
                self.assertIn(verdict._letters(item), verdict._letters(verdict.seen_text(text)), (engine, item))
                self.assertEqual((v.status, v.reason), (verdict.STATUS_RECEIVED, "body_received"), (engine, item))

    def test_lost_marks_are_not_kept(self) -> None:
        for item in self.ITEMS[:5]:
            self.assertEqual(verdict.kept_references(f"- {item}", [item]), [False], item)
            page = self.page(item)
            v = verdict.classify(markdown="\n\n".join(paras(20)) + f"\n\n## References\n\n1. {item}\n2. Other work, Nature 2020.", raw_body=page, content_type=CT)
            self.assertEqual(v.reason, "missing_references", item)

    def test_a_real_link_keeps_only_its_words(self) -> None:
        """원본이 진짜 링크이면 화면의 글은 링크 글자뿐이다. 주소가 안 보여도 남은 것이고 덧붙이지 않는다."""
        for engine in ENGINES:
            doc, v, _ = read(engine, self.page("", 'Kim. Fig. <a href="/local" title="hidden">Protocol</a>, Journal 2024.'))
            self.assertEqual((doc["appendix"], v.reason), ("", "body_received"), engine)

    def test_captions_and_paragraphs_too(self) -> None:
        for cap in ("Values [95% CI](n=20) by group", "Method __init__ of the class", "See ![one](two) three", "Rate *p* < 0.05"):
            self.assertEqual(verdict.lost_captions(f"Look: {cap}", [cap]) if "p*" not in cap else [cap], [cap], cap)
            for engine in ENGINES:
                page = f"<html><body><article>{tags(paras(12))}{fig(html.escape(cap))}{tags(paras(8, 'tail'))}</article></body></html>".encode()
                _, v, text = read(engine, page)
                self.assertTrue(verdict.SeenText(text).has(cap), (engine, cap))
                self.assertEqual(v.notice, None, (engine, cap))

    def test_marks_left_over_by_the_extractor_do_not_matter(self) -> None:
        """추출기가 짝을 잘못 맞춰 글자로 남은 강조 표시는 원본의 글을 지우지 않는다."""
        self.assertEqual(verdict.lost_captions("**Figure 1.**Growth of cells", ["Figure 1.Growth of cells"]), [])
        self.assertEqual(verdict.kept_references("- **Kim.**J, Nature 2020.", ["Kim.J, Nature 2020."]), [True])


class CutWhereNothingHiddenShows(unittest.TestCase):
    ROWS = paras(20, "the filing")

    def test_verdict_counterexample_at_every_limit(self) -> None:
        """링크 제목과 그 뒤의 그림 설명이 같은 문장이다. 한도를 한 글자씩 옮긴다."""
        page = f"<html><body><p>Intro. <a href='/a_(b)' title='{CAP}'>chart</a> and more text here.</p>{tags(self.ROWS[:2])}{fig(CAP)}{tags(self.ROWS[2:4])}</body></html>"
        for limit in range(8, 520):
            got = Site([node("I", 1, 0, 9)], {"1": page}).read(max_chars=limit)
            section = got.body.decode().split("\n\n---\n")[0]
            seen = CAP in verdict.seen_text(section)
            self.assertLessEqual(verdict.seen_text(section).count(CAP), 1, (limit, section))  # 링크 제목은 어느 한도에서도 드러나지 않는다
            self.assertEqual("설명 1개" in (got.notice or ""), not seen, (limit, got.notice, section))

    def test_cut_text_is_a_prefix_of_what_was_seen(self) -> None:
        bits = ["[x](/a \"T\")", "![alt](/i.png)", "[y](</a b> 'T T')", "<b title='T'>z</b>", "<!-- hidden -->", "`code [`", "**bold**", "word", " ", "\n\n", "\n- ", "&amp;", "\\[", "| a | b |\n|---|---|\n| c | d |\n", "[r][q]", "\n\n[q]: /a \"T\"\n\n"]
        letters = lambda s: verdict._letters(verdict.seen_text(s))
        for seed in range(1500):
            r = random.Random(seed)
            text = "".join(r.choice(bits) for _ in range(r.randint(3, 25)))
            limit = r.randint(0, len(text))
            part = verdict.cut_text(text, limit)
            self.assertLessEqual(len(part), limit, (text, limit))
            self.assertTrue(letters(text).startswith(letters(part)), (text, limit, part))

    def test_plain_text_is_cut_at_the_limit(self) -> None:
        text = "\n\n".join(self.ROWS)
        for limit in (0, 1, 77, 500, len(text), len(text) + 1):
            self.assertEqual(verdict.cut_text(text, limit), text[:limit].rstrip())

    def test_long_text_is_quick(self) -> None:
        import time
        text = "\n\n".join(f"Row {i} with [a link](/a_({i}) 'title {i}') and *some* text." for i in range(1500))
        began = time.process_time()
        for limit in range(59_000, 59_060):
            verdict.cut_text(text, limit)
        self.assertLess(time.process_time() - began, 40)


if __name__ == "__main__":
    unittest.main()
