"""자른 글이 충분히 남는가, 덧붙이기는 본문 구역 안에서만 하는가, 원문의 글자가 사라지지 않는가."""
from __future__ import annotations

import random
import unittest

from acollect import verdict
from acollect.adapters import extractors
from test_body_and_appendix import fig, paras, tags
from test_literal_source_and_safe_cut import ENGINES, read

letters = lambda s: verdict._letters(verdict.seen_text(s))


def size(markdown: str) -> int:
    """보이는 글의 길이. 줄바꿈도 한 글자로 센다."""
    return sum(len(line.strip()) + 1 for line in verdict.seen_text(markdown).split("\n") if line.strip())


def as_text(markdown: str) -> str:
    """보이는 글만으로 쓴 글. 이것이 한도에 들면 하나도 빠지면 안 된다."""
    return "\n\n".join(verdict.escape(line) for line in verdict.seen_text(markdown).split("\n") if line.strip())


class EnoughIsLeft(unittest.TestCase):
    def check(self, text: str, limit: int) -> None:
        part = verdict.cut_text(text, limit)
        self.assertLessEqual(len(part), limit)
        self.assertTrue(letters(text).startswith(letters(part)), (text, limit, part))
        if len(as_text(text)) <= limit:
            self.assertEqual(letters(part), letters(text), (text, limit, part))
        elif limit >= 20:
            self.assertGreaterEqual(size(part) * 2, limit - 6, (text, limit, part))  # 6: 마지막 줄 사이와 이스케이프 한 글자가 들어가지 못하는 자리

    def test_definitions_and_long_addresses(self) -> None:
        far = "/" + "x" * 90
        texts = [f"Read [the report][r] and [q] today.\n\nMore words follow here.\n\n[r]: {far} \"T\"\n[q]: {far}\n",
                 f"Note[^1] in the text.\n\nSecond paragraph.\n\n[^1]: The note itself is here {far}.",
                 "\n\n".join(f"[Item {i}]({far} 'hidden')" for i in range(12)), "| a | b |\n|---|---|\n" + "".join(f"| r{i} | [v{i}]({far}) |\n" for i in range(12)),
                 f"<!-- {far * 3} -->\n\nSeen after a comment.\n\n![]({far})\n\nSeen after a picture.", "(*[_`" * 60, "- a\n" * 80]
        for text in texts:
            for limit in (*range(0, 130), 200, 400, 900):
                self.check(text, limit)
        for limit in (25, 45, 75):
            for text in texts[:4]:
                self.assertTrue(letters(verdict.cut_text(text, limit)), (limit, text))

    def test_random_documents(self) -> None:
        bits = ["[one][r] ", "[q] ", "plain words ", "*em* ", "\\[ ", "\n\n", "\n- item [two][q]", "\n1. ", "\n\n[r]: /aaaaaaaaaaaaaaaa 'T'\n\n", "\n\n[q]: /bbbbbbbbbbbb\n\n", "\n\n## Head [q]\n\n",
                "`c` ", "[z](/" + "w" * 40 + ") ", "\n\n| a | [b][r] |\n|---|---|\n| c | d |\n\n", "<b>x</b> ", "\n\n```\ncode [q]\n```\n\n", "![p](/i.png) ", "Long plain sentence that carries most of the text. "]
        for seed in range(2500):
            r = random.Random(seed)
            text = "".join(r.choice(bits) for _ in range(r.randint(4, 30)))
            self.check(text, r.randint(0, len(text)))

    def test_links_stay_when_there_is_room(self) -> None:
        text = "\n\n".join(f"Paragraph {i} has [a link](/{i}) and enough plain words to carry it." for i in range(40))
        part = verdict.cut_text(text, 1000)
        self.assertGreater(part.count("](/"), 10)


class PlainTextBesideDefinitions(unittest.TestCase):
    def test_bracketed_text_is_not_turned_into_a_link(self) -> None:
        """본문에 링크 정의가 있어도 덧붙인 「[1]」은 글자로 남는다."""
        item, cap = "[1] Kim, Nature 2020.", "Panel [q] of the figure"
        page = f"<html><body><article>{tags(paras(10))}{fig(cap)}{tags(paras(5, 'end'))}<h2>References</h2><ol><li>{item}</li></ol></article></body></html>"
        body = "\n\n".join(paras(10) + paras(5, "end")) + "\n\n[1]: /a\n[q]: /b"
        text = verdict.with_appendix(body, extractors._appendix(page, body))
        for want in (item, cap):
            self.assertIn(verdict._letters(want), letters(text))
        self.assertEqual(verdict.escape_beside(item, "No definitions here."), "\\[1\\] Kim, Nature 2020.")  # 정의가 없어도 대괄호는 이스케이프한다

    def test_cut_text_with_a_code_block_that_looks_like_a_link(self) -> None:
        text = "[q]: /b\n\nSee [q].\n\n```\ncode [q]\n```\n\n[far](/" + "w" * 80 + ") end"
        for limit in range(20, len(text)):
            self.assertTrue(letters(text).startswith(letters(verdict.cut_text(text, limit))))
            self.assertTrue(verdict.cut_text(text, limit), limit)


