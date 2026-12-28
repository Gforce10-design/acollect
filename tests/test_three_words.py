"""받은 글의 상태 말: 「다 읽었다」고 보증하지 않는다.

받았고 견준 글의 말은 셋이다: 다른 곳 찾음, 확인된 차이 없음, 미확인. 견주지 못했으면 반드시 미확인이다. 찾기는 「결과 n건」이다.
"""
from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from acollect import config, core, verdict
from acollect.adapters import FetchResult, extractors
from acollect.store import Store
from test_body_and_appendix import CT, paras, tags
from test_one_final_comparison import ARTICLE, page, through_core

OLD_WORDS = ("완독", "complete_body", "complete")  # 사람이 보는 출력과 기계가 읽는 출력 어디에도 없어야 하는 말
STORY = ARTICLE.format(tags(paras(6, "the story")))
ASIDE = "The east footbridge of the park stays closed until the safety inspection is finished."


def everything(out: dict, meta: dict) -> str:
    """읽기 결과에서 본문만 뺀, 밖으로 나가는 글 전부(상태, 이유, 알림, 저장 기록)."""
    return json.dumps({k: v for k, v in out.items() if k != "markdown"}, ensure_ascii=False) + json.dumps(meta, ensure_ascii=False)


class TheThreeWords(unittest.TestCase):
    def test_compared_and_nothing_found(self) -> None:
        out, meta = through_core(page(STORY))
        self.assertEqual((out["result_status"], out["reason"], out["compared"]), (verdict.STATUS_SAME, "no_difference_found", "no_difference"))
        self.assertIn("보증 아님", out["result_status"])
        self.assertIn("받은 화면 기준", out["result_status"])
        self.assertEqual((meta["result_status"], meta["compared"], meta["shown_differs"]), (verdict.STATUS_SAME, "no_difference", {"letters": 0, "lines": 0, "unchecked": False}))

    def test_compared_and_a_difference_found(self) -> None:
        html = ARTICLE.format(tags(paras(4, "the story")) + "<p># Literal label must stay.</p>" + tags(paras(2, "the end")))
        real = core._extract

        def unescaped(cfg, res):  # 추출기가 줄 앞의 #을 그대로 적어 제목 표시로 읽히게 된 경우
            doc, name = real(cfg, res)
            self.assertIn("\\# Literal", doc["markdown"])
            return dict(doc, markdown=doc["markdown"].replace("\\# Literal", "# Literal")), name

        with mock.patch.object(core, "_extract", unescaped):
            out, meta = through_core(page(html))
        self.assertEqual((out["result_status"], out["reason"], out["compared"], out["difference"]), (verdict.STATUS_DIFF, "shown_text_differs", "difference", True))
        self.assertIn("받은 화면 기준", out["result_status"])
        self.assertIn(verdict.SHOWN_CHANGED_NOTICE, out["notice"])
        self.assertNotIn("partial", out)  # 「일부」는 다른 축의 말이다

    def test_not_compared_is_always_unverified(self) -> None:
        """분석기가 없어 견주지 못한 경우. 까닭이 무엇이든 「미확인」이다."""
        with mock.patch.object(verdict, "_parser", return_value=None):
            out, meta = through_core(page(STORY))
        self.assertEqual((out["result_status"], out["compared"], out["unverified"]), (verdict.STATUS_UNVERIFIED, "not_compared", True))
        self.assertIn(verdict.NOT_COMPARED_NOTICE, out["notice"])
        self.assertIsNone(meta["shown_differs"])
        # 견줌 함수가 None을 준 경우(분석기 없음)만 따로 떼어서도 같다
        with mock.patch.object(verdict, "shown_gap", return_value=None):
            out, _ = through_core(page(STORY))
        self.assertEqual((out["result_status"], out["reason"]), (verdict.STATUS_UNVERIFIED, "shown_not_compared"))
        self.assertIn(verdict.NO_PARSER, out["notice"])
        # 화면을 글로 바꾼 길인데 원본의 줄을 하나도 얻지 못함
        with mock.patch.object(extractors, "screen_marked", return_value=[]):
            out, meta = through_core(page(STORY))
        self.assertEqual((out["result_status"], out["reason"], meta["shown_checked"]), (verdict.STATUS_UNVERIFIED, "shown_text_unchecked", 0))
        # 시간 한도
        with mock.patch.object(verdict, "GAP_SECONDS", -1.0):
            out, _ = through_core(page(STORY))
        self.assertEqual((out["result_status"], out["reason"]), (verdict.STATUS_UNVERIFIED, "shown_text_unchecked"))
        self.assertIn(verdict.SHOWN_UNCHECKED_NOTICE, out["notice"])

    def test_kinds_without_a_screen_are_unverified(self) -> None:
        """견줄 원본 화면이 없는 종류(JSON, 일반 글)는 받았어도 「미확인」이다."""
        for body, ctype in ((b'{"a": 1, "b": [1, 2, 3], "note": "a note that is long enough to count"}', "application/json"),
                            (("A plain sentence that is long enough. " * 30).encode(), "text/plain")):
            got = FetchResult(url="https://e.org/x", final_url="https://e.org/x", status=200, body=body, content_type=ctype, engine="urllib")
            out, meta = through_core(got)
            self.assertEqual((out["result_status"], out["reason"], out["compared"]), (verdict.STATUS_UNVERIFIED, "shown_not_compared", "not_compared"), ctype)
            self.assertIn(verdict.NO_SCREEN, out["notice"], ctype)
            self.assertEqual(meta["shown_checked"], 0, ctype)

    def test_the_inner_word_never_leaves(self) -> None:
        """도구 안의 중간 값 「받음」은 밖으로 나가지 않는다. 마지막 판정은 어떤 입력에도 그 값을 돌려주지 않는다."""
        gaps = (None, verdict.Gap(0, 0), verdict.Gap(3, 1), verdict.Gap(0, 0, True), verdict.Gap(3, 1, True))
        for status, gap, source, expected in itertools.product(
                (verdict.STATUS_RECEIVED, *verdict.ALL_STATUSES), gaps, ((), ["a line"]), (False, True)):
            with mock.patch.object(verdict, "shown_gap", return_value=gap):
                v, _ = verdict.judge_shown(verdict.Verdict(status, "r"), "a line", source, expected=expected)
            self.assertIn(v.status, verdict.ALL_STATUSES, (status, gap, source, expected))
            if status not in (verdict.STATUS_RECEIVED, verdict.STATUS_UNVERIFIED):
                self.assertEqual(v.status, status)  # 「일부」와 못 받은 상태는 바꾸지 않는다
        self.assertNotIn(verdict.STATUS_RECEIVED, verdict.ALL_STATUSES)
        self.assertNotIn(verdict.STATUS_RECEIVED, verdict.USABLE_STATUSES)
        for html in (STORY, ARTICLE.format("<p>short</p>"), "<html><body>" + "<li>menu</li>" * 40 + "</body></html>"):
            try:
                out, meta = through_core(page(html))
            except core.AllEnginesFailed:
                continue
            self.assertIn(out["result_status"], verdict.ALL_STATUSES, html[:60])
            self.assertNotIn(verdict.STATUS_RECEIVED, everything(out, meta))

    def test_structure_doubt_stays_unverified_unless_a_difference_is_found(self) -> None:
        doubt = verdict.Verdict(verdict.STATUS_UNVERIFIED, "insufficient_structure_evidence", notice="본문 완전성 미확인")
        same, _ = verdict.judge_shown(doubt, "a line", ["a line"])
        self.assertEqual((same.status, same.reason), (verdict.STATUS_UNVERIFIED, "insufficient_structure_evidence"))  # 견주어 못 찾았어도 구조의 의심은 남는다
        differs, _ = verdict.judge_shown(doubt, "another", ["a line"])
        self.assertEqual((differs.status, differs.reason), (verdict.STATUS_DIFF, "shown_text_differs"))

    def test_the_old_word_is_nowhere(self) -> None:
        """「완독」과 그와 같은 뜻의 코드값이 사람이 보는 출력과 기계가 읽는 출력 어디에도 없다."""
        seen = []
        real = core._extract
        seen.append(everything(*through_core(page(STORY))))
        with mock.patch.object(core, "_extract", lambda cfg, res: (lambda d, n: (dict(d, markdown=d["markdown"].replace("Paragraph 0", "Paragraph zero")), n))(*real(cfg, res))):
            out, meta = through_core(page(STORY))
            self.assertEqual(out["result_status"], verdict.STATUS_DIFF)
            seen.append(everything(out, meta))
        with mock.patch.object(verdict, "_parser", return_value=None):
            seen.append(everything(*through_core(page(STORY))))
        for text in seen:
            for word in OLD_WORDS:
                self.assertNotIn(word, text)
        names = [v for k, v in vars(verdict).items() if k.startswith("STATUS_")] + [verdict.results_status(3)]
        self.assertFalse([n for n in names if any(w in n for w in OLD_WORDS)])
        source = "".join(p.read_text() for p in Path(verdict.__file__).parent.rglob("*.py"))
        self.assertNotIn("complete_body", source)
        self.assertNotIn("STATUS_COMPLETE", source)
        self.assertNotIn("완독", source)

    def test_compare_word(self) -> None:
        got = {s: verdict.compare_word(verdict.Verdict(s, "r")) for s in verdict.ALL_STATUSES}
        self.assertEqual(got[verdict.STATUS_DIFF], "difference")
        self.assertEqual(got[verdict.STATUS_SAME], "no_difference")
        self.assertEqual(got[verdict.STATUS_UNVERIFIED], "not_compared")
        self.assertEqual({got[s] for s in (verdict.STATUS_PARTIAL, verdict.STATUS_BLOCKED, verdict.STATUS_ORIGIN_ERROR, verdict.STATUS_TOOL_ERROR, verdict.STATUS_EMPTY)}, {"not_applicable"})


