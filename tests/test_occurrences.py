"""문단은 등장 건수끼리 맞댄다.

내보낸 글의 같은 글 한 곳을 원본의 여러 문단에 맞았다고 세지 않는다. 같은 문단이 원본에 두 번 있고 내보낸 글에 한 번만 있으면 한 건이 없는 것이다.
없는 문단이 있는 「확인된 차이 없음」 줄은 앞말이 달라진다. 상태 값은 그대로다.
"""
from __future__ import annotations

import unittest
from unittest import mock

from acollect import core, verdict
from test_body_and_appendix import paras, tags
from test_one_final_comparison import ARTICLE, page, through_core

NOTICE = "This product is not a deposit and its principal is not protected by any insurance scheme."
LONG = "The committee voted to keep the rate unchanged and said it would watch the incoming data closely."
SHORT = "It would watch the incoming data closely."


class OccurrencesAreMatchedOneToOne(unittest.TestCase):
    def gone(self, md, paragraphs):
        return verdict.missing_paragraphs(md, paragraphs)

    def test_the_same_paragraph_twice_in_the_source(self) -> None:
        self.assertEqual(self.gone(f"Intro.\n\n{NOTICE}\n\nEnd.", [NOTICE, NOTICE]), [NOTICE])  # 한 번만 남았으면 한 건이 없다
        self.assertEqual(self.gone(f"{NOTICE}\n\nMiddle.\n\n{NOTICE}", [NOTICE, NOTICE]), [])
        self.assertEqual(self.gone(f"{NOTICE}", [NOTICE, NOTICE, NOTICE]), [NOTICE, NOTICE])
        self.assertEqual(self.gone("Nothing of it.", [NOTICE, NOTICE]), [NOTICE, NOTICE])
        self.assertEqual(self.gone(f"{NOTICE} {NOTICE}", [NOTICE, NOTICE]), [])  # 붙어 있어도 두 자리다

    def test_formatting_changes_are_still_allowed(self) -> None:
        broken = NOTICE.replace(" is not protected", "\nis **not** protected")
        self.assertEqual(self.gone(f"> {broken}\n\n{NOTICE}", [NOTICE, NOTICE]), [])  # 줄바꿈, 굵게, 인용 표시가 달라도 같은 글이다
        self.assertEqual(self.gone(f"> {broken}", [NOTICE, NOTICE]), [NOTICE])
        self.assertEqual(self.gone(NOTICE.replace("deposit", "deposits"), [NOTICE]), [NOTICE])  # 한 글자가 다르면 없는 것이다

    def test_one_place_is_not_used_for_two_paragraphs(self) -> None:
        """짧은 문단이 긴 문단의 끝부분과 같은 글자일 때: 긴 문단의 자리를 짧은 문단이 제 것으로 세지 않는다."""
        self.assertIn(verdict._letters(SHORT)[1:], verdict._letters(LONG))
        short = LONG[LONG.index("it would"):]
        self.assertEqual(self.gone(LONG, [LONG, short]), [short])
        self.assertEqual(self.gone(LONG, [short, LONG]), [short])  # 원본의 순서가 바뀌어도 긴 문단이 제 자리를 잡는다
        self.assertEqual(self.gone(f"{LONG}\n\n{short}", [short, LONG]), [])
        self.assertEqual(self.gone(short, [LONG, short]), [LONG])

    def test_which_copy_is_reported_and_the_order(self) -> None:
        a, b = "First paragraph of the story, long enough to count as one.", "Second paragraph of the story, long enough to count as one."
        self.assertEqual(self.gone(a, [a, b, a, b]), [b, a, b])  # 원본의 순서대로, 같은 문단은 뒤의 것이 남는다
        self.assertEqual(self.gone("", [a]), [a])
        self.assertEqual(self.gone(a, []), [])

    def test_many_copies_stay_fast(self) -> None:
        import time
        line = "Repeated footer line that is long enough to be counted as a paragraph."
        md = "\n\n".join([line] * 400)
        t0 = time.monotonic()
        self.assertEqual(len(self.gone(md, [line] * 600)), 200)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_no_parser_is_still_not_counted(self) -> None:
        with mock.patch.object(verdict, "_parser", return_value=None):
            self.assertIsNone(self.gone(NOTICE + " never parsed in this test file", [NOTICE, NOTICE]))


