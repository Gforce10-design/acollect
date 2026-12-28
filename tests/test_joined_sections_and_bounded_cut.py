"""넣은 글자가 마지막에 합친 글에서 그대로 보이는가, 구역을 이어도 글자가
사라지지 않는가, 긴 기호 줄을 자를 때 분석 횟수에 한도가 있는가, 본문 상자를 모르면 참고문헌을 덧붙이지 않는가."""
from __future__ import annotations

import functools
import html
import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from acollect import config, core, verdict
from acollect.adapters import FetchResult, extractors, oa
from acollect.store import Store
from test_public_paths import DART, PUBMED, Site, node
from test_body_and_appendix import CT, paras, tags

letters = lambda s: verdict._letters(verdict.seen_text(s) or "")
wrap = "<html><body>{}</body></html>".format
BODY = tags(paras(4, "the filing"))


class SectionsJoinedIntoOneDocument(unittest.TestCase):
    """구역 하나가 아니라 마지막에 나가는 글로 본다."""

    def read(self, sections: list[tuple[str, str]], **k):
        toc = [node(name, i + 1, i * 9, 9) for i, (name, _) in enumerate(sections)]
        return Site(toc, {str(i + 1): wrap(page) for i, (_, page) in enumerate(sections)}).read(**k).body.decode()

    def test_verdict_counterexample_title_and_body(self) -> None:
        """첫 구역의 글이 링크 정의로 읽힌다. 둘째 구역의 제목과 본문에 같은 이름이 대괄호로 있다."""
        definition = "<p>[주요 사업]: https://example.com/x</p>"
        second = BODY + "<p>여기는 [주요 사업] 그대로 보여야 한다.</p>"
        for order in ((("I. 개요", BODY + definition), ("[주요 사업]", second)), (("[주요 사업]", second), ("II. 뒤 구역", BODY + definition))):
            with self.subTest(first=order[0][0]):
                seen = verdict.seen_text(self.read(list(order)))
                self.assertIn("\n[주요 사업]\n" if order[0][0] != "[주요 사업]" else "[주요 사업]\n", seen)  # 제목
                self.assertIn("여기는 [주요 사업] 그대로 보여야 한다.", seen)  # 본문
        text = self.read([("I. 개요", BODY + definition), ("[주요 사업]", second)])
        self.assertIn("## \\[주요 사업\\]", text)  # 제목 표시는 남는다
        self.assertEqual(text.count("the filing"), 8)  # 달라지지 않은 덩어리는 그대로다

    def test_nothing_changes_when_sections_do_not_meet(self) -> None:
        parts = ["## 하나\n\n글 [그대로] 둔다.\n\n- a\n- b", "- c\n- d\n\n| x | y |\n|---|---|\n| 1 | 2 |", "## 셋\n\n[q]: /only-here\n\n끝 [q] 링크."]
        got, cut = verdict.join_parts(parts[:2])
        self.assertEqual((got, cut), (parts[:2], set()))  # 이웃한 목록이 한 목록으로 읽혀도 글자는 같다
        self.assertEqual(verdict.join_parts([parts[0]]), ([parts[0]], set()))
        self.assertEqual(verdict.join_parts([parts[1], parts[2]]), ([parts[1], parts[2]], set()))  # 정의가 제 조각에만 듣는다

    def test_only_the_changed_section_is_rewritten(self) -> None:
        """달라진 덩어리만이 아니라 어긋남이 시작된 구역을 통째로 화면의 글자로 적는다. 다른 구역은 그대로다."""
        parts = ["## 하나\n\n[q]: /hidden \"숨은 제목\"\n\n앞 [q] 링크.", "## [q]\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n글자 [q] 그대로.\n\n다른 문단 *강조*."]
        got, cut = verdict.join_parts(parts)
        self.assertEqual((got[0], cut), (parts[0], set()))
        self.assertEqual(got[1], "\\[q\\]\n\na b\n\n1 2\n\n글자 \\[q\\] 그대로\\.\n\n다른 문단 강조\\.")
        self.assertEqual(letters("\n\n".join(got)), "".join(letters(p) for p in parts))
        self.assertNotIn("숨은 제목", verdict.seen_text("\n\n".join(got)))

    def test_random_sections_keep_their_own_text(self) -> None:
        """성질: 이은 문서의 보이는 글 = 받은 조각마다의 보이는 글을 이은 것. 끝을 줄인 조각은 그 앞부분이고 번호가 알려진다."""
        rnd = random.Random(52)
        words = ["글", "[q]", "[이름]", "[1]", "*a*", "`c`", "x_y", "[q][이름]", "끝.", "[이름]: 값", "![그림][q]", "<b>", "&amp;", "[글][q]", "1. 하나", "<!-- [q]: /z -->"]
        heads = ["## [q]", "## 제목 [이름]", "# 하나", "[q]: /a \"t\"", "[이름]: /b", "[1]: /c", "- 항목 [1]", "| [q] | b |\n|---|---|\n| 1 | [이름] |", "> 인용 [q]",
                 "    [q]: 코드", "```\n[q]: /in-code\n```", "제목 [q]\n==="]

        def made_of(joined: str, parts: list[str], cut: set[int]) -> bool:
            @functools.lru_cache(None)
            def go(n: int, at: int) -> bool:
                if n == len(parts):
                    return at == len(joined)
                want = letters(parts[n])
                if n not in cut:
                    return joined.startswith(want, at) and go(n + 1, at + len(want))
                return any(joined.startswith(want[:k], at) and go(n + 1, at + k) for k in range(len(want), -1, -1))
            return go(0, 0)

        untouched = squeezed = 0
        for _ in range(600):
            parts = ["\n\n".join(rnd.choice(heads) if rnd.random() < 0.5 else " ".join(rnd.choice(words) for _ in range(rnd.randint(1, 6)))
                                 for _ in range(rnd.randint(1, 4))) for _ in range(rnd.randint(2, 5))]
            first = len("\n\n".join(parts))
            limit = rnd.choice([None, None, 0, first + rnd.randint(-10, 30)])
            got, cut = verdict.join_parts(parts, limit)
            self.assertTrue(made_of(letters("\n\n".join(got)), parts, cut), (parts, limit))
            if limit is None:
                self.assertEqual(cut, set(), parts)  # 한도를 주지 않으면 줄이지 않는다
            else:
                self.assertLessEqual(len("\n\n".join(got)), max(limit, first), (parts, limit))
            untouched += got == parts
            squeezed += bool(cut)
        self.assertGreater(min(untouched, squeezed, 600 - untouched), 30)  # 세 경우가 모두 나왔다

    def test_the_closing_note_keeps_its_brackets(self) -> None:
        text = self.read([("I", BODY + "<p>[일부만 읽음: 2개 구역 중 1개]: https://example.com/x</p>"), ("II", BODY)], max_sections=1)
        self.assertIn("[일부만 읽음: 2개 구역 중 1개]", verdict.seen_text(text))

    def test_a_section_squeezed_by_escaping_is_reported_as_cut(self) -> None:
        marks = "<p>" + "[q] " * 60 + "</p>"
        text = self.read([("I", "<p>[q]: https://example.com/x</p>" + BODY), ("II", marks)], max_chars=10)  # 한도보다 처음 길이가 크면 처음 길이를 넘지 않는다
        self.assertNotIn("II", verdict.seen_text(text).split("일부만 읽음")[0].split("\n")[-2:])  # 둘째 구역은 한도 때문에 부르지 않는다
        parts = ["[q]: /x\n\n앞.", "## 둘\n\n" + "[q] " * 40]
        got, cut = verdict.join_parts(parts, 0)
        self.assertEqual(cut, {1})
        self.assertLessEqual(len("\n\n".join(got)), len("\n\n".join(parts)))
        self.assertTrue(letters(parts[1]).startswith(letters(got[1])) and "[q]" in verdict.seen_text(got[1]))


