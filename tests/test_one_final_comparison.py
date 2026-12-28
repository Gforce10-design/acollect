"""끝난 글과 원본 화면의 마지막 견줌.

판정은 한 곳: 끝난 글을 화면 글로 바꿔 원본 화면 글과 순서대로 견준다. 구역은 서로 물리지 않는다. 어떤 입력에도 시간 안에 끝난다.
"""
from __future__ import annotations

import dataclasses
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from acollect import config, core, verdict
from acollect.adapters import FetchResult, extractors
from acollect.store import Store
from test_public_paths import DART, Site, node
from test_body_and_appendix import CT, paras, tags

L = verdict._letters
letters = lambda s: L(verdict.seen_text(s) or "")
wrap = "<html><body>{}</body></html>".format
BODY = tags(paras(4, "the filing"))
ARTICLE = "<html><head><title>Story</title></head><body><article><h1>A story</h1>{}</article></body></html>"


def through_core(got: FetchResult, url: str = "https://e.org/story"):
    with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), \
            mock.patch.object(core.netguard, "check_and_pin_url"):
        store, saved = Store(Path(d)), {}
        save = store.save
        store.save = lambda **kw: saved.update(kw) or save(**kw)
        out = core.read(config.load(), url, store)
        store.close()
    return out, saved["meta"]


def page(html: str) -> FetchResult:
    return FetchResult(url="https://e.org/story", final_url="https://e.org/story", status=200, body=html.encode(), content_type=CT, engine="urllib")


