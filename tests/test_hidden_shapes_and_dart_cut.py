"""마크다운 표준이 숨기는 글자는 모두 빼고, 글자 한도로 잘려 나간 설명도 센다."""
from __future__ import annotations

import html
import importlib.util
import random
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from acollect import config, core, verdict
from acollect.adapters import extractors
from acollect.store import Store
from test_public_paths import DART, Site, node
from test_body_and_appendix import CT, fig, left_notice, paras, tags

CAP = "A visible caption of the chart"
REF = "Kim J. et al., Protein folding methods, Nature 2021."
HIDDEN = (
    '[x](/a_(b_(c)) "%s")', '[x](/a(b(c(d))) "%s")', "[x](/a (%s))", "[x](/a '%s')", '[x](</a b(> "%s")', '[x](<> "%s")', '[x](/a\n"%s")',
    '[x][r]\n\n[r]: /a "%s"', '[x][r]\n\n[r]: /a\n  "%s"', "<!-- %s -->", "x\n\n<!-- a\n\n%s\n\nb -->", "<!note %s>", "<?%s?>", '<img alt="%s">', '[x [y [z]]](/a "%s")',
    '[![a](b(c(d)) "%s")](/e)', "![a [%s](/b) c](/d)", "![%s](/a(b(c)))", '[x\\]](/a "q\\" %s")', '![%s][r]\n\n[r]: /a',
)
SHOWN = (
    "[%s](/a_(b_(c)))", "[%s](/a (title))", "[%s][r]\n\n[r]: /a", '\\[x\\](/a "%s")', '[x](/a b "%s")', '[x](/a "t" %s)', "[x] (%s)", '[x](/a(b "%s")',
    "`[x](/a` %s", "p < 0.05 and %s > 3", "<b>%s</b>", '[a [b](/c "t") %s](/e)', "[x]: a b %s", "<!-- %s", "a <? b %s",
)