class InsertedTextIsCheckedInTheFinalText(unittest.TestCase):
    """넣기 함수가 넣은 글자를 차례로 적고, 모두 합친 글에서 한 번 견준다. 실행 때도 돈다."""

    def through_core(self, got: FetchResult, url: str = DART):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), \
                mock.patch.object(core.netguard, "check_and_pin_url"):
            store, saved = Store(Path(d)), {}
            save = store.save
            store.save = lambda **kw: saved.update(kw) or save(**kw)
            out = core.read(config.load(), url, store)
            store.close()
        return out, saved["meta"]

    def test_brackets_are_always_escaped(self) -> None:
        for text in ("[주요 사업]", "a [b] c", "![그림][q]", "[1] Kim", "x [y][z]"):
            for beside in ("", "\n\n[주요 사업]: /a\n[b]: /b\n[q]: /c\n[1]: /d\n[y]: /e\n[z]: /f"):
                self.assertIn(text.replace(" ", ""), letters(verdict.escape(text) + beside), (text, beside))
        self.assertEqual(verdict.escape("no marks here, 5% (n = 20)"), "no marks here, 5% (n = 20)")

    def test_the_list_and_the_check(self) -> None:
        put: list[str] = []
        text = "\n\n".join(["# " + verdict.put("제목 [1]", put), verdict.put("  본문  *a*  ", put), "- " + verdict.put("항목 [q]", put, "[q]: /x")])
        self.assertEqual(put, ["제목 [1]", "본문 *a*", "항목 [q]"])
        self.assertEqual(verdict.inserted_lost(text + "\n\n[1]: /a\n[q]: /b", put), 0)
        self.assertEqual(verdict.inserted_lost("# 제목 [1]\n\n본문 *a*\n\n- 항목 [q]\n\n[1]: /a", put), 2)  # 이스케이프 없이 넣었다면: 링크와 강조가 됐다
        self.assertEqual(verdict.inserted_lost("본문 \\*a\\*\n\n제목 \\[1\\]", put[:2]), 1)  # 순서가 다르다
        with mock.patch.object(verdict, "_parser", return_value=None):
            verdict._seen_lines.cache_clear()
            self.assertIsNone(verdict.inserted_lost("a", ["a"]))
        verdict._seen_lines.cache_clear()

    def test_verdict_counterexample_through_the_whole_reader(self) -> None:
        """수집기 경로 전체: DART 부품 → 본체의 마지막 글. 첫 구역의 참조 정의와 둘째 구역 제목의 대괄호."""
        toc = [node("I. 개요", 1, 0, 9), node("[주요 사업]", 2, 9, 9)]
        got = Site(toc, {"1": wrap(BODY + "<p>[주요 사업]: https://example.com/x</p>"), "2": wrap(BODY + "<p>본문의 [주요 사업] 글자.</p>")}).read()
        self.assertEqual(got.inserted, ("I. 개요", "[주요 사업]: https://example.com/x", "[주요 사업]"))  # 가운데 것은 첫 구역에서 되살린 줄이다
        out, meta = self.through_core(got)
        seen = verdict.seen_text(out["markdown"])
        self.assertIn("\n[주요 사업]\n", seen)
        self.assertIn("본문의 [주요 사업] 글자.", seen)
        self.assertIn("[주요 사업]: https://example.com/x", seen)  # 첫 구역의 그 문단도 보인다
        self.assertEqual((meta["inserted_checked"], meta["inserted_changed"], out["result_status"]), (3, 0, verdict.STATUS_SAME))

    def test_a_mismatch_is_never_sent_out_silently(self) -> None:
        """고치는 길이 듣지 않는 것처럼 만든다(이스케이프를 끄고, 구역 잇기와 한 화면 안의 되살리기를 건너뛴다). 그래도 실행 때 확인이 잡아 「일부」로 알린다."""
        toc = [node("I. 개요", 1, 0, 9), node("[주요 사업]", 2, 9, 9)]
        pages = {"1": wrap(BODY + "<p>[주요 사업]: https://example.com/x</p>"), "2": wrap(BODY)}
        plain = lambda text, into, beside=None: (into.append(text) if into is not None else None) or text
        with mock.patch.object(verdict, "put", plain), mock.patch.object(verdict, "join_sections", lambda parts, limit=None, until=None: verdict.Joined(list(parts), set(), set(), False)), \
                mock.patch.object(verdict, "restore_shown", lambda markdown, lines: (markdown, [])):
            got = Site(toc, pages).read()
        self.assertIn("도구가 넣은 글자 일부가 보이는 글에서 달라짐: 1곳", got.body.decode())  # 부품이 먼저 알린다
        self.assertTrue(got.truncated)
        body = got.body.decode().split("\n\n---\n")[0]
        silent = FetchResult(url=DART, final_url=DART, status=200, body=body.encode(), content_type="text/plain; charset=utf-8", engine="dart_viewer", inserted=got.inserted[:2])
        out, meta = self.through_core(silent)  # 부품이 알리지 않았더라도 본체가 마지막 글에서 잡는다
        self.assertEqual((out["result_status"], out["reason"], meta["inserted_changed"]), (verdict.STATUS_DIFF, "inserted_text_changed", 1))
        self.assertIn("도구가 넣은 글자 일부가 보이는 글에서 달라짐: 1곳", out["notice"])

    def test_every_place_that_puts_plain_text_keeps_the_list(self) -> None:
        """합치는 곳마다: 화면을 글로 바꾸는 세 추출기(본문 + 덧붙임), 여러 구역 공시, 논문 XML, 서지."""
        cap, ref = "Panel [q] of the figure", "[1] Kim, Nature 2020."
        page = (f"<html><body><article>{tags(paras(10))}<figure><img src='a.png'><figcaption>{cap}</figcaption></figure>{tags(paras(5, 'end'))}"
                f"<p>[q]: /hidden and [1]: /also</p><h2>References</h2><ol><li>{ref}</li><li>Other work, Science 2021.</li></ol></article></body></html>").encode()
        for name in ("extract_html_text", "extract_markdownify", "extract_trafilatura"):
            doc = getattr(extractors, name)(page, "https://e.org/a", CT)
            text = verdict.with_appendix(doc["markdown"], doc["appendix"])
            self.assertEqual(verdict.inserted_lost(text, doc["inserted"]), 0, name)
            if name == "extract_html_text":
                self.assertGreater(len(doc["inserted"]), 15)  # 화면의 줄이 모두 적힌다
            for item in doc["inserted"]:
                self.assertIn(verdict._letters(item), letters(text), (name, item))
        xml = "<article><front><article-title>A [title] here</article-title></front><body><sec><title>[Methods]</title><p>See [1] and *p*.</p><p>[1]: not a definition</p></sec></body></article>"
        put: list[str] = []
        text = oa.jats_text(xml.encode(), put)
        self.assertEqual(put, ["A [title] here", "[Methods]", "See [1] and *p*.", "[1]: not a definition"])
        self.assertEqual(verdict.inserted_lost(text, put), 0)
        hit = {"source": "MED", "id": "12345678", "pmid": "12345678", "title": "A [bracketed] title", "abstractText": "Abstract with [1] and [bracketed]: text.", "authorString": "Kim J"}
        from acollect.adapters import public_apis as p
        from test_public_paths import resp
        got = p.fetch_pubmed_epmc(PUBMED, requester=lambda url, **k: resp(url, json.dumps({"resultList": {"result": [hit]}}), ctype="application/json"))
        self.assertEqual(got.inserted, ("A [bracketed] title", "Kim J", "Abstract with [1] and [bracketed]: text."))
        self.assertEqual(verdict.inserted_lost(got.body.decode(), got.inserted), 0)

    def test_cut_sections_are_checked_before_the_cut(self) -> None:
        toc = [node("[첫 구역]", 1, 0, 9), node("[둘째]", 2, 9, 9)]
        got = Site(toc, {"1": wrap(tags(paras(20, "the filing"))), "2": wrap(BODY)}).read(max_chars=600)
        text = got.body.decode()
        self.assertIn("중간에 잘린 구역", text)
        self.assertNotIn("도구가 넣은 글자", text)
        self.assertEqual(verdict.inserted_lost(text, got.inserted), 0)  # 자른 뒤의 글에서 남은 구역과 끝의 알림 줄
        self.assertTrue(any("일부만 읽음" in item for item in got.inserted))


