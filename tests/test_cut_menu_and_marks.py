"""뒤에 적힌 링크 정의, 메뉴·꼬리말의 목록, 내부 표시와 같은 글자."""
from __future__ import annotations

import random
import unittest

from acollect import verdict
from test_body_and_appendix import paras, tags
from test_literal_source_and_safe_cut import ENGINES, read

letters = lambda s: verdict._letters(verdict.seen_text(s))


class DefinitionsWrittenLater(unittest.TestCase):
    def test_first_paragraph_survives_when_its_definition_is_cut(self) -> None:
        """한도를 한 글자씩 옮겨도 자리만큼 남고, 주소와 제목은 드러나지 않는다."""
        for link, seen in (("[the full report][r]", "the full report"), ("[r][]", "r"), ("[r]", "r"), ("![alt words][r] chart", "chart")):
            text = f"See {link} for it.\n\n[r]: https://e.org/{'x' * 60} \"A hidden title\"\n\nLast words here."
            want = f"See {seen} for it.\n\nLast words here."
            for limit in range(0, len(text)):
                part = verdict.cut_text(text, limit)
                self.assertLessEqual(len(part), limit)
                self.assertTrue(letters(want).startswith(letters(part)), (limit, part))
                self.assertNotIn("hidden", part if limit < 60 else "")
                self.assertGreaterEqual(len(letters(part)), min(limit, len(want)) // 2, (limit, part))

    def test_definition_that_stays_keeps_the_link(self) -> None:
        text = "[r]: /a 'T'\n\nSee [one][r] here.\n\n" + "word " * 50
        self.assertTrue(verdict.cut_text(text, 60).startswith("[r]: /a 'T'\n\nSee [one][r] here.\n\nword"))

    def test_other_blocks_with_later_definitions(self) -> None:
        for block, seen in (("- [one][r]\n- [two][r]", "onetwo"), ("## [one][r]", "one"), ("| [one][r] | b |\n|---|---|\n| c | [d][r] |", "onebcd"), ("> [one][r]", "one")):
            text = f"{block}\n\nMiddle.\n\n" + "tail " * 40 + f"\n\n[r]: /{'y' * 80}"
            self.assertTrue(letters(verdict.cut_text(text, 80)).startswith(seen + "Middle.tail"), block)

    def test_random_references_leave_no_large_hole(self) -> None:
        bits = ["[one][r] ", "[q] ", "plain words ", "*em* ", "\n\n", "\n- item [two][q]", "\n\n[r]: /aaaaaaaaaaaaaaaa 'T'\n\n", "\n\n[q]: /bbbbbbbbbbbb\n\n", "\n\n## Head [q]\n\n", "`c` "]
        for seed in range(1500):
            r = random.Random(seed)
            text = "".join(r.choice(bits) for _ in range(r.randint(4, 30)))
            limit = r.randint(0, len(text))
            part = verdict.cut_text(text, limit)
            whole = letters(text)
            self.assertLessEqual(len(part), limit)
            self.assertTrue(whole.startswith(letters(part)), (text, limit, part))
            if limit >= 20 and len(whole) >= 20:
                self.assertGreaterEqual(len(part), min(limit, len(whole)) // 2, (text, limit, part))  # 함께 남은 링크 정의도 자리를 쓴다

    def test_many_references_are_quick(self) -> None:
        import time
        text = "\n\n".join(f"Row {i} with [a link][k{i}] inside." for i in range(1500)) + "\n\n" + "\n".join(f"[k{i}]: /{i} 't'" for i in range(1500))
        began = time.process_time()
        part = verdict.cut_text(text, 40_000)
        self.assertLess(time.process_time() - began, 10)
        self.assertTrue(letters(text).startswith(letters(part)))
        self.assertGreater(len(part), 35_000)


LINKS = "<h2>References</h2><ul><li>API reference 2024</li><li>Unrelated Site, 2023.</li></ul>"
OWN = "<h2>References</h2><ol><li>Kim. The __init__ method, Nature 2020.</li></ol>"


class ListsOutsideTheArticle(unittest.TestCase):
    def page(self, before="", inside="", after=""):
        return f"<html><head><title>S</title></head><body>{before}<article><h1>S</h1>{tags(paras(20))}{inside}</article>{after}</body></html>".encode()

    def test_menu_and_page_edges_are_not_appended(self) -> None:
        """기사와 별개인 메뉴·머리말·꼬리말의 목록은 기사 끝에 붙지 않는다."""
        for tag in ("nav", "footer", "header", "div role='navigation'", "div role='contentinfo'"):
            box = f"<{tag}><div>{LINKS}</div></{tag.split()[0]}>"
            for page in (self.page(before=box), self.page(after=box)):
                for engine in ENGINES:
                    doc, v, _ = read(engine, page)
                    self.assertEqual(doc["appendix"], "", (engine, tag))
                    if "nav" in tag:
                        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None), (engine, tag))

    def test_a_box_named_references_in_the_page_footer(self) -> None:
        box = "<footer><div class='references'><ul><li>Unrelated Site, 2023.</li></ul></div></footer>"
        for engine in ENGINES:
            self.assertEqual(read(engine, self.page(after=box))[0]["appendix"], "", engine)

    def test_footer_list_is_still_told(self) -> None:
        """꼬리말의 참고문헌은 기사 안팎 모두 덧붙이지 않되 말없이 빠뜨리지도 않는다."""
        for page in (self.page(after=f"<footer>{OWN}</footer>"), self.page(inside=f"<footer>{OWN}</footer>"), self.page(after=f"<div>{OWN}</div>")):
            doc, v, _ = read("extract_trafilatura", page)
            if "Kim" not in doc["markdown"]:
                self.assertEqual((doc["appendix"], v.status, v.reason), ("", verdict.STATUS_PARTIAL, "missing_references"))
        doc, v, _ = read("extract_html_text", self.page(inside=f"<footer>{OWN}</footer>"))
        self.assertEqual((doc["appendix"], v.reason), ("", "missing_references"))

    def test_references_of_the_article_are_still_appended(self) -> None:
        shapes = (OWN, "<section><header><h2>References</h2></header><ol><li>Kim. The __init__ method, Nature 2020.</li></ol></section>")
        for inside in shapes:
            for engine in ENGINES:
                _, v, text = read(engine, self.page(before=f"<nav>{LINKS}</nav>", inside=inside))
                self.assertIn("Kim.The__init__method,Nature2020.", letters(text), (engine, inside))
                self.assertNotIn("Unrelated", text if engine != "extract_markdownify" else "", (engine, inside))
                self.assertEqual(v.status, verdict.STATUS_RECEIVED, (engine, inside))
        title_box = "<header><h2>References</h2></header><ol><li>Kim. The __init__ method, Nature 2020.</li></ol>"
        self.assertIn("Kim.The__init__method", letters(read("extract_html_text", f"<html><body>{tags(paras(20))}{title_box}</body></html>".encode())[2]))


class MarksAreNotCharacters(unittest.TestCase):
    def test_every_source_character_stays(self) -> None:
        """어떤 글자로 시작해도 원문의 글자는 그대로 남는다."""
        for ch in ("\ue000", "\ue000- ", "\ue000## ", "\ue001", "\uf8ff", "- ", "# "):
            for shape in ("<p>{}</p>", "<ul><li>{}</li></ul>", "<h2>{}</h2>", "<p>a<br>{}</p>"):
                page = f"<html><body>{shape.format(ch + 'Original words')}{tags(paras(3))}</body></html>".encode()
                doc, _, _ = read("extract_html_text", page)
                self.assertIn(verdict._letters(ch + "Original words"), letters(doc["markdown"]), (ch, shape))

    def test_own_marks_still_work(self) -> None:
        doc, _, _ = read("extract_html_text", b"<html><body><h1>T</h1><p>a  b\n  c</p><ul><li>x</li><li>y</li></ul><h3>U</h3></body></html>")
        self.assertEqual(doc["markdown"], "# T\n\na b\nc\n\n- x\n\n- y\n\n### U")


if __name__ == "__main__":
    unittest.main()