class TheComparison(unittest.TestCase):
    """verdict.shown_gap: 보이는 줄마다 원본의 줄 통째들을 순서대로 이은 것이어야 한다."""

    SOURCE = ["Menu", "Title of it", "First paragraph, with [brackets] & marks.", "Second one.", "Footer"]

    def gap(self, md, source=None, inserted=(), **k):
        got = verdict.shown_gap(md, self.SOURCE if source is None else source, inserted, **k)
        return got.letters, got.lines

    def test_same_text_in_any_markdown_shape(self) -> None:
        md = "# Title of it\n\nFirst paragraph, with \\[brackets\\] &amp; **marks**.\n\n> Second one."
        self.assertEqual(self.gap(md), (0, 0))  # 메뉴와 꼬리말을 뺀 것은 본문만 고르는 추출기가 하는 일이다
        self.assertEqual(self.gap(md, whole=True), (len("MenuFooter"), 2))  # 화면을 통째로 바꾸는 변환기라면 빠진 줄이다
        self.assertEqual(self.gap("Menu\n\n" + md + "\n\nFooter", whole=True), (0, 0))

    def test_a_missing_first_letter_a_changed_letter_and_a_changed_order(self) -> None:
        self.assertEqual(self.gap("# Literal label must stay.", ["# Literal label must stay."]), (len("Literallabelmuststay."), 1))  # #이 제목 표시로 읽혔다
        self.assertEqual(self.gap("\\# Literal label must stay.", ["# Literal label must stay."]), (0, 0))
        self.assertEqual(self.gap("A & B stay", ["A &amp; B stay"]), (len("A&Bstay"), 1))
        self.assertEqual(self.gap("Second one.\n\nTitle of it"), (len("Titleofit"), 1))  # 글자 수가 같아도 순서가 다르면 다르다
        self.assertEqual(self.gap("Title of it and more"), (len("Titleofitandmore"), 1))  # 원본에 없는 글자가 보인다
        self.assertEqual(self.gap("First paragraph, with\n\nSecond one."), (len("[brackets]&marks."), 1))  # 원본의 줄이 도중에 끊겼다

    def test_one_source_line_shown_as_several_lines_and_several_as_one(self) -> None:
        self.assertEqual(self.gap("First paragraph,  \nwith \\[brackets\\] & marks."), (0, 0))
        self.assertEqual(self.gap("| Menu | Title of it |\n|---|---|\n| Second one. | Footer |"), (0, 0))  # 표의 한 행은 칸들을 이은 한 줄이다
        self.assertEqual(self.gap("Title of it Second one."), (0, 0))

    def test_numbers_the_parser_adds_and_text_the_tool_adds(self) -> None:
        self.assertEqual(self.gap("1. Title of it\n2. Second one."), (0, 0))  # 번호는 분석기가 붙인 것이다
        self.assertEqual(self.gap("1. x", ["1. x"]), (0, 0))  # 원본에 적힌 번호는 그대로 견준다
        md = "Title of it\n\n## References\n\n- Kim, Nature 2020."
        self.assertEqual(self.gap(md), (len("ReferencesKim,Nature2020."), 2))
        self.assertEqual(self.gap(md, inserted=["References", "Kim, Nature 2020."]), (0, 0))

    def test_a_line_the_extractor_wrote_but_the_screen_does_not_show(self) -> None:
        """본문만 고르는 추출기는 원본의 줄을 건너뛰어도 된다. 그러나 적어 놓은 줄이 문법으로 읽혀 통째로 사라진 것은 건너뛴 것이 아니다."""
        source = ["Menu", "Title of it", "<!-- Printed words after the opener", "Second one.", "[q]: https://x.org/a", "===", "Third [q] one.", "Footer", "Second one."]
        self.assertEqual(self.gap("Title of it\n\nSecond one.", source), (0, 0))  # 고르지 않은 줄들
        self.assertEqual(self.gap("Title of it\n\n<!-- **Printed** words after the opener\n\nSecond one.", source), (len("Secondone.") + len("<!--Printedwordsaftertheopener"), 2))  # 주석이 뒤의 문단까지 가렸다
        self.assertEqual(self.gap("Title of it\n\n\\<!-- **Printed** words after the opener\n\nSecond one.", source), (0, 0))
        self.assertEqual(self.gap("Title of it\n\nSecond one.\n\n[q]: https://x.org/a", source), (len("[q]:https://x.org/a"), 1))  # 링크 정의로 읽혔다
        self.assertEqual(self.gap("Title of it\n\nSecond one.\n===\n\nFooter", source), (3, 1))  # 밑줄 표시로 읽혀 앞 줄이 제목이 됐다
        self.assertEqual(self.gap("Title of it\n\nSecond one.\n\nFooter\n\nSecond one.", source), (0, 0))  # 같은 줄이 두 번 있고 두 번 보인다
        self.assertEqual(self.gap("- Second one.\n\nFooter", source), (0, 0))  # 원본에 두 번 있는 줄을 한 번만 골랐다. 사라진 것이 아니다
        self.assertEqual(self.gap("Second one.\n\n<!-- hidden\n\nSecond one.", source), (len("Secondone."), 1))  # 두 번 적었는데 한 번만 보인다

    def test_short_lines_do_not_mislead_the_search(self) -> None:
        source = ["a", "ab", "abstract", "a", "abstract of the work", "b"]
        self.assertEqual(self.gap("abstract of the work\n\nb", source), (0, 0))
        self.assertEqual(self.gap("a\n\nab\n\nabstract\n\na\n\nabstract of the work\n\nb", source, whole=True), (0, 0))

    def test_no_parser_and_no_time(self) -> None:
        got = verdict.shown_gap("Title of it\n\n" * 500, self.SOURCE, until=time.monotonic() - 1)
        self.assertTrue(got.unchecked)
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertIsNone(verdict.shown_gap("a", ["a"]))

    def test_inserted_text_must_sit_in_one_line(self) -> None:
        """두 문단에 걸쳐 이어 붙여야 맞는 것은 같은 글이 아니다."""
        self.assertEqual(verdict.inserted_lost("readable\n\ntext", ["readabletext"]), 1)
        self.assertEqual(verdict.inserted_lost("readable text", ["readabletext"]), 0)
        self.assertEqual(verdict.inserted_lost("- a: one\n- b: two", ["one", "two"]), 0)
        self.assertEqual(verdict.inserted_lost("- b: two\n- a: one", ["one", "two"]), 1)