class FindSaysOnlyHowMany(unittest.TestCase):
    def find(self, results, unresponsive=()):
        from acollect import adapters, transport
        from acollect.adapters import searchers
        cfg = config.load()
        body = json.dumps({"results": [{"title": f"query words {i}", "url": f"https://example.org/{i}", "content": "query words", "engines": ["b"]} for i in range(results)],
                           "unresponsive_engines": [[name, "timeout"] for name in unresponsive]}).encode()
        answer = lambda u, **kw: transport.TransportResponse(u, u, 200, body, "application/json", {}, False)
        adapters.REGISTRY["search"]["_t_fake"] = lambda q, **kw: searchers.search_searxng(q, requester=answer, **kw)
        try:
            cfg.search_engines = ["_t_fake"]
            with tempfile.TemporaryDirectory() as d:
                store = Store(Path(d))
                saved = {}
                save = store.save
                store.save = lambda **kw: saved.update(kw) or save(**kw)
                out = core.find(cfg, "query words", limit=10, store=store)
                store.close()
        finally:
            adapters.REGISTRY["search"].pop("_t_fake", None)
        return out, saved

    def test_results_are_counted_not_judged(self) -> None:
        out, saved = self.find(3)
        self.assertEqual((out["ok"], out["result_status"], saved["status"]), (True, "결과 3건", "결과 3건"))
        self.assertNotIn("compared", out)
        for word in OLD_WORDS + ("차이 없음", "다른 곳"):
            self.assertNotIn(word, json.dumps(out, ensure_ascii=False))
        out, _ = self.find(0)
        self.assertEqual(out["result_status"], verdict.STATUS_EMPTY)
        out, _ = self.find(2, unresponsive=["google"])
        self.assertEqual(out["result_status"], verdict.STATUS_PARTIAL)  # 답하지 않은 검색 엔진이 있다는 뜻의 「일부」는 그대로다