class OnlyInsideTheBody(unittest.TestCase):
    ITEM = "Kim. The __init__ method, Nature 2020."
    LIST = f"<h2>References</h2><ol><li>{ITEM}</li></ol>"

    def appended(self, engine, html_text):
        return read(engine, f"<html><head><title>S</title></head><body>{html_text}</body></html>".encode())

    def test_skipped_places_inside_and_outside_the_article(self) -> None:
        body = tags(paras(20))
        for tag in ("nav", "header", "footer", "aside", "div role='navigation'", "div role='complementary'"):
            box = f"<{tag}><div>{self.LIST}</div></{tag.split()[0]}>"
            for page in (f"{box}<article>{body}</article>", f"<article>{body}</article>{box}", f"<article>{body}{box}</article>"):
                for engine in ENGINES:
                    self.assertEqual(self.appended(engine, page)[0]["appendix"], "", (engine, tag))

    def test_a_skipped_box_between_the_title_and_the_list(self) -> None:
        page = f"<article>{tags(paras(20))}<h2>References</h2><aside><ol><li>{self.ITEM}</li></ol></aside></article>"
        for engine in ENGINES:
            self.assertEqual(self.appended(engine, page)[0]["appendix"], "", engine)

    def test_the_list_of_the_body_is_appended(self) -> None:
        body = tags(paras(20))
        for page in (f"<article>{body}{self.LIST}</article>", f"<div>{body}{self.LIST}</div>", f"<article>{body}<section>{self.LIST}</section></article>",
                     f"<article>{body}<section class='references'><ol><li>{self.ITEM}</li></ol></section></article><nav>{self.LIST}</nav>"):
            for engine in ENGINES:
                doc, v, text = self.appended(engine, page)
                self.assertIn(verdict._letters(self.ITEM), letters(text), (engine, page[-200:]))
                self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None), (engine, page[-200:]))

    def test_no_body_no_appendix(self) -> None:
        root = extractors._visible_root(f"<html><body><article>{self.LIST}</article></body></html>")
        self.assertIsNone(extractors.body_area(root, "Something else entirely, not on this page at all.").inside)
        self.assertEqual(extractors._references_appendix(f"<html><body><article>{self.LIST}</article></body></html>", "Something else entirely, not on this page."), "")

    def test_captions_and_references_use_the_same_area(self) -> None:
        seen = []
        real = extractors.body_area
        extractors.body_area = lambda root, body: seen.append(1) or real(root, body)
        try:
            page = f"<html><body><article>{tags(paras(10))}{fig('Own __x__.')}{tags(paras(5, 'end'))}{self.LIST}</article></body></html>"
            got = extractors._appendix(page, "\n\n".join(paras(10) + paras(5, "end")))
        finally:
            extractors.body_area = real
        self.assertEqual(len(seen), 2)
        self.assertIn("Own", got)
        self.assertIn("Kim", got)


class NoCharacterIsUsedAsASign(unittest.TestCase):
    def test_private_characters_anywhere(self) -> None:
        for ch in ("\ue000", "\ue001", "\uf8ff", "\U000f0000", "\u21b5", "\u241e"):
            for text in (ch + "Start", "In" + ch + "side", "End" + ch, ch + " - item", ch):
                page = f"<html><body><h2>{text}</h2><ul><li>{text}</li></ul><p>{text}</p>{tags(paras(3))}</body></html>".encode()
                for engine in ("extract_html_text", "extract_markdownify"):
                    seen = letters(getattr(extractors, engine)(page, "https://e.org", "text/html; charset=utf-8")["markdown"])
                    self.assertEqual(seen.count(verdict._letters(text)) >= 3, True, (engine, text))

    def test_reference_text_keeps_the_arrow_and_drops_only_the_button(self) -> None:
        for item, want in (("Kim \u21b5 Lee, 2020.", "Kim \u21b5 Lee, 2020."), ("<a href='#r1'>\u21b5</a>Kim, 2020.", "Kim, 2020."), ("\ue000Kim, 2020.", "\ue000Kim, 2020.")):
            self.assertEqual(extractors._extract_html_references(f"<html><body><h2>References</h2><ol><li>{item}</li></ol></body></html>"), [want])


if __name__ == "__main__":
    unittest.main()