class HiddenByTheStandard(unittest.TestCase):
    def test_hidden_shapes(self) -> None:
        for shape in HIDDEN:
            md = "Look at " + shape % CAP
            self.assertEqual(verdict.lost_captions(md, [CAP]), [CAP], shape)
            self.assertEqual(verdict.kept_references("Look at " + shape % f"note\n{REF}\nend", [REF]), [False], shape)

    def test_shown_shapes(self) -> None:
        for shape in SHOWN:
            self.assertEqual(verdict.lost_captions("Look at " + shape % CAP, [CAP]), [], shape)

    def test_shown_reference_lines(self) -> None:
        for md in (f"- {REF}", f"1. [Kim J. et al.](/a_(b_(c)) 't'), Protein folding methods, *Nature* 2021.", f"[1](#r(1(2))) {REF}",
                   f"- {REF} [PDF](/p(1(2)).pdf)".replace(" [PDF](/p(1(2)).pdf)", "\n  [PDF](/p(1(2)).pdf)")):
            self.assertEqual(verdict.kept_references(md, [REF]), [True], md)

    def test_verdict_counterexample_through_the_converter(self) -> None:
        """겹친 괄호 주소의 링크 제목."""
        rows = paras(20)
        body = f"{tags(rows[:9])}<p>See <a href='/wiki/a_(b_(c))' title='{CAP}'>the chart</a> for more.</p>{tags(rows[9:])}"
        page = f"<html><body><article>{body}</article><aside>{fig(CAP)}</aside></body></html>".encode()
        only = extractors.extract_markdownify(f"<html><body><article>{body}</article></body></html>".encode(), "https://e.org/a", CT)
        self.assertIn(CAP, only["markdown"])
        v = verdict.classify(markdown=only["markdown"], raw_body=page, url="https://e.org/a", content_type=CT)
        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, left_notice(1)))

    def test_caption_that_would_vanish_as_markdown_is_escaped_when_added(self) -> None:
        """그대로 적으면 링크 정의나 가로줄로 읽혀 사라지는 설명. 덧붙일 때 이스케이프하고 다시 세면 남아 있다."""
        for cap in ("[1]: a.png", "***", "<div class=x>"):
            self.assertEqual(verdict.lost_captions(f"- {cap}", [cap]), [cap], cap)
            page = f"<html><body><article>{tags(paras(20))}{fig(html.escape(cap))}{tags(paras(2, 'tail'))}</article></body></html>".encode()
            body = "\n\n".join(paras(20) + paras(2, "tail"))
            added = extractors._captions_appendix(page.decode(), body)
            self.assertEqual(verdict.lost_captions(added, [cap]), [], added)
            v = verdict.classify(markdown=body, appendix=added, raw_body=page, content_type=CT)
            self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None), cap)

    @unittest.skipUnless(importlib.util.find_spec("markdown_it"), "표준 해석기가 없음")
    def test_random_text_against_a_standard_parser(self) -> None:
        from markdown_it import MarkdownIt
        render = MarkdownIt("commonmark").render
        bits = ["[", "]", "(", ")", "](", "](/a ", '"', "'", "!", "\\", " ", "\n", "x", "/a", "/b(c)", '](/a "', "![", "\n\n", "[r]: /a ", "((", "))"]
        for seed in range(6000):
            r = random.Random(seed)
            parts = [r.choice(bits) for _ in range(r.randint(3, 14))]
            parts.insert(r.randint(0, len(parts)), CAP)
            md = "".join(parts)
            text = html.unescape(re.sub(r"<[^>]*>", "", render(md)))
            if verdict._letters(CAP) not in verdict._letters(text):
                self.assertEqual(verdict.lost_captions(md, [CAP]), [CAP], md)

    def test_crafted_text_does_not_hang(self) -> None:
        began = time.process_time()
        for bad in ('[a](x "', "[a](x '", "[a](x (", "[a](", "![", "[[a]", "](", "<a ", "<!--", "`", "``x`", "[r]: /a \"", "[a](x\\", "((", "<a b='", "<!a", "<?"):
            for tail in ("", ")", '"', "'"):
                verdict.lost_captions(bad * 30000 + tail, [CAP])
        self.assertLess(time.process_time() - began, 25)


class OneReadingForEveryQuestion(unittest.TestCase):
    """원본의 글이 추출한 글에 「있다」를 묻는 세 곳(설명, 참고문헌, 본문 상자)이 같은 분석 결과를 쓴다."""

    def test_body_box_is_not_widened_by_a_link_title(self) -> None:
        """다른 글의 문단이 링크 제목에만 있으면 그 글은 본문이 아니다. 남의 설명이 들어오지 않는다."""
        mine, other = paras(12), "This teaser paragraph belongs to another story and is long enough to count."
        page = (f"<html><body><div><div>{tags(mine)}{fig('My own picture.')}{tags(paras(2, 'the end'))}</div>"
                f"<div><p>{other * 8}</p>{fig('Picture of another story.')}<p>{other * 9}</p></div></div></body></html>")
        body = "\n\n".join(mine + [f'[more](/b "{other * 8}") and [again](/c "{other * 9}")'] + paras(2, "the end"))
        found = extractors.shown_captions(page, body)
        self.assertEqual((found.ours, found.left), (["My own picture."], ["Picture of another story."]))

    def test_a_row_without_a_header_and_a_linked_number_are_read(self) -> None:
        for md in (f"| 1. | {REF} |", f"[12](#c12) {REF}", f"[[12]](#c12) {REF}", f"| a | b |\n|---|---|\n| 1. | {REF} |"):
            self.assertEqual(verdict.kept_references(md, [REF]), [True], md)
        self.assertEqual(verdict.kept_references("100 years of folding", ["years of folding"]), [False])

    def test_without_the_parser_nothing_is_called_kept(self) -> None:
        rows = paras(20)
        page = f"<html><body><article>{tags(rows)}{fig(CAP)}{tags(paras(2, 'tail'))}<h2>References</h2><ol><li>{REF}</li></ol></article></body></html>".encode()
        plain = f"<html><body><article>{tags(rows)}</article></body></html>".encode()
        with mock.patch.object(verdict, "_parser", return_value=None):
            verdict._seen_lines.cache_clear()
            try:
                self.assertEqual((verdict.seen_text(CAP), verdict.lost_captions(CAP, [CAP]), verdict.kept_references(REF, [REF])), (None, [CAP], [False]))
                for name in ("trafilatura", "markdownify", "html_text"):
                    doc = getattr(extractors, f"extract_{name}")(page, "https://e.org/a", CT)
                    self.assertIn(f"- {CAP}", doc["appendix"], name)
                    v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=page, content_type=CT)
                    self.assertEqual(v.status, verdict.STATUS_PARTIAL, name)
                    self.assertIn("그림·표 설명", v.notice, name)
                v = verdict.classify(markdown="\n\n".join(rows), raw_body=plain, content_type=CT)
                self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None))  # 물을 것이 없는 화면은 그대로다
            finally:
                verdict._seen_lines.cache_clear()

    def test_long_page_is_quick(self) -> None:
        text = "\n\n".join(f"Row {i} with [a link](/a_(b_({i})) 'title {i}') and *some* text about folding." for i in range(8000))
        began = time.process_time()
        verdict._seen_lines.cache_clear()
        self.assertEqual(verdict.lost_captions(text, [CAP, "Row 7999 with a link and some text"]), [CAP])
        self.assertLess(time.process_time() - began, 12)


