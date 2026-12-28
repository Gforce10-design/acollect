"""빠진 문단 수의 정의.

빠진 문단 수 = 원본 문단의 등장 건수 − 내보낸 글에서 서로 겹치지 않게 자리를 줄 수 있는 문단의 최대 건수.
세는 순서(긴 것부터, 앞에서부터, 줄 경계부터)에 따라 수가 달라지지 않는다. 최대를 증명하지 못하면 수를 내지 않는다.

참값은 이 파일 안의 따로 짠 단순한 구현(truth)으로 구한다: 문단마다 「자리 하나를 고르거나 고르지 않는」 모든 경우를 다 해 본다.
"""
from __future__ import annotations

import inspect
import itertools  # noqa: F401
import random
import time
import unittest
from unittest import mock

from acollect import verdict
from test_body_and_appendix import paras, tags
from test_one_final_comparison import ARTICLE, page, through_core

A = "The harbour wall was inspected on Monday and found to be sound."
B = "Repairs to the north gate will begin after the spring tides."
NOTICE = "This product is not a deposit and its principal is not protected by any insurance scheme."


def letters(lines):
    return "".join(verdict._letters(line) for line in lines)


def truth(lines, keys) -> int:
    """자리를 받을 수 있는 문단의 최대 건수. 전수로 구한다(작은 입력에만 쓴다). 도구의 구현과 아무것도 나눠 쓰지 않는다."""
    whole = letters(lines)
    spots = [[(i, i + len(k)) for i in range(len(whole) - len(k) + 1) if whole.startswith(k, i)] if k else None for k in keys]
    best = 0

    def go(i, taken, n):
        nonlocal best
        if n + len(keys) - i <= best:
            return
        if i == len(keys):
            best = n
            return
        if spots[i] is None:  # 글자가 없는 문단은 찾을 것이 없다
            go(i + 1, taken, n + 1)
            return
        for a, b in spots[i]:
            if all(b <= c or d <= a for c, d in taken):
                go(i + 1, taken + [(a, b)], n + 1)
        go(i + 1, taken, n)
    go(0, [], 0)
    return best


def placed(lines, keys, **kw):
    found = verdict.place_paragraphs(lines, [verdict._letters(k) for k in keys], **kw)
    return None if found is None else sum(found)


def gone(lines, keys) -> int:
    return len(keys) - placed(lines, keys)


def crossing(lines, keys) -> bool:
    """어느 문단의 자리가 내보낸 글의 줄 경계를 넘는가(줄을 이어야만 생기는 자리가 있는가)."""
    whole, edges, at = letters(lines), set(), 0
    for line in lines:
        at += len(verdict._letters(line))
        edges.add(at)
    for k in {verdict._letters(k) for k in keys} - {""}:
        i = whole.find(k)
        while i != -1:
            if any(i < e < i + len(k) for e in edges):
                return True
            i = whole.find(k, i + 1)
    return False