class TextOfOneScreenIsNotEatenBySyntax(unittest.TestCase):
    """한 화면 안에서도, 원본에서 보이던 줄이 마크다운 문법으로 읽혀 사라지지 않는다. 추출기 셋이 같은 함수 하나를 쓴다."""

    LONG = "<p>" + "The company explains its business in this long sentence. " * 12 + "</p>"
    EATEN = ("[Main business]: https://example.com/x", "Here [Main business] stays as written.", "![Chart][Main business] follows", "<!-- written like a comment -->",
             "# starts with a hash", "---", "> quoted [Main business]", "Values *p* and __init__ here")

    def page(self, lines, tail: str = "") -> bytes:
        return ("<html><body><article><h1>Title</h1>" + self.LONG + "".join(f"<p>{html.escape(t)}</p>" for t in lines) + tail + self.LONG + "</article></body></html>").encode()

    def test_a_paragraph_that_looks_like_a_link_definition(self) -> None:
        """markdownify가 「[이름]: 주소」 문단을 링크 정의로 내보내, 그 문단과 같은 화면의 대괄호가 사라졌다."""
        for name in ("extract_markdownify", "extract_html_text", "extract_trafilatura"):
            doc = getattr(extractors, name)(self.page(self.EATEN[:2]), "https://e.org/a", CT)
            seen = letters(verdict.with_appendix(doc["markdown"], doc["appendix"]))
            for line in self.EATEN[:2]:
                self.assertIn(verdict._letters(line), seen, (name, line))
            self.assertEqual(verdict.inserted_lost(doc["markdown"], doc["inserted"]), 0, name)

    def test_every_shape_that_markdownify_used_to_lose(self) -> None:
        real = "<h2>A real heading</h2><ul><li>A real item</li></ul><ol><li>First numbered item</li></ol><hr><p>Bold <b>word</b> and a <a href='/a' title='hidden title'>link</a></p>"
        for tail, order in ((real, "뒤"), ("", "없음")):
            for name in ("extract_markdownify", "extract_html_text"):
                md = getattr(extractors, name)(self.page(self.EATEN, tail), "https://e.org/a", CT)["markdown"]
                seen = letters(md)
                for line in self.EATEN:
                    self.assertIn(verdict._letters(line), seen, (name, line, order))
                self.assertNotIn("hidden title", verdict.seen_text(md))
                if tail and name == "extract_markdownify":  # 변환기가 붙인 표시는 원본의 글자가 아니다. 그대로 둔다
                    for kept in ("## A real heading", "* A real item", "1. First numbered item", "**word**", '[link](/a "hidden title")', "\n---\n"):
                        self.assertIn(kept, md, kept)
                    self.assertEqual(md.count("\\-\\-\\-"), 1)  # 「---」라고 적힌 글 하나만 글자가 됐고, 원본의 가로줄은 가로줄이다

    def test_ordinary_pages_are_not_touched(self) -> None:
        page = self.page(["Plain sentence one.", "Numbers 1. and 2) inside a sentence.", "Email a_b@c.org and 50% (n = 20)."],
                         "<ol><li>Kim. Title, Nature 2020.</li><li>Lee. Other, Science 2021.</li></ol><ul><li>A bullet item</li></ul><table><tr><td>a</td><td>b</td></tr></table>")
        root = extractors._visible_root(page.decode())
        lines = extractors._node_text(root, keep_lines=True).splitlines()
        for name in ("extract_markdownify", "extract_trafilatura"):
            raw = None
            with mock.patch.object(extractors, "_restored", lambda md, text: (md, [])):
                raw = getattr(extractors, name)(page, "https://e.org/a", CT)["markdown"]
            self.assertEqual(verdict.restore_shown(raw, lines), (raw, []), name)

    def test_random_lines_of_marks_on_one_screen(self) -> None:
        """성질: 원본 화면의 줄마다, 그 글자가 추출한 글의 보이는 글에 그대로 있다(markdownify와 html_text. 문단 하나가 한 줄인 화면)."""
        rnd = random.Random(15)
        bits = ["word", "[q]", "[name]", "[1]", "*a*", "`c`", "x_y", "[q][name]", "end.", "[name]: value", "![pic][q]", "<b>", "&amp;", "#", ">", "1.", "-", "|", "~~s~~", "\\", "[^1]:", "<!--", "-->", "===",
                "---", "[name]: /url \"t\"", "__init__", "2)"]
        for _ in range(400):
            lines = [" ".join(rnd.choice(bits) for _ in range(rnd.randint(1, 7))) for _ in range(rnd.randint(2, 7))]
            for name in ("extract_markdownify", "extract_html_text"):
                doc = getattr(extractors, name)(self.page(lines), "https://e.org/a", CT)
                seen = letters(doc["markdown"])
                for line in lines:
                    self.assertIn(verdict._letters(line), seen, (name, line, lines))
                self.assertEqual(verdict.inserted_lost(verdict.with_appendix(doc["markdown"], doc["appendix"]), doc["inserted"]), 0, (name, lines))

    def test_a_list_item_that_starts_with_a_dash_keeps_the_dash_and_the_table_after_it(self) -> None:
        page = self.page([], "<ul><li>- dash item</li><li>plain item</li></ul><table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>")
        md = extractors.extract_markdownify(page, "https://e.org/a", CT)["markdown"]
        seen = verdict.seen_text(md)
        self.assertIn("- dash item", seen)
        self.assertIn("\n1 2\n", seen)  # 표는 표로 읽힌다(목록 뒤의 빈 줄이 남았다)

    def test_a_block_that_shows_only_part_of_its_lines(self) -> None:
        """무작위 6,000화면에서 나온 것: 「1. -」와 「1. 글」이 한 목록이 되어 앞 줄이 보이지 않았다. 일부만 보이는 덩어리도 되살린다."""
        lines = ["1. -", "1. [q][name] --- > __init__", "last plain line"]
        md = extractors.extract_markdownify(self.page(lines), "https://e.org/a", CT)["markdown"]
        for line in lines:
            self.assertIn(verdict._letters(line), letters(md), line)

    def test_what_cannot_be_restored_is_left_alone(self) -> None:
        """원본의 줄과 똑같지 않으면 되살리지 않는다. 변환기가 글자를 바꿔 버린 것(이 판의 한계)과 표의 칸은 그대로다."""
        md = "| Here [q] stays | x |\n|---|---|\n| 1 | 2 |\n\n[q]: /a\n\nTag bold and & sign"
        self.assertEqual(verdict.restore_shown(md, ["Here [q] stays x", "1 2", "Tag <b>bold</b> and &amp; sign"]), (md, []))