class VerdictCounterexample1(unittest.TestCase):
    """글자와 서식이 섞인 문단에서 앞 글자가 빠지면 「차이 없음」이 아니다. 되살렸으면 「차이 없음」이어도 된다(둘 다 합격)."""

    def read(self, extra: str, extractor: str = "markdownify"):
        html = ARTICLE.format(tags(paras(14)) + extra + tags(paras(6, "the end")))
        cfg = dataclasses.replace(config.load(), extract_engines=(extractor,))
        got = page(html)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), \
                mock.patch.object(core.netguard, "check_and_pin_url"):
            store, saved = Store(Path(d)), {}
            save = store.save
            store.save = lambda **kw: saved.update(kw) or save(**kw)
            out = core.read(cfg, "https://e.org/story", store)
            store.close()
        return out, saved["meta"]

    def check(self, extra: str, shown: str, extractor: str = "markdownify") -> str:
        out, meta = self.read(extra, extractor)
        self.assertEqual(out["extractor"], extractor)
        seen = letters(out["markdown"])
        if L(shown) in seen:  # 되살렸다
            self.assertEqual(meta["shown_differs"]["letters"], 0, out["markdown"][-400:])
            return "kept"
        self.assertEqual((out["result_status"], out["reason"], out["compared"]), (verdict.STATUS_DIFF, "shown_text_differs", "difference"), out.get("notice"))
        self.assertIn(verdict.SHOWN_CHANGED_NOTICE, out["notice"])
        self.assertGreater(meta["shown_differs"]["letters"], 0)
        return "told"

    def test_the_same_page_without_the_odd_paragraph_is_complete(self) -> None:
        for extractor in ("markdownify", "trafilatura"):
            out, meta = self.read("<p>An ordinary paragraph with <b>bold</b> and <em>italic</em> words in it.</p>", extractor)
            self.assertEqual((out["result_status"], meta["shown_differs"]), (verdict.STATUS_SAME, {"letters": 0, "lines": 0, "unchecked": False}), extractor)
            self.assertGreater(meta["shown_checked"], 20)

    def test_letters_and_bold_in_one_paragraph(self) -> None:
        results = {
            "#": self.check("<p># <b>Literal bold label</b> must stay.</p>", "# Literal bold label must stay."),
            ">": self.check("<p>&gt; <em>Literal italic label</em> must stay.</p>", "> Literal italic label must stay."),
            "<!--": self.check("<p>&lt;!-- <b>Printed words after comment opener</b></p>" + tags(paras(3, "after it")), "<!-- Printed words after comment opener"),
            "1.": self.check("<p>7) <b>Seven</b> is typed, not a list number.</p>", "7) Seven is typed, not a list number."),
        }
        self.assertEqual(set(results.values()) - {"kept", "told"}, set())
        self.assertIn("told", results.values())  # 이 판은 되살리는 조건을 넓히지 않았다. 못 되살린 것은 「일부」로 말한다

    def test_a_changed_letter_and_a_changed_order(self) -> None:
        self.assertEqual(self.check("<p>The literal entity &amp;amp; is printed as five letters.</p>", "The literal entity &amp; is printed as five letters.", "trafilatura"), "told")
        self.check("<hr><p>A sentence after the rule.</p><p>---</p>", "A sentence after the rule. ---")

    def test_whenever_it_says_complete_the_screen_is_the_same(self) -> None:
        """성질: 글자, 굵게, 기울임, 링크, 인용, 제목, 주석 모양, 가로줄, 표를 한 문단 안에 섞은 화면에서 「차이 없음이면 화면 글이 같다」."""
        rng = random.Random(53)
        heads = ["", "# ", "> ", "- ", "+ ", "1. ", "12) ", "&lt;!-- ", "--- ", "=== ", "| a | ", "[q]: ", "    ", "&amp;amp; ", "``` ", "* ", "\\", "<span>#</span> "]
        marks = ["<b>{}</b>", "<em>{}</em>", "<a href='/x'>{}</a>", "<code>{}</code>", "{}", "<i>{}</i> [q]", "*{}*", "_{}_ &lt;b&gt;", "{} | b |", "[{}](y)"]
        complete = partial = 0
        for _ in range(60):
            blocks = []
            for n in range(rng.randint(1, 5)):
                words = f"Odd words {rng.randint(100, 999)} here"
                inner = rng.choice(heads) + rng.choice(marks).format(words) + rng.choice(["", " tail.", " <b>end</b>", " -->", " ---"])
                blocks.append(rng.choice(["<p>{}</p>", "<blockquote><p>{}</p></blockquote>", "<h3>{}</h3>", "<ul><li>{}</li></ul>", "<table><tr><td>{}</td><td>cell</td></tr></table>", "<div>{}</div><hr>"]).format(inner))
            html = ARTICLE.format(tags(paras(3)) + "".join(blocks) + tags(paras(2, "the end")))
            doc = extractors.extract_markdownify(html.encode(), "https://e.org/a", CT)
            md = verdict.with_appendix(doc["markdown"], doc.get("appendix", ""))
            gap = verdict.shown_gap(md, doc["source"], doc["inserted"], whole=doc["whole"])
            if gap.letters == 0:  # 「차이 없음」을 줄 수 있다고 한 것. 이 함수와 따로, 글자를 통째로 이어 견준다
                complete += 1
                self.assertEqual(letters(md), "".join(map(L, doc["source"])), html)
            else:
                partial += 1
                self.assertNotEqual(letters(md), "".join(map(L, doc["source"])), html)  # 다르다고 한 것은 정말 다르다
        self.assertGreater(min(complete, partial), 5, (complete, partial))