class TheDefinition(unittest.TestCase):
    def test_the_boundary_first_conflict(self) -> None:
        """원본이 「A+B」, 「A」, 「B」이고 내보낸 글이 「A+B」 한 문단. 줄과 꼭 맞는 자리를 먼저 고정하면 1건이지만 최대는 2건이다. 빠진 문단 1."""
        both = A + " " + B
        self.assertEqual(gone([both], [both, A, B]), 1)
        for order in itertools.permutations([both, A, B]):
            self.assertEqual(gone([both], list(order)), 1, order)
        self.assertEqual(verdict.place_paragraphs([both], [verdict._letters(x) for x in (both, A, B)]), [False, True, True])
        self.assertEqual(gone([A, B], [both, A, B]), 1)  # 내보낸 글의 줄이 나뉘어 있어도 같다
        self.assertEqual(gone([both, A], [both, A, B]), 1)  # 「A+B」와 「A」가 따로 있어도 셋이 다 자리를 받지는 못한다(「A+B」와 B가 겹친다)
        self.assertEqual(gone([both, A, B], [both, A, B]), 0)

    def test_all_three_are_there_wherever_the_long_one_is(self) -> None:
        """앞 두 문단의 끝과 시작을 이으면 긴 문단과 같은 글이 된다. 셋이 모두 있으면 긴 문단이 어디에 있든 0이다."""
        tail, head = "The sea wall at the north quay was rebuilt.", "Work on the south quay starts in May."
        first, second, long = "Report of the harbour board. " + tail, head + " Costs are set out below.", tail + " " + head
        self.assertIn(verdict._letters(long), verdict._letters(first) + verdict._letters(second))
        for order in itertools.permutations([first, second, long]):
            self.assertEqual(gone(list(order), [first, second, long]), 0, order)
            for source in itertools.permutations([first, second, long]):
                self.assertEqual(gone(list(order), list(source)), 0)
        self.assertEqual(gone([first, second], [first, second, long]), 1)  # 긴 문단이 따로 없으면 한 건이 빠진 것이다(앞 두 문단의 자리와 겹친다)
        self.assertEqual(gone([first + " " + second], [long]), 0)

    def test_one_of_two_same_paragraphs(self) -> None:
        """같은 글이 되풀이될 때."""
        self.assertEqual(gone(["Intro.", NOTICE, "End."], [NOTICE, NOTICE]), 1)
        self.assertEqual(gone([NOTICE, NOTICE], [NOTICE, NOTICE]), 0)
        self.assertEqual(gone([NOTICE + NOTICE], [NOTICE, NOTICE, NOTICE]), 1)
        self.assertEqual(gone([NOTICE] * 3, [NOTICE, NOTICE]), 0)  # 내보낸 글에 더 많아도 빠진 것은 없다

    def test_one_place_is_not_counted_twice_and_a_free_place_is_not_called_missing(self) -> None:
        """한 문단이 다른 문단의 일부일 때, 끝과 시작이 겹칠 때."""
        part = A[A.index("and found"):]
        self.assertEqual(gone([A], [A, part]), 1)  # 한 자리로 두 건을 맞았다고 하지 않는다
        self.assertEqual(gone([A, part], [A, part]), 0)
        self.assertEqual(gone([part, A], [part, A]), 0)
        self.assertEqual(gone([A], [part, part]), 1)
        left, right = "xxxx The gate is shut at dusk.", "The gate is shut at dusk. yyyy"
        joined = "xxxx The gate is shut at dusk. yyyy"
        self.assertEqual(gone([joined], [left, right]), 1)  # 끝과 시작이 겹친다: 둘 다 자리를 받을 수는 없다
        self.assertEqual(gone([left, right], [left, right]), 0)
        self.assertEqual(gone([joined, left], [left, right]), 0)

    def test_only_spaces_line_breaks_and_emphasis_may_differ(self) -> None:
        md = "> " + NOTICE.replace(" is not protected", "\nis **not** protected")
        self.assertEqual(verdict.missing_paragraphs(md, [NOTICE]), [])
        for other in (NOTICE.replace("deposit", "deposits"), NOTICE.replace(".", ""), NOTICE.replace("not a", "nota "), NOTICE.replace("This", "this")):
            self.assertEqual(verdict.missing_paragraphs(other, [NOTICE]) == [], verdict._letters(other) == verdict._letters(NOTICE), other)
        self.assertEqual(verdict.missing_paragraphs(NOTICE.replace("insurance", "public insurance"), [NOTICE]), [NOTICE])  # 사이의 다른 글을 건너뛰어 맞추지 않는다
        self.assertEqual(verdict.missing_paragraphs(NOTICE[:40] + "\n\nSomething else entirely.\n\n" + NOTICE[40:], [NOTICE]), [NOTICE])

    def test_empty_things(self) -> None:
        self.assertEqual(verdict.place_paragraphs([], []), [])
        self.assertEqual(verdict.place_paragraphs([], ["abc"]), [False])
        self.assertEqual(verdict.place_paragraphs(["", "   "], ["abc"]), [False])
        self.assertEqual(verdict.place_paragraphs(["abc"], ["", "abc", ""]), [True, True, True])  # 글자가 없는 문단은 찾을 것이 없다. 빠졌다고 하지 않는다
        self.assertEqual(verdict.missing_paragraphs("", [A]), [A])
        self.assertEqual(verdict.missing_paragraphs(A, []), [])
        self.assertEqual(verdict.missing_paragraphs(A, ["  \n "]), [])

    def test_which_ones_are_named(self) -> None:
        """수는 정의로 정해진다. 이름은 최대 배정 하나에서 나온다: 건수가 같으면 줄과 꼭 맞는 자리가 먼저고, 같은 문단은 뒤의 것이 남는다."""
        part = A[A.index("and found"):]
        self.assertEqual(verdict.missing_paragraphs(A, [A, part]), [part])
        self.assertEqual(verdict.missing_paragraphs(A, [part, A]), [part])  # 건수는 어느 쪽이든 1. 줄과 꼭 맞는 A가 자리를 받는다
        self.assertEqual(verdict.missing_paragraphs(part, [A, part]), [A])
        self.assertEqual(verdict.missing_paragraphs(A, [A, B, A, B]), [B, A, B])
        # 줄 경계를 넘는 자리가 먼저 끝까지 닿는 모양: 건수는 어느 쪽이든 1. 줄과 꼭 맞는 쪽이 자리를 받는다
        self.assertEqual(verdict.place_paragraphs(["a", "bc"], ["ab", "bc"]), [False, True])
        self.assertEqual(verdict.place_paragraphs(["a", "bc"], ["bc", "ab"]), [True, False])
        first, second = "The tide tables are printed here.", "They are corrected each year in March."
        across = first[first.index("printed"):] + " " + second[:second.index("each")].strip()
        self.assertEqual(verdict.missing_paragraphs(first + "\n\n" + second, [across, second]), [across])
        self.assertEqual(verdict.missing_paragraphs(first + "\n\n" + second, [second, across]), [across])