class LongLinesOfMarksAreCutWithFewParses(unittest.TestCase):
    """한 글자씩 빼며 수천 번 분석하지 않는다."""

    LINE = "x = a*b + c_d*e; y = [i](j) `k` "

    def test_parses_do_not_grow_with_the_limit(self) -> None:
        for limit in (1000, 2000, 4000, 16000):
            for text in ("    " + self.LINE * (limit // 8), self.LINE * (limit // 8), "| " + self.LINE * (limit // 8) + " |\n|---|\n| b |"):
                verdict.escape.cache_clear()
                began = time.monotonic()
                part = verdict.cut_text(text, limit)
                self.assertLessEqual(verdict.escape.cache_info().misses, 120, (limit, text[:20]))
                self.assertLess(time.monotonic() - began, 5, (limit, text[:20]))
                self.assertLessEqual(len(part), limit)
                self.assertTrue(letters(text).startswith(letters(part)))
                self.assertGreaterEqual(len(letters(part)) * 3, limit, (limit, text[:20]))  # 기호가 많아도 빈 글이 되지 않는다

    def test_sixty_thousand_characters_of_marks_on_one_line(self) -> None:
        """기호가 가득한 한 줄 60,000자. 분석 호출 수와 시간에 한도가 있다(DART 기본 한도가 60,000자다)."""
        parser = verdict._parser()
        real, calls = parser.parse, [0]

        def counted(*a, **k):
            calls[0] += 1
            return real(*a, **k)
        for name, line in (("marks", "*_[]()`<>&#~|\\" * 4286), ("code", "x = a*b + c_d*e; y = [i](j) `k` " * 1875), ("brackets", "[q] " * 15000)):
            for text in (line, "    " + line, "[q]: /x\n\n" + line):
                for limit in (59990, 30000):
                    for cached in (verdict.escape, verdict._seen_lines, verdict._blocks):
                        cached.cache_clear()
                    calls[0] = 0
                    began = time.monotonic()
                    with mock.patch.object(parser, "parse", counted):
                        part = verdict.cut_text(text, limit)
                    took = time.monotonic() - began
                    self.assertLessEqual(verdict.escape.cache_info().misses, 48, (name, limit))  # 잰 값은 많아야 33
                    self.assertLessEqual(calls[0], 220, (name, limit))  # 잰 값은 많아야 144
                    self.assertLess(took, 30, (name, limit))  # 잰 값은 많아야 5.5초. 느린 기계를 생각해 넉넉히 둔다
                    self.assertLessEqual(len(part), limit)
                    self.assertTrue(letters(text).startswith(letters(part)), (name, limit))
                    self.assertGreater(len(letters(part)), limit // 4, (name, limit))

    def test_the_chosen_prefix_fits_and_is_close_to_the_longest(self) -> None:
        rnd = random.Random(7)
        shorter = 0
        for _ in range(4000):
            line = "".join(rnd.choice("abcdefg hij *_[]()`<>&#-+1. \\|~") for _ in range(rnd.randint(1, 120)))
            room = rnd.randint(1, 140)
            size = verdict._fit(line, room)
            self.assertTrue(size == 0 or len(verdict.escape(line[:size])) <= room, (line, room))
            longest = next((n for n in range(len(line), 0, -1) if len(verdict.escape(line[:n])) <= room and (n == len(line) or n <= room)), 0)  # 한 글자씩 줄여 보는 방식
            self.assertLessEqual(size, longest, (line, room))
            shorter += size < longest
        self.assertLess(shorter, 40)  # 드물게 몇 글자 짧다(1% 미만). 자리 바로 아래 16개는 하나씩 보므로 대개는 가장 긴 것이다

    def test_a_line_that_fits_after_spaces_collapse_is_kept_whole(self) -> None:
        self.assertEqual(verdict._fit("a" + " " * 30 + "b", 5), 32)
        self.assertEqual((verdict._fit("abc", 0), verdict._fit("", 5), verdict._fit("abcdef", 3)), (0, 0, 3))


class ReferencesNeedAKnownBodyBox(unittest.TestCase):
    """분석기가 없으면 본문 상자를 확인할 수 없다. 참고문헌을 덧붙이지 않고 일부로 알린다."""

    PAGE = (f"<html><head><title>S</title></head><body><article><h1>S</h1>{tags(paras(20))}<h2>References</h2>"
            "<ol><li>Kim. Fig. [Protocol](/local), Journal 2024.</li><li>Other work, Nature 2020.</li></ol></article></body></html>").encode()

    def setUp(self) -> None:
        for cached in (verdict._seen_lines, verdict._blocks, verdict.escape):  # 분석기가 있을 때 읽어 둔 것을 쓰지 않게 한다
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)

    def test_without_the_parser_nothing_is_appended_and_it_is_partial(self) -> None:
        body = "\n\n".join(paras(20))
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertEqual(extractors._references_appendix(self.PAGE.decode(), body), "")
            v = verdict.classify(markdown=body, appendix=extractors._appendix(self.PAGE.decode(), body), raw_body=self.PAGE, content_type=CT)
        self.assertEqual((v.status, v.reason), (verdict.STATUS_PARTIAL, "missing_references"))

    def test_with_the_parser_the_body_box_decides_as_before(self) -> None:
        body = "\n\n".join(paras(20))
        self.assertIn("Kim. Fig. [Protocol](/local), Journal 2024.", verdict.seen_text(extractors._references_appendix(self.PAGE.decode(), body)))
        outside = self.PAGE.replace(b"<h2>References</h2>", b"</article><h2>References</h2>").replace(b"</ol></article>", b"</ol>")
        self.assertEqual(extractors._references_appendix(outside.decode(), body), "")

    def test_captions_without_the_parser_are_still_appended(self) -> None:
        """그림·표 설명의 보완 동작."""
        page = f"<html><body><article>{tags(paras(12))}<figure><figcaption>A visible caption.</figcaption></figure></article></body></html>"
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertIn("A visible caption.", extractors._captions_appendix(page, "\n\n".join(paras(12))))


if __name__ == "__main__":
    unittest.main()