class VerdictCounterexample2(unittest.TestCase):
    """앞 구역 끝의 주석 모양 문단이 다음 구역과 안내를 가리지 않는다."""

    OPENER = "<p>&lt;!-- <b>Printed words after comment opener</b></p>"
    UNIQUE = "Only the second section says this unique sentence."

    def read(self, sections: list[tuple[str, str]], **k):
        toc = [node(name, i + 1, i * 9, 9) for i, (name, _) in enumerate(sections)]
        return Site(toc, {str(i + 1): wrap(html) for i, (_, html) in enumerate(sections)}).read(**k)

    def test_the_next_section_and_the_notice_stay_on_the_screen(self) -> None:
        got = self.read([("I. 개요", BODY + self.OPENER), ("II. 사업", BODY + f"<p>{self.UNIQUE}</p>"), ("III. 못 부른 구역", BODY)], max_sections=2)
        text = got.body.decode()
        seen = verdict.seen_text(text)
        self.assertIn(self.UNIQUE, seen)
        self.assertIn("[일부만 읽음: 3개 구역 중 2개]", seen)
        self.assertIn("부르지 않은 구역: III. 못 부른 구역", seen)
        self.assertEqual(verdict.inserted_lost(text, got.inserted), 0)
        self.assertEqual(seen.count("the filing"), 8)

    def test_without_any_gap_the_reader_still_says_partial_when_a_line_is_gone(self) -> None:
        """구역 안에서 사라진 줄(주석으로 읽힌 문단)은 되살리지 못하면 「일부」다. 다음 구역은 그대로 보인다."""
        got = self.read([("I. 개요", BODY + self.OPENER), ("II. 사업", BODY + f"<p>{self.UNIQUE}</p>")])
        out, meta = through_core(got, DART)
        seen = verdict.seen_text(out["markdown"])
        self.assertIn(self.UNIQUE, seen)
        if "Printed words after comment opener" in seen:
            self.assertEqual(meta["shown_differs"]["letters"], 0)
        else:
            self.assertEqual((out["result_status"], out["reason"]), (verdict.STATUS_DIFF, "shown_text_differs"))
            self.assertIn(verdict.SHOWN_CHANGED_NOTICE, out["notice"])

    def test_a_clean_filing_is_still_complete(self) -> None:
        out, meta = through_core(self.read([("I. 개요", BODY), ("II. 사업", BODY + f"<p>{self.UNIQUE}</p>")]), DART)
        self.assertEqual((out["result_status"], meta["shown_differs"]["letters"], meta["shown_differs"]["unchecked"]), (verdict.STATUS_SAME, 0, False))
        self.assertGreater(meta["shown_checked"], 8)

    def test_a_section_that_swallows_what_follows_is_written_as_plain_text(self) -> None:
        for opener in ("<!-- **Printed words**", "```\ncode that never closes", "<![CDATA[ words", "<script>\nvar a"):
            with self.subTest(opener=opener):
                parts = ["## 하나\n\n글 하나.\n\n" + opener, "## 둘\n\n" + self.UNIQUE + "\n\n- a\n- b", "## 셋\n\n끝 *강조*."]
                alone = "".join(letters(part) for part in parts)
                joined = verdict.join_sections(parts)
                self.assertEqual(letters("\n\n".join(joined.parts)), alone)
                self.assertEqual((joined.cut, joined.late), (set(), False))
                self.assertEqual([n for n in range(3) if joined.parts[n] != parts[n]], sorted(joined.plain))  # 손대지 않은 구역은 한 글자도 같다
                self.assertIn(0, joined.plain)

    def test_the_notice_goes_first_when_the_end_would_hide_it(self) -> None:
        lines = [verdict.escape("[일부만 읽음: 3개 구역 중 2개]"), "- " + verdict.escape("부르지 않은 구역: III")]
        text, front = verdict.closing_note("글 하나.\n\n끝.", lines)
        self.assertEqual((front, text), (False, "글 하나.\n\n끝.\n\n---\n" + "\n".join(lines)))
        for body in ("글 하나.\n\n<!-- **Printed words**", "글 하나.\n\n```\ncode that never closes", "글.\n\n<![CDATA[ words"):
            text, front = verdict.closing_note(body, lines)
            seen = verdict.seen_text(text)
            self.assertTrue(front, body)
            self.assertTrue(seen.startswith("[일부만 읽음: 3개 구역 중 2개]\n부르지 않은 구역: III"), seen[:80])
            self.assertTrue(text.endswith(body))

    def test_through_the_filing_reader_the_notice_is_never_hidden(self) -> None:
        """마지막으로 넣은 구역이 뒤를 무는 모양으로 끝나도 안내가 화면에 보인다."""
        got = self.read([("I. 개요", BODY), ("II. 사업", BODY + self.OPENER), ("III. 못 부른 구역", BODY)], max_sections=2)
        text = got.body.decode()
        seen = verdict.seen_text(text)
        self.assertIn("[일부만 읽음: 3개 구역 중 2개]", seen)
        self.assertIn("부르지 않은 구역: III. 못 부른 구역", seen)
        self.assertEqual(verdict.inserted_lost(text, got.inserted), 0)

    def test_random_sections_never_bite_each_other(self) -> None:
        """성질: 이은 문서의 보이는 글 = 구역마다 혼자일 때의 보이는 글을 이은 것. 줄인 구역은 그 앞부분이다."""
        rng = random.Random(16)
        shapes = ["글 [q] 하나.", "[q]: /x \"숨은\"", "<!-- 열린 주석", "-->", "```", "    들여쓴 글", "| a | b |\n|---|---|\n| 1 | 2 |", "- 목록\n- 둘", "1. 하나\n2. 둘", "> 인용 [q]",
                  "## 제목 [q]", "<div>", "</div>", "***", "글 *강조* 끝", "[a]: <b", "![그림][q]", "<![CDATA[", "]]>", "~~~", "글\n===", "\\"]
        for _ in range(400):
            parts = ["\n\n".join(rng.choice(shapes) for _ in range(rng.randint(1, 5))) for _ in range(rng.randint(2, 5))]
            limit = rng.choice([None, None, sum(map(len, parts)) + rng.randint(-30, 30)])
            joined = verdict.join_sections(parts, limit)
            own = [letters(part) for part in parts]
            seen = letters("\n\n".join(joined.parts))
            if not joined.cut:
                self.assertEqual(seen, "".join(own), parts)
            else:
                self.assertLessEqual(len("\n\n".join(joined.parts)), max(limit, len("\n\n".join(parts))), parts)
                self.assertTrue(joined.cut <= joined.plain)
                at = 0
                for n, part in enumerate(joined.parts):
                    mine = letters(part) if n in joined.plain else own[n]
                    self.assertTrue(own[n].startswith(mine), (parts, n))
                    self.assertEqual(seen[at:at + len(mine)], mine, (parts, n))
                    at += len(mine)
                self.assertEqual(at, len(seen))
            for n in set(range(len(parts))) - joined.plain:
                self.assertEqual(joined.parts[n], parts[n])


