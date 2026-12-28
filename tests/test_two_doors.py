"""글자를 넣는 문(escape)과 출력을 자르는 함수(cut_text)의 성질."""
from __future__ import annotations

import random
import re
import unittest
from pathlib import Path

from acollect import verdict
from acollect.adapters import extractors, oa, public_apis
from test_body_and_appendix import CT

MARKS = list("[]()*_`<>#|\\\\!~&=+-:.{}$^'\"") + ["](", "](/a)", "![", "**", "__", "```", "~~~", "---", "===", "&amp;", "<b>", "<!--", "-->", "[r]: /a", "1.", "2)", "http://e.org/a_b", "\\\\*", "|---|", "    ", "\t", "\n"]
WORDS = ["a", "Kim", "가나", "2020", "x", " ", " "]
plain = lambda s: verdict._letters(s)


class EscapeDoor(unittest.TestCase):
    def test_what_goes_in_is_what_is_seen(self) -> None:
        for seed in range(6000):
            r = random.Random(seed)
            x = "".join(r.choice(MARKS if r.random() < 0.6 else WORDS) for _ in range(r.randint(1, 9)))
            e = verdict.escape(x)
            self.assertNotIn("\n", e)
            for before, after in (("", ""), ("- ", ""), ("## ", ""), ("본문\n\n- 앞\n- ", "\n- 뒤"), ("a\n", "\nb")):
                want = plain(re.sub(r"^#+ |- ", "", before) if before.startswith("#") else before.replace("- ", "")) + plain(x) + plain(after.replace("- ", ""))
                self.assertEqual(plain(verdict.seen_text(before + e + after)), want, (x, e, before))

    def test_ordinary_text_is_left_alone(self) -> None:
        for x in ("Figure 1. Growth of cells (n = 20), 5% rule", "snake_case and x < 5", "Kim J. et al., Nature 2021; doi:10.1/a_b", "단백질 접힘 - 2020 & 2021", "-RNA replication"):
            self.assertEqual(verdict.escape(x), x)
        self.assertEqual(verdict.escape("[7] Kim 2020"), "\\[7\\] Kim 2020")  # 대괄호는 다른 곳의 링크 정의와 만날 수 있어 언제나 이스케이프한다

    def test_every_place_that_writes_plain_text(self) -> None:
        bad = "See [P](/l), *a* and __b__ <i>c</i>"
        xml = f"<article><article-title>{bad.replace('<', '&lt;')}</article-title><body><title>{bad.replace('<', '&lt;')}</title><p>{bad.replace('<', '&lt;')}</p></body></article>"
        self.assertEqual(plain(verdict.seen_text(oa.jats_text(xml.encode()))), plain(bad * 3))
        page = "<html><body><h2>{0}</h2><ul><li>{0}</li></ul><p>{0}</p><p>[x](/a</p><p>'t')</p>[y](/b<br>'t')</body></html>".format(bad.replace("<", "&lt;"))
        md = extractors.extract_html_text(page.encode(), "https://e.org", CT)["markdown"]
        self.assertEqual(plain(verdict.seen_text(md)), plain(bad * 3 + "[x](/a't')[y](/b't')"))
        self.assertNotIn("\ue000", md)


class OneWayToCut(unittest.TestCase):
    def test_a_table_larger_than_the_room_is_shown_as_its_rows(self) -> None:
        table = "| 항목 | 값 |\n|---|---|\n" + "".join(f"| 매출 {i} | [{i}](/x_{i} 'hidden') |\n" for i in range(200))
        got = verdict.cut_text("## 재무\n\n" + table, 300)
        self.assertTrue(got.startswith("## 재무\n\n항목 값\n\n매출 0 0\n\n") and 250 < len(got) <= 300, got)
        self.assertNotIn("hidden", got)

    def test_blocks_that_fit_are_kept_as_they_are(self) -> None:
        text = "First [a](/b 't').\n\n- one\n- two\n\n```\ncode\n```\n\nLast paragraph."
        self.assertEqual(verdict.cut_text(text, len(text) - 1), "First [a](/b 't').\n\n- one\n- two\n\ncode\n\nLast paragraph.")  # 코드 울타리를 버리면 보이는 글이 모두 들어간다

    def test_room_left_by_a_menu_of_long_links_is_used(self) -> None:
        menu = "".join(f"* [M{i}](https://example.org/{'x' * 200}/{i})\n" for i in range(10))
        got = verdict.cut_text(menu + "\nThe story starts here.\n\nSecond paragraph.", 500)
        self.assertTrue(got.startswith("M0\n\nM1") and got.endswith("The story starts here.\n\nSecond paragraph."), got)

    def test_definitions_that_are_cut_off_do_not_uncover_a_link(self) -> None:
        text = "Plain start.\n\nSee [x][r] here.\n\nMore words follow.\n\n[r]: /a 'T'"
        for limit in range(len(text)):
            self.assertNotIn("[r]", verdict.seen_text(verdict.cut_text(text, limit)))


if __name__ == "__main__":
    unittest.main()