class ThroughTheReadEntry(unittest.TestCase):
    """수집 진입점에서: 같은 문단이 본문 한 곳과 상자글 한 곳에 있고 내보낸 글에 한 번만 남는 화면."""

    def test_one_of_two_same_paragraphs_dropped(self) -> None:
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<p>{NOTICE}</p>" + tags(paras(3, "the middle")) + f"<aside><p>{NOTICE}</p></aside>" + tags(paras(2, "the end")))
        out, meta = through_core(page(html))
        self.assertEqual(out["markdown"].count(NOTICE), 1)  # 이 추출기는 상자글을 건너뛴다. 남기게 되면 이 시험을 다시 써야 한다
        check = out["paragraph_check"]
        self.assertEqual((check["counted"], check["scope"], check["paragraphs"], check["not_in_text"]), (True, verdict.SCOPE_BODY, 10, 1))  # 분모는 등장 건수 그대로다
        self.assertEqual(out["result_status"], verdict.STATUS_SAME)  # 상태 값은 바뀌지 않는다
        self.assertEqual(out["status_line"], f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 10개 중 1개가 내보낸 글에 없음")
        self.assertEqual((meta["paragraph_check"], meta["status_line"], meta["result_status"]), (check, out["status_line"], verdict.STATUS_SAME))

    def test_both_copies_kept(self) -> None:
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<p>{NOTICE}</p>" + tags(paras(3, "the middle")) + f"<p>{NOTICE}</p>" + tags(paras(2, "the end")))
        out, meta = through_core(page(html))
        self.assertEqual(out["markdown"].count(NOTICE), 2)
        self.assertEqual((out["paragraph_check"]["paragraphs"], out["paragraph_check"]["not_in_text"]), (10, 0))
        self.assertEqual(out["status_line"], f"{verdict.STATUS_SAME} · 본문 구역 문단 10개 중 내보낸 글에 없는 것 0개")

    def test_whole_screen_scope_counts_occurrences_too(self) -> None:
        """본문 구역이 없는 화면도 같은 자다. 이 추출기는 이런 화면에서 되풀이된 문단을 한 번만 남긴다. 그 한 건이 수에 잡힌다."""
        html = "<html><body>" + tags(paras(4, "no area")) + f"<p>{NOTICE}</p><p>{NOTICE}</p></body></html>"
        out, meta = through_core(page(html))
        kept = out["markdown"].count(NOTICE)
        self.assertEqual(kept, 1)  # 추출기가 둘 다 남기게 되면 이 시험을 다시 써야 한다
        self.assertEqual(out["paragraph_check"], {"counted": True, "scope": verdict.SCOPE_SCREEN, "paragraphs": 6, "not_in_text": 1})
        self.assertIn("받은 화면 전체 문단 6개 중 1개가 내보낸 글에 없음", out["status_line"])


class TheLeadOfTheLine(unittest.TestCase):
    """없는 문단이 1개 이상인 「확인된 차이 없음」 줄만 앞말이 달라진다. 두 검사의 범위를 가른다. 상태 값은 그대로다."""

    def test_when_the_lead_changes(self) -> None:
        some = {"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 9, "not_in_text": 2}
        none = dict(some, not_in_text=0)
        unknown = {"counted": False, "scope": None, "paragraphs": None, "not_in_text": None}
        self.assertEqual(verdict.status_line(verdict.STATUS_SAME, some), f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 9개 중 2개가 내보낸 글에 없음")
        self.assertEqual(verdict.status_line(verdict.STATUS_SAME, none), f"{verdict.STATUS_SAME} · 본문 구역 문단 9개 중 내보낸 글에 없는 것 0개")
        self.assertEqual(verdict.status_line(verdict.STATUS_SAME, unknown), f"{verdict.STATUS_SAME} · {verdict.NOT_COUNTED}")
        for status in (verdict.STATUS_DIFF, verdict.STATUS_PARTIAL, verdict.STATUS_UNVERIFIED):
            self.assertTrue(verdict.status_line(status, some).startswith(status + " · "), status)

    def test_the_words(self) -> None:
        self.assertIn("확인된 차이 없음", verdict.SAME_WITHIN_TEXT)  # 방향 파일의 상태 말이 그대로 보인다
        self.assertIn("내보낸 글 안에서는", verdict.SAME_WITHIN_TEXT)  # 견줌의 범위
        self.assertIn("보증 아님", verdict.SAME_WITHIN_TEXT)
        self.assertNotIn(verdict.SAME_WITHIN_TEXT, verdict.ALL_STATUSES)  # 상태 값이 아니다. 사람이 읽는 줄의 앞말이다
        self.assertEqual(verdict.STATUS_SAME, "확인된 차이 없음(받은 화면 기준, 다 읽었다는 보증 아님)")


if __name__ == "__main__":
    unittest.main()