class CountedOnTheTextThatGoesOut(unittest.TestCase):
    SRC = Path(verdict.__file__).parent

    def test_places_that_cut_text_are_the_listed_ones(self) -> None:
        """글이나 받은 바이트를 한도로 자르는 곳의 목록. 새로 생기면 설명을 다시 세는지 본 뒤 여기에 적는다."""
        known = {
            ("providers/research/scholarly.py", "merged[:size]"),  # 글이 아니라 검색 결과 목록이다
            ("verdict.py", "line[:size]"),  # cut_text 하나만 출력을 자른다. 자른 뒤 count_captions로 센다
            ("adapters/oa.py", "enc[:max_bytes]"),  # 논문 XML의 글. 원본이 화면이 아니라 셀 설명 목록이 없고, 잘리면 일부다
            ("core.py", "lead[:300]"),  # 로그인 벽의 공개 첫 문장. 본문이 아니라 차단 안내다
            ("transport.py", "chunk[:rem]"), ("transport.py", "raw[:max_bytes]"), ("transport.py", "body[:max_bytes]"),  # 추출 전의 원본. 잘리면 일부다
        }
        found = set()
        for path in self.SRC.rglob("*.py"):
            for hit in re.findall(r"\b\w+\[:(?:size|limit|room|rem|300|max_\w+|\w*(?:chars|room|budget)\w*)\]", path.read_text()):
                found.add((path.relative_to(self.SRC).as_posix(), hit))
        self.assertEqual(found, known)

    def test_one_function_decides_every_number(self) -> None:
        with mock.patch.object(verdict, "count_captions", return_value=verdict.CaptionCount(0, 7, 3)):
            v = verdict.classify(markdown="\n\n".join(paras(20)), raw_body=b"<article><p>x</p></article>", content_type=CT)
            got = DartCutByCharacterLimit().get(tags(paras(20)), max_chars=500)
        self.assertEqual(v.notice, left_notice(7))
        self.assertEqual(got.notice, left_notice(7) + " · 글자 한도로 잘려 나간 그림·표 설명 3개")

    def test_partial_preview_carries_the_notice_with_the_text(self) -> None:
        """차단 때 따로 보여 주는 앞선 본문은 자르지 않는다. 글과 알림이 같은 판정에서 나온다."""
        text = (self.SRC / "core.py").read_text()
        block = text[text.index("partial_preview = netguard.sanitize_payload({"):]
        block = block[:block.index("}, preserve_keys")]
        self.assertIn('verdict.with_appendix(fb_doc.get("markdown", ""), fb_doc.get("appendix", ""))', block)
        self.assertIn('"notice": fb_v.notice', block)