class VerdictCounterexample3(unittest.TestCase):
    """잇고 줄이는 길도 긴 줄을 글자마다 다시 이스케이프하지 않고, 어떤 입력에도 시간 안에 끝난다."""

    def test_the_filing_of_the_review_finishes(self) -> None:
        """첫 화면에 「[q]:」와 링크, 다음 화면의 문단에 「[q]」 14,500번. 잇기 전 58,795자쯤."""
        first = BODY + "<p>[q]: <a href='https://example.com/x'>https://example.com/x</a></p>"
        second = "<p>" + "[q]" * 14500 + "</p>"
        toc = [node("I", 1, 0, 9), node("II", 2, 9, 9)]
        calls = []
        real = verdict.escape_all
        began = time.process_time()
        with mock.patch.object(verdict, "escape_all", lambda line: calls.append(len(line)) or real(line)):
            got = Site(toc, {"1": wrap(first), "2": wrap(second)}).read()
        spent = time.process_time() - began
        text = got.body.decode()
        self.assertLess(spent, 12, spent)
        self.assertLess(len(calls), 400, len(calls))
        self.assertLessEqual(len(text), 60000 + 400)
        seen = letters(text)
        self.assertIn("[q]" * 2000, seen)
        self.assertIn("[일부만읽음:2개구역중2개]", seen)
        self.assertEqual(verdict.inserted_lost(text, got.inserted), 0)

    def test_lengths_are_counted_once_along_the_line(self) -> None:
        line = "[q]" * 20000
        for room in (0, 1, 2, 5, 59987, 120000, 200000):
            head = verdict._plain_cut(line, room)
            self.assertLessEqual(len(verdict.escape_all(head)), room)
            self.assertGreater(len(verdict.escape_all(line[:len(head) + 1])), room) if len(head) < len(line) else None
        for size in (2000, 4000, 8000, 59987):
            parts = ["[q]: /x\n\n글 하나.", "[q]" * (size // 3)]
            calls = []
            real = verdict.escape_all
            began = time.process_time()
            with mock.patch.object(verdict, "escape_all", lambda line: calls.append(1) or real(line)):
                joined = verdict.join_sections(parts, sum(map(len, parts)) + 2)
            self.assertLess(time.process_time() - began, 6, size)
            self.assertLess(len(calls), 20, (size, len(calls)))  # 길이에 따라 늘지 않는다
            self.assertEqual(joined.cut, {1})
            self.assertLessEqual(len("\n\n".join(joined.parts)), sum(map(len, parts)) + 2)
            self.assertTrue(letters(parts[1]).startswith(letters(joined.parts[1])))
            self.assertGreater(len(letters(joined.parts[1])), size // 3)

    def test_out_of_time_it_writes_the_letters_and_says_so(self) -> None:
        parts = ["## 하나\n\n[q]: /x\n\n글 *하나*.", "## 둘 [q]\n\n| a | b |\n|---|---|\n| 1 | 2 |", "<!-- 열린 주석\n\n글 셋."]
        joined = verdict.join_sections(parts, until=time.monotonic() - 1)
        self.assertEqual((joined.late, joined.plain), (True, {0, 1, 2}))
        text = "\n\n".join(joined.parts)
        self.assertNotIn("<a", text.replace("\\<", ""))
        seen = verdict.seen_text(text)
        for words in ("## 하나", "[q]: /x", "글 *하나*.", "## 둘 [q]", "| a | b |", "<!-- 열린 주석", "글 셋."):
            self.assertIn(words, seen)  # 문법을 살리지 않고 적힌 글자를 그대로 보인다. 숨는 글자가 없다
        with mock.patch.object(verdict, "JOIN_SECONDS", -1.0):
            got = Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"1": wrap(BODY), "2": wrap(BODY)}).read()
        self.assertTrue(got.truncated)
        self.assertIn(verdict.LATE_NOTICE, verdict.seen_text(got.body.decode()))
        out, _ = through_core(got, DART)
        self.assertEqual(out["result_status"], verdict.STATUS_PARTIAL)  # 시간 한도로 덜 받았다. 받은 것이 일부라는 말이고 대조의 말이 아니다

    def test_a_comparison_that_runs_out_of_time_is_not_complete(self) -> None:
        html = ARTICLE.format(tags(paras(20)))
        with mock.patch.object(verdict, "GAP_SECONDS", -1.0):
            out, meta = through_core(page(html))
        self.assertEqual((out["result_status"], out["reason"], meta["shown_differs"]["unchecked"]), (verdict.STATUS_UNVERIFIED, "shown_text_unchecked", True))
        self.assertIn(verdict.SHOWN_UNCHECKED_NOTICE, out["notice"])

    def test_a_screen_that_could_not_be_read_for_comparison_is_not_complete(self) -> None:
        html = ARTICLE.format(tags(paras(20)))
        with mock.patch.object(extractors, "screen_marked", return_value=[]):  # 추출기는 줄과 본문 구역 표시를 함께 내는 이 함수를 부른다
            out, meta = through_core(page(html))
        self.assertEqual((out["result_status"], out["reason"], meta["shown_checked"], meta["shown_differs"]["unchecked"]), (verdict.STATUS_UNVERIFIED, "shown_text_unchecked", 0, True))
        text = "\n\n".join(paras(20))  # 화면을 글로 바꾸지 않는 길(일반 글)은 견줄 원본이 없다. 이 판정을 하지 않는다
        out, meta = through_core(FetchResult(url="https://e.org/a.txt", final_url="https://e.org/a.txt", status=200, body=text.encode(), content_type="text/plain; charset=utf-8", engine="urllib"))
        self.assertEqual((meta["shown_checked"], meta["shown_differs"]), (0, None))

    def test_captions_are_found_the_same_with_and_without_the_shortcut(self) -> None:
        """설명 찾기는 설명의 글자가 적힌 글에 순서대로조차 없으면 분석을 건너뛴다. 답은 건너뛰지 않을 때와 같다."""
        rng = random.Random(7)
        caps = ["Figure 1. Dose (mg per kg) of X.", "Table 2 | a*b_c", "그림 3. 용량 [q]", "Panel A & B", "ab", "Figure 9 never written"]
        pieces = ["Figure 1. Dose (mg per kg) of X.", "**Figure** 1. Dose (mg per kg) of X.", "Fig*ure 1.", "Table 2 \\| a\\*b\\_c", "그림 3. 용량 \\[q\\]", "Panel A &amp; B", "Panel A & B",
                  "a\n\nb", "a*b*", "[q]: /x", "<!-- Figure 9 never", "![Figure 1. Dose](x.png)", "| Table 2 | a |", "`ab`", "Figure 1. Dose (mg\nper kg) of X."]
        for _ in range(300):
            md = "\n\n".join(rng.choice(pieces) for _ in range(rng.randint(1, 6)))
            slow = verdict.SeenText(md)
            self.assertEqual(verdict.lost_captions(md, caps), [c for c in caps if not slow.has(c)], md)
        began = time.process_time()
        for flood in ("![", "[[a]"):
            self.assertEqual(verdict.lost_captions(flood * 30000, caps[:1]), caps[:1])
        self.assertLess(time.process_time() - began, 2)

    def test_sixty_thousand_letters_of_any_shape_return_in_time(self) -> None:
        for shape in ("[q]", "<!--", "`", "[a](x \"", "| a ", "# ", "\\", "*a_"):
            with self.subTest(shape=shape):
                line = (shape * (60000 // len(shape) + 1))[:60000]
                html = wrap(BODY + "<p>[q]: /x</p><p>" + line.replace("<", "&lt;") + "</p>")
                began = time.process_time()
                doc = extractors.extract_markdownify(html.encode(), "https://e.org/a", CT)
                md = verdict.with_appendix(doc["markdown"], doc.get("appendix", ""))
                gap = verdict.shown_gap(md, doc["source"], doc["inserted"], whole=True, until=time.monotonic() + verdict.GAP_SECONDS)
                joined = verdict.join_sections([md, md], 60000, time.monotonic() + verdict.JOIN_SECONDS)
                self.assertLess(time.process_time() - began, 25, shape)
                self.assertIsNotNone(gap)
                self.assertLessEqual(len("\n\n".join(joined.parts)), max(60000, 2 * len(md) + 2))


if __name__ == "__main__":
    unittest.main()