class AgainstTheTruth(unittest.TestCase):
    """무작위로 만든 작은 입력에서 전수로 구한 참값과 도구의 수가 같다."""

    def case(self, rng):
        alphabet = rng.choice(["ab", "abc", "ab.", "aab"])
        kinds = ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 5))) for _ in range(rng.randint(1, 4))]
        if rng.random() < 0.3 and len(kinds) > 1:
            kinds.append(kinds[0] + kinds[1])  # 두 문단을 이은 것과 같은 글
        if rng.random() < 0.3:
            kinds.append(kinds[0][1:] + rng.choice(alphabet))  # 다른 문단과 끝·시작이 겹치는 글
        keys = [rng.choice(kinds) for _ in range(rng.randint(1, 7))]
        if rng.random() < 0.1:
            keys.append("")
        out = [k for k in keys if rng.random() < 0.7]  # 일부를 뺀다
        out += [rng.choice(kinds) for _ in range(rng.randint(0, 2))]  # 더 넣는다
        out += ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 3))) for _ in range(rng.randint(0, 2))]  # 다른 글
        rng.shuffle(out)  # 섞는다
        lines = []
        for piece in out:  # 이어 붙인다
            if lines and rng.random() < 0.4:
                lines[-1] += rng.choice(["", " "]) + piece
            else:
                lines.append(piece)
        return lines, keys

    def test_random_inputs(self) -> None:
        rng = random.Random(56)
        seen, tight = set(), 0
        for n in range(6000):
            lines, keys = self.case(rng)
            want = truth(lines, keys)
            self.assertEqual(placed(lines, keys), want, (n, lines, keys))
            seen.add(len(keys) - want)
            again = keys[:]
            rng.shuffle(again)
            self.assertEqual(placed(lines, again), want, (n, lines, again))  # 원본의 순서를 바꿔도 같다
            # 내보낸 글의 줄 순서를 바꿨을 때: 참값과는 언제나 같고, 줄 경계를 넘는 자리가 앞뒤 어디에도 없으면 수도 그대로다
            moved = lines[:]
            rng.shuffle(moved)
            self.assertEqual(placed(moved, keys), truth(moved, keys), (n, moved, keys))
            if not crossing(lines, keys) and not crossing(moved, keys):
                tight += 1
                self.assertEqual(placed(moved, keys), want, (n, lines, moved, keys))
            # 줄을 모두 이어 붙였을 때: 참값과 같고, 줄 경계를 넘는 자리가 없던 입력이면… 이어도 글자는 같으므로 자리도 같다
            self.assertEqual(placed(["".join(lines)], keys), want, (n, lines, keys))
        self.assertGreaterEqual(len(seen), 5)  # 빠진 수가 0부터 여러 값으로 고루 나왔다
        self.assertGreater(tight, 500)

    def test_random_inputs_under_a_small_limit(self) -> None:
        """한도가 작을 때: 수를 내면 그 수는 참값이고, 못 내면 None이다. 틀린 수는 없다."""
        rng = random.Random(5656)
        none = 0
        for n in range(2000):
            lines, keys = self.case(rng)
            got = placed(lines, keys, work=rng.randint(0, 120))  # 한도는 일의 한도 하나다
            if got is None:
                none += 1
            else:
                self.assertEqual(got, truth(lines, keys), (n, lines, keys))
        self.assertGreater(none, 100)
        self.assertLess(none, 1900)

    def test_bigger_inputs_against_a_bound(self) -> None:
        """전수가 안 되는 크기: 서로 다른 문단 300개를 섞고 일부를 뺀 글. 참값을 따로 안다(뺀 수)."""
        rng = random.Random(7)
        keys = ["Paragraph number %d of the long report, with its own words %s." % (i, "x" * (i % 7)) for i in range(300)]
        kept = [k for k in keys if rng.random() < 0.8]
        rng.shuffle(kept)
        self.assertEqual(gone(kept, keys), len(keys) - len(kept))
        self.assertEqual(gone(kept + kept, keys + keys), 2 * (len(keys) - len(kept)))


