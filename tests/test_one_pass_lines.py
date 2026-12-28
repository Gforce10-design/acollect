"""화면 글로 바꿀 때 링크마다 앞글을 다시 훑거나 복사하지 않는다. 번호만 든 링크를 가리는 답은 그대로다."""
import re
import sys
import unittest

from acollect import verdict

NUMBER = re.compile(r"\s*\d{1,4}")


class CountingNumber:
    """번호 식을 대신해, 견줄 때마다 훑을 수 있는 글자 수를 적는다."""

    def __init__(self):
        self.seen = 0

    def fullmatch(self, text, start=0):
        self.seen += len(text) - start
        return NUMBER.fullmatch(text, start)


def touched(markdown):
    """_lines_of 안에서 글자열 메서드와 번호 식이 받은 글자 수의 합."""
    tokens = verdict._parser().parse(markdown)
    counter, total, code = CountingNumber(), [0], verdict._lines_of.__code__

    def watch(frame, event, arg):
        if event == "c_call" and frame.f_code is code and isinstance(getattr(arg, "__self__", None), str):
            total[0] += len(arg.__self__)

    real, verdict._LINKED_NUMBER_RE = verdict._LINKED_NUMBER_RE, counter
    sys.setprofile(watch)
    try:
        verdict._lines_of(tokens)
    finally:
        sys.setprofile(None)
        verdict._LINKED_NUMBER_RE = real
    return total[0] + counter.seen


class OnePassTest(unittest.TestCase):
    def test_doubling_links_about_doubles_the_characters_touched(self):
        shapes = {
            "일반 링크": lambda n: " ".join(f"[Reference {i:05d}](/notes/{i:05d})" for i in range(n)),
            "빈칸만 든 링크": lambda n: "[&nbsp;](/a)" * n,
            "글 뒤의 번호 링크": lambda n: "가" + " [12](#r)" * n,
        }
        for name, make in shapes.items():
            with self.subTest(name):
                small, big = touched(make(1024)), touched(make(2048))
                self.assertLess(big, 2.2 * small + 100)
                self.assertLess(big, 2 * len(make(2048)))

    def test_number_only_link_at_the_head_of_a_line(self):
        cases = {
            "[12](#r) Kim": [("12 Kim", 2)],
            "&nbsp;[12](#r) Kim": [("\xa012 Kim", 3)],
            "[&nbsp;](#a)[12](#r) Kim": [("\xa012 Kim", 3)],
            "![그림](p.png)[12](#r) Kim": [(" 12 Kim", 3)],
            "가 [12](#r) Kim": [("가 12 Kim", 0)],
            "[가](#a)[12](#r)": [("가12", 0)],
            "[12345](#r) Kim": [("12345 Kim", 0)],
            "[12](#r)[13](#s) Kim": [("1213 Kim", 2)],
            "가\n[12](#r) Kim": [("가", 0), ("12 Kim", 2)],
            "[가\n12](#r) Kim": [("가", 0), ("12 Kim", 2)],
            "[&nbsp;\n12](#r) Kim": [("\xa0", 0), ("12 Kim", 2)],
            "- [12](#r) Kim": [("12 Kim", 2)],
            "3. [12](#r) Kim": [("3. 12 Kim", 0)],
        }
        for markdown, want in cases.items():
            with self.subTest(markdown):
                self.assertEqual(verdict._lines_of(verdict._parser().parse(markdown)), want)


if __name__ == "__main__":
    unittest.main()