class ParagraphsAreCountedTheSameWayForAnyTool(unittest.TestCase):
    """빠진 문단을 세는 함수는 하나이고, 어느 도구의 글에도 같은 함수를 쓴다."""

    HTML = ("<html><body><nav><a href='/a'>Home</a><a href='/b'>A long menu entry that names a whole section of the site</a></nav>"
            "<main><article><h1>A story</h1><p>The first paragraph of the story says enough to be counted here.</p>"
            f"<aside><p>{ASIDE}</p></aside><p>Short.</p><p>The last paragraph of the story also says enough to be counted.</p>"
            "<footer><p>Copyright notice that is long enough to look like a paragraph of text.</p></footer></article></main>"
            "<footer><p>Site footer text that is long enough to look like a paragraph too.</p></footer></body></html>")

    def test_lines_and_their_marks(self) -> None:
        marked = extractors.screen_marked(self.HTML)
        self.assertEqual([line for line, _ in marked], extractors.screen_lines(self.HTML))
        inside = [line for line, mark in marked if mark]
        self.assertEqual(inside, ["A story", "The first paragraph of the story says enough to be counted here.", ASIDE, "Short.",
                                  "The last paragraph of the story also says enough to be counted."])  # 본문 구역 안의 꼬리말과 구역 밖의 메뉴·꼬리말은 뺀다. 곁글은 남는다
        self.assertEqual([m for _, m in extractors.screen_marked("<html><body><p>No area here, only a paragraph of text.</p></body></html>")], [False])
        self.assertEqual(extractors.screen_marked("<div role='main'><p>x</p></div>"), [("x", True)])

    def test_what_counts_as_a_paragraph(self) -> None:
        for line, want in (("Home", False), ("Short.", False), ("A sentence here.", True), ("문장 하나가 여기에 있습니다", True), ("문장입니다", False), ("가" * 40, True), ("a b c " * 14, True),
                           ("Read more", False), ("x" * 39, False)):
            self.assertEqual(verdict.is_paragraph(line), want, line)

    def test_the_same_function_for_two_tools(self) -> None:
        marked = extractors.screen_marked(self.HTML)
        inside = [line for line, mark in marked if mark and verdict.is_paragraph(line)]
        every = [line for line, _ in marked if verdict.is_paragraph(line)]
        self.assertEqual((len(inside), len(every)), (3, 6))
        ours = "# A story\n\nThe first paragraph of the story says enough to be counted here.\n\nThe last paragraph of the story also says enough to be counted."
        theirs = ("[Home](/a)\n\n# A story\n\nThe first paragraph of the story says enough\nto be counted here.\n\n> " + ASIDE +
                  "\n\nThe last paragraph of the story also says **enough** to be counted.")
        self.assertEqual(verdict.missing_paragraphs(ours, inside), [ASIDE])  # 모양: 본문 사이의 상자글이 빠졌다
        self.assertEqual(verdict.missing_paragraphs(theirs, inside), [])  # 줄바꿈, 굵게, 인용 표시가 달라도 같은 글이면 있는 것이다
        self.assertEqual(len(verdict.missing_paragraphs(ours, every)), 4)
        self.assertEqual(len(verdict.missing_paragraphs(theirs, every)), 3)
        self.assertEqual(verdict.missing_paragraphs("The first paragraph of the story says enough to be counted there.", inside[:1]), inside[:1])  # 한 글자가 다르면 없는 것이다
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertIsNone(verdict.missing_paragraphs(ours + "\n\nNot parsed before.", inside))  # 분석기가 없으면 세지 못한 것이다. 0이 아니다

    def test_a_skipped_box_in_the_body_is_told_as_a_number_not_as_a_word(self) -> None:
        """화면. 상태 말은 그대로이고, 상태 말과 같은 줄에 범위와 없는 문단 수가 나온다."""
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<aside><p>{ASIDE}</p></aside>" + tags(paras(3, "the end")))
        out, meta = through_core(page(html))
        self.assertNotIn(ASIDE, out["markdown"])  # 이 추출기는 상자글을 건너뛴다. 남기게 되면 이 시험을 다시 써야 한다
        self.assertEqual(out["result_status"], verdict.STATUS_SAME)
        check = out["paragraph_check"]
        self.assertEqual((check["counted"], check["scope"], check["not_in_text"]), (True, verdict.SCOPE_BODY, 1))
        self.assertEqual(out["status_line"], f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 {check['paragraphs']}개 중 1개가 내보낸 글에 없음")  # 없는 문단이 있을 때의 앞말
        self.assertNotIn("\n", out["status_line"])  # 한 줄이다: 상태, 범위, 수
        self.assertEqual((meta["paragraph_check"], meta["status_line"]), (check, out["status_line"]))  # 기계가 읽는 기록에도 같은 수가 있다

    def test_nothing_skipped_says_zero_with_its_scope(self) -> None:
        out, meta = through_core(page(STORY))
        check = out["paragraph_check"]
        self.assertEqual((check["counted"], check["scope"], check["not_in_text"]), (True, verdict.SCOPE_BODY, 0))
        self.assertEqual(out["status_line"], f"{verdict.STATUS_SAME} · 본문 구역 문단 {check['paragraphs']}개 중 내보낸 글에 없는 것 0개")

    def test_a_screen_without_a_body_area_is_counted_over_the_whole_screen(self) -> None:
        """본문 구역이 없는 화면은 받은 화면 전체로 센다. 범위의 이름이 달라진다."""
        html = "<html><body>" + tags(paras(6, "no area")) + "</body></html>"
        out, meta = through_core(page(html))
        self.assertEqual(out["paragraph_check"], {"counted": True, "scope": verdict.SCOPE_SCREEN, "paragraphs": 6, "not_in_text": 0})
        self.assertIn("받은 화면 전체 문단 6개 중", out["status_line"])
        real = core._extract

        def drops_one(cfg, res):  # 추출기가 문단 하나를 빠뜨린 경우
            doc, name = real(cfg, res)
            lines = [x for x in doc["markdown"].split("\n\n") if "Paragraph 2 " not in x]
            self.assertEqual(len(lines) + 1, len(doc["markdown"].split("\n\n")))
            return dict(doc, markdown="\n\n".join(lines)), name

        with mock.patch.object(core, "_extract", drops_one):
            out, meta = through_core(page(html))
        self.assertEqual(out["paragraph_check"], {"counted": True, "scope": verdict.SCOPE_SCREEN, "paragraphs": 6, "not_in_text": 1})
        self.assertTrue(out["status_line"].endswith("· 받은 화면 전체 문단 6개 중 1개가 내보낸 글에 없음"))
        self.assertTrue(out["status_line"].startswith(verdict.SAME_WITHIN_TEXT if out["result_status"] == verdict.STATUS_SAME else out["result_status"]))

    def test_what_cannot_be_counted_is_unverified_not_zero(self) -> None:
        """Verdict 조건: 셀 수 없으면 0이 아니라 미확인이다. 사람이 읽는 줄에도 기계가 읽는 칸에도."""
        none = {"counted": False, "scope": None, "paragraphs": None, "not_in_text": None}
        fresh = ARTICLE.format(tags(paras(6, "never parsed before")))  # 화면 글로 바꾼 적이 없는 글이어야 한다(바꾼 결과는 기억해 둔다)
        with mock.patch.object(verdict, "_parser", return_value=None):  # 분석기 없음
            out, meta = through_core(page(fresh))
        self.assertEqual((out["paragraph_check"], meta["paragraph_check"]), (none, none))
        self.assertEqual(out["status_line"], f"{verdict.STATUS_UNVERIFIED} · {verdict.NOT_COUNTED}")
        with mock.patch.object(extractors, "screen_marked", return_value=[]):  # 화면을 읽지 못함
            out, meta = through_core(page(STORY))
        self.assertEqual(out["paragraph_check"], none)
        for body, ctype in ((b'{"a": 1, "note": "a note that is long enough to count as text"}', "application/json"),
                            (("A plain sentence that is long enough. " * 30).encode(), "text/plain")):  # 견줄 화면이 없는 종류
            got = FetchResult(url="https://e.org/x", final_url="https://e.org/x", status=200, body=body, content_type=ctype, engine="urllib")
            out, meta = through_core(got)
            self.assertEqual((out["paragraph_check"], meta["paragraph_check"]), (none, none), ctype)
            self.assertTrue(out["status_line"].endswith(verdict.NOT_COUNTED), ctype)
            self.assertNotIn("0개", out["status_line"], ctype)

    def test_every_read_result_has_the_line_and_the_number(self) -> None:
        """받은 읽기 결과에는 어떤 상태든 같은 줄과 같은 칸이 있다. 수가 있으면 범위가 있고, 못 셌으면 둘 다 없다."""
        short = ARTICLE.format("<p>short</p>")
        for html in (STORY, short, "<html><body>" + "<li>menu</li>" * 40 + "</body></html>", ParagraphsAreCountedTheSameWayForAnyTool.HTML):
            try:
                out, meta = through_core(page(html))
            except core.AllEnginesFailed:
                continue
            check = out["paragraph_check"]
            self.assertEqual(set(check), {"counted", "scope", "paragraphs", "not_in_text"})
            self.assertEqual(check["counted"], check["not_in_text"] is not None)
            self.assertEqual(check["counted"], check["scope"] in (verdict.SCOPE_BODY, verdict.SCOPE_SCREEN))
            self.assertEqual(out["status_line"], verdict.status_line(out["result_status"], check))
            self.assertIn(out["result_status"].split("(")[0], out["status_line"])  # 상태 말은 줄 안에 그대로 보인다
            if check["counted"] and check["not_in_text"]:
                self.assertIn(check["scope"], out["status_line"])
                self.assertIn(f"{check['not_in_text']}개가 내보낸 글에 없음", out["status_line"])

    def test_the_count_itself(self) -> None:
        body = ["A story", "The first paragraph of the story says enough to be counted here.", ASIDE]
        screen = ["Home", *body, "Site footer text that is long enough to look like a paragraph too."]
        md = "# A story\n\nThe first paragraph of the story says enough to be counted here."
        self.assertEqual(verdict.paragraph_check(md, body, screen), {"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 2, "not_in_text": 1})
        self.assertEqual(verdict.paragraph_check(md, [], screen), {"counted": True, "scope": verdict.SCOPE_SCREEN, "paragraphs": 3, "not_in_text": 2})
        self.assertEqual(verdict.paragraph_check(md, ["A story"], screen)["scope"], verdict.SCOPE_SCREEN)  # 본문 구역에 문단이 없으면 화면 전체로
        self.assertEqual(verdict.paragraph_check(md, [], ["Home", "Menu"]), {"counted": True, "scope": verdict.SCOPE_SCREEN, "paragraphs": 0, "not_in_text": 0})
        self.assertFalse(verdict.paragraph_check(md, body, [])["counted"])  # 원본 줄이 없으면 세지 못한 것이다
        self.assertFalse(verdict.paragraph_check(md, None, None)["counted"])
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertFalse(verdict.paragraph_check(md + "\n\nNot parsed before.", body, screen)["counted"])
        self.assertEqual(verdict.paragraph_words({"counted": False, "scope": None, "paragraphs": None, "not_in_text": None}), verdict.NOT_COUNTED)

if __name__ == "__main__":
    unittest.main()