class WhenTheMostCannotBeProved(unittest.TestCase):
    def test_many_copies(self) -> None:
        line = "Repeated footer line that is long enough to be counted as a paragraph."
        t0 = time.monotonic()
        self.assertEqual(gone([line] * 400, [line] * 600), 200)
        self.assertEqual(gone([line] * 600, [line] * 400), 0)
        self.assertEqual(gone([" ".join([line] * 50)], [line] * 60), 10)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_a_very_long_screen(self) -> None:
        keys = ["Line %d of a very long page that goes on and on, as such pages do." % i for i in range(4000)]
        t0 = time.monotonic()
        got = verdict.place_paragraphs(keys[:3990], [verdict._letters(k) for k in keys])
        self.assertLess(time.monotonic() - t0, 15.0)
        self.assertEqual(sum(got), 3990)  # 같은 입력은 언제나 같은 답이다. 이 글은 한도 안이다

    def test_the_same_number_in_all_three_places(self) -> None:
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<p>{NOTICE}</p>" + tags(paras(3, "the middle")) + f"<aside><p>{NOTICE}</p></aside>" + tags(paras(2, "the end")))
        out, meta = through_core(page(html))
        self.assertEqual(out["paragraph_check"], {"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 10, "not_in_text": 1})
        self.assertEqual(out["status_line"], f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 10개 중 1개가 내보낸 글에 없음")
        self.assertEqual((meta["paragraph_check"], meta["status_line"]), (out["paragraph_check"], out["status_line"]))


class OneWayOfCounting(unittest.TestCase):
    def test_both_scopes_use_the_same_function(self) -> None:
        source = inspect.getsource(verdict.paragraph_check)
        self.assertEqual(source.count("missing_paragraphs("), 1)  # 본문 구역이든 화면 전체든 같은 한 줄로 센다
        self.assertEqual(inspect.getsource(verdict.missing_paragraphs).count("place_paragraphs("), 1)
        self.assertEqual(inspect.getsource(verdict).count("def place_paragraphs("), 1)

    def test_nothing_is_fixed_first(self) -> None:
        """세는 길에 긴 것부터, 앞에서부터, 줄 경계부터 자리를 먼저 고정하는 단계가 없다: 그런 요령으로는 틀리는 입력들에서 참값이 나온다."""
        cases = [
            (["abab"], ["abab", "ab", "ab"]),  # 긴 것부터 잡으면 1건, 최대는 2건
            (["aab"], ["aa", "ab"]),  # 겹친다: 1건
            (["abcab"], ["abc", "bca", "ab"]),  # 앞에서부터 「abc」를 잡아도, 「bca」를 잡아도 2건은 안 된다. 「abc」+「ab」가 2건
            (["ab", "cd"], ["bc", "ab", "cd"]),  # 줄 경계를 넘는 「bc」를 잡으면 1건, 최대는 2건
            (["abcd"], ["bc", "ab", "cd", "abcd"]),  # 줄과 꼭 맞는 「abcd」를 먼저 잡으면 1건, 최대는 2건
            (["xab", "aby"], ["ab", "ab", "xab", "aby"]),
        ]
        for lines, keys in cases:
            want = truth(lines, keys)
            for order in itertools.permutations(keys):
                self.assertEqual(placed(lines, list(order)), want, (lines, order))
        self.assertEqual([truth(lines, keys) for lines, keys in cases], [2, 1, 2, 2, 2, 2])


if __name__ == "__main__":
    unittest.main()