class DartCutByCharacterLimit(unittest.TestCase):
    ROWS = paras(20, "the filing")
    TOC = [node("I", 1, 0, 9), node("II", 2, 9, 9)]

    def get(self, first: str, second: str = "", **k):
        wrap = "<html><body>{}</body></html>".format
        return Site(self.TOC, {"1": wrap(first), "2": wrap(second or tags(self.ROWS))}).read(**k)

    def test_caption_that_the_limit_cut_off_is_counted(self) -> None:
        """같은 원본을 한도만 바꿔 읽는다."""
        page = tags(self.ROWS[:10]) + fig("Cut one.") + tags(self.ROWS[10:]) + fig("Cut two.")
        whole, short = self.get(page, max_chars=20_000), self.get(page, max_chars=500)
        self.assertEqual((whole.truncated, whole.notice), (False, None))
        self.assertIn("Cut two.", whole.body.decode())
        self.assertNotIn("Cut one.", short.body.decode())
        self.assertEqual((short.truncated, short.notice), (True, "글자 한도로 잘려 나간 그림·표 설명 2개"))
        self.assertIn("중간에 잘린 구역: I", short.body.decode())

    def test_only_the_second_section_is_cut(self) -> None:
        one, two = tags(self.ROWS[:3]) + fig("First section."), tags(self.ROWS) + fig("Second section.")
        got = self.get(one, two, max_chars=900)
        self.assertIn("First section.", got.body.decode())
        self.assertNotIn("Second section.", got.body.decode())
        self.assertEqual(got.notice, "글자 한도로 잘려 나간 그림·표 설명 1개")

    def test_same_caption_in_two_sections_is_counted_in_its_own_section(self) -> None:
        got = self.get(tags(self.ROWS[:3]) + fig("Same words."), tags(self.ROWS) + fig("Same words."), max_chars=900)
        self.assertEqual(got.body.decode().count("Same words."), 1)
        self.assertEqual(got.notice, "글자 한도로 잘려 나간 그림·표 설명 1개")

    def test_every_limit_accounts_for_every_caption(self) -> None:
        page = "".join(tags(self.ROWS[i:i + 5]) + fig(f"Number {i} picture.") for i in range(0, 20, 5))
        for limit in range(60, 2600, 97):
            got = self.get(page, page, max_chars=limit)
            text = got.body.decode()
            read = len(re.findall(r"(?m)^## I", text))  # 읽은 구역 수. 부르지 않은 구역은 이름이 적힌다
            told = re.search(r"설명 (\d+)개", got.notice or "")
            self.assertEqual(text.count(" picture.") + (int(told[1]) if told else 0), 4 * read, limit)

    def test_left_out_and_cut_off_are_told_apart(self) -> None:
        with mock.patch("markdownify.markdownify", side_effect=ValueError):  # html_text는 머리말을 뺀다
            got = self.get(f"<header>{fig('Head.')}</header>" + tags(self.ROWS) + fig("Cut."), max_chars=500)
        self.assertEqual(got.notice, left_notice(1) + " · 글자 한도로 잘려 나간 그림·표 설명 1개")

    def test_notice_is_in_the_answer_and_the_store(self) -> None:
        got = self.get(tags(self.ROWS) + fig("Cut."), max_chars=500)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), \
                mock.patch.object(core.netguard, "check_and_pin_url"):
            store = Store(Path(d))
            saved = {}
            save = store.save
            store.save = lambda **kw: saved.update(kw) or save(**kw)
            out = core.read(config.load(), DART, store)
            store.close()
        want = "일부만 읽음 가능 · 글자 한도로 잘려 나간 그림·표 설명 1개"
        self.assertEqual((out["result_status"], out["partial_notice"], saved["meta"]["partial_notice"]), (verdict.STATUS_PARTIAL, want, want))


if __name__ == "__main__":
    unittest.main()
