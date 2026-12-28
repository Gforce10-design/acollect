"""빠진 문단 수를 세는 길에 시간 한도가 없다. 한도는 일의 한도 하나다.

- 한도 바로 아래(쓴 일보다 하나 적은 한도)에서는 「미확인」, 꼭 그만큼이면 수.
- 시계를 느리게, 빠르게 바꿔도 답이 같다. 세는 길은 시계를 아예 부르지 않는다.
- 모든 반복이 같은 셈에 든다: 입력이 커지는 방향마다 쓴 일이 늘고, 코드의 반복문마다 일을 적는 줄이 있다.
- 수가 나가는 길은 하나이고, 그 끝에서 한도를 다시 본다.
"""
from __future__ import annotations

import ast
import inspect
import itertools
import os
import random
import subprocess
import sys
import textwrap
import time
import unittest
from unittest import mock

from acollect import verdict
from test_body_and_appendix import paras, tags
from test_one_final_comparison import ARTICLE, page, through_core
from test_most_places import NOTICE, AgainstTheTruth, truth

BIG = 10 ** 12
UNKNOWN = {"counted": False, "scope": None, "paragraphs": None, "not_in_text": None}
COUNTED = ("_place_counted", "_place_all", "_place_group", "_spots_of")  # 수를 구하는 함수들. 여기의 반복은 모두 일을 적는다
PATH = ("place_paragraphs", "missing_paragraphs", "paragraph_check", "paragraph_words", "status_line") + COUNTED  # 문단 수가 지나는 길 전부
KNOT = ["".join("abc"[i % 3] for i in range(15))], ["ab", "bc", "ca"] * 3  # 세 글이 서로 겹치고 저마다 건수가 모자란다: 갈래가 많이 갈라진다
HARD = ["".join("abc"[i % 3] + "ab"[i % 2] for i in range(900))], ["aab", "abb", "bca", "cab", "bab", "aba", "ba", "ab", "zzz"] * 4


def used(lines, keys, raw=False) -> int:
    """한도가 없다시피 할 때 이 입력이 쓰는 일."""
    found, done = verdict._place_counted(lines, keys, BIG, raw)
    assert found is not None
    return done


def cases():
    rng = random.Random(57)
    maker = AgainstTheTruth()
    for _ in range(300):
        yield maker.case(rng)
    yield KNOT
    yield ["abab"], ["abab", "ab", "ab", "ab", "zz"]
    yield ["a" * 5000], ["aa", "zz"]
    yield ["ab" * 300], ["abab", "baba", "ab" * 5] * 3 + ["zz"]
    yield [], []
    yield ["", "  "], ["abc", ""]


class JustUnderAndJustOver(unittest.TestCase):
    def test_the_exact_work_gives_the_number_and_one_less_gives_none(self) -> None:
        """쓴 일과 꼭 같은 한도에서는 수(참값), 하나 적은 한도에서는 None. 어림수는 어디에도 없다."""
        for n, (lines, keys) in enumerate(cases()):
            keys = [verdict._letters(k) for k in keys]
            need = used(lines, keys)
            full = verdict.place_paragraphs(lines, keys, work=BIG)
            self.assertEqual(verdict.place_paragraphs(lines, keys, work=need), full, (n, lines, keys))
            self.assertIsNone(verdict.place_paragraphs(lines, keys, work=need - 1), (n, lines, keys))
            self.assertEqual(verdict._place_counted(lines, keys, need, False), (full, need))
            if len(keys) <= 8 and sum(map(len, lines)) <= 40:
                self.assertEqual(sum(full), truth(lines, keys), (n, lines, keys))

    def test_every_limit_below_the_work_gives_none(self) -> None:
        """한도를 0부터 쓴 일까지 하나씩 올린다: 쓴 일에 닿기 전에는 언제나 None이고 닿으면 수다. 중간에 수가 새는 한도가 없다."""
        for lines, keys in (KNOT, (["abab"], ["abab", "ab", "ab", "ab", "zz"]), (["ab", "cd"], ["bc", "ab", "cd"])):
            need = used(lines, keys)
            answers = [verdict.place_paragraphs(lines, keys, work=limit) for limit in range(need + 3)]
            self.assertEqual([a is None for a in answers], [True] * need + [False] * 3, (lines, keys, need))
            self.assertEqual(answers[need], answers[need + 2])

    def test_the_default_limit_is_the_one_constant(self) -> None:
        keys = [verdict._letters(k) for k in KNOT[1]]
        need = used(KNOT[0], keys)
        with mock.patch.object(verdict, "PLACE_WORK", need):
            self.assertIsNotNone(verdict.place_paragraphs(KNOT[0], keys))
        with mock.patch.object(verdict, "PLACE_WORK", need - 1):
            self.assertIsNone(verdict.place_paragraphs(KNOT[0], keys))
        self.assertIsNone(verdict.place_paragraphs(*HARD))  # 갈래가 한도를 넘는 글: 수가 없다
        self.assertGreater(verdict._place_counted(*HARD, verdict.PLACE_WORK, False)[1], verdict.PLACE_WORK)
        for name in ("PLACE_SECONDS", "PLACE_STATES", "PLACE_SPOTS"):  # 시간·갈래·자리 수로 정하는 한도는 없다
            self.assertFalse(hasattr(verdict, name), name)

    def test_unknown_is_the_same_in_all_three_places(self) -> None:
        """수집 진입점에서: 한도 하나 아래면 사람이 읽는 줄, 기계용 칸, 저장 기록이 모두 「문단 누락 수 미확인」이고, 꼭 그만큼이면 셋 모두 같은 수다."""
        part = NOTICE[NOTICE.index("and its"):]
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<p>{NOTICE}</p><p>{part}</p>" + tags(paras(3, "the middle")) + f"<aside><p>{NOTICE}</p></aside>" + tags(paras(2, "the end")))
        seen = []
        real = verdict._place_counted
        with mock.patch.object(verdict, "_place_counted", side_effect=lambda *a: seen.append(real(*a)) or seen[-1]):
            out, meta = through_core(page(html))
        self.assertEqual(len(seen), 1)  # 문단 수는 한 번만 구한다
        need = seen[0][1]
        number = {"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 11, "not_in_text": 1}
        self.assertEqual((out["paragraph_check"], meta["paragraph_check"]), (number, number))
        for n, (limit, want) in enumerate(((need, number), (need - 1, UNKNOWN), (0, UNKNOWN))):
            with mock.patch.object(verdict, "PLACE_WORK", limit):
                out, meta = through_core(page(html))  # 같은 화면이다. 쓰는 일도 같다
            self.assertEqual((out["paragraph_check"], meta["paragraph_check"]), (want, want), limit)
            line = f"{verdict.STATUS_SAME} · {verdict.NOT_COUNTED}" if want is UNKNOWN else f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 11개 중 1개가 내보낸 글에 없음"
            self.assertEqual((out["status_line"], meta["status_line"]), (line, line), limit)
            self.assertEqual(out["result_status"], verdict.STATUS_SAME)  # 상태 값은 문단 세기와 따로다


class NoClock(unittest.TestCase):
    CLOCKS = ("monotonic", "perf_counter", "time", "process_time", "monotonic_ns", "perf_counter_ns", "time_ns", "sleep")

    def test_the_counting_never_looks_at_a_clock(self) -> None:
        """세는 길에서 시계를 부르면 떨어지게 해 두고 센다. 답과 쓴 일이 그대로다."""
        md = "\n\n".join(["The harbour wall was inspected on Monday and found to be sound."] * 3 + [NOTICE])
        paragraphs = [NOTICE, NOTICE[NOTICE.index("and its"):], "Something that is not in the text at all, in any way."]
        want = [(verdict.place_paragraphs(lines, keys, work=BIG), used(lines, keys)) for lines, keys in cases()]
        gone, check = verdict.missing_paragraphs(md, paragraphs), verdict.paragraph_check(md, paragraphs, paragraphs)

        def no(*a, **kw):
            raise AssertionError("문단을 세는 길이 시계를 불렀다")
        with mock.patch.multiple(verdict.time, **{name: mock.DEFAULT for name in self.CLOCKS}) as clocks:
            for clock in clocks.values():
                clock.side_effect = no
            self.assertEqual([(verdict.place_paragraphs(lines, keys, work=BIG), used(lines, keys)) for lines, keys in cases()], want)
            self.assertEqual(verdict.missing_paragraphs(md + "\n\nOne more line.", paragraphs), gone)
            self.assertEqual(verdict.paragraph_check(md + "\n\nOne more line.", paragraphs, paragraphs), check)
            self.assertIsNone(verdict.place_paragraphs(*HARD))
            self.assertEqual(verdict.status_line(verdict.STATUS_SAME, check), f"{verdict.SAME_WITHIN_TEXT} · 본문 구역 문단 3개 중 2개가 내보낸 글에 없음")
        self.assertEqual(check, {"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 3, "not_in_text": 2})  # 안내문과 그 뒷부분은 한 자리를 나눠 쓸 수 없다

    def test_a_slow_clock_and_a_fast_clock_give_the_same_answer(self) -> None:
        """같은 화면을 멈춘 시계, 부를 때마다 한 시간씩 가는 시계, 거꾸로 가는 시계로 수집 진입점까지 돌린다. 문단 수의 세 곳이 모두 같다."""
        part = NOTICE[NOTICE.index("and its"):]
        html = ARTICLE.format(tags(paras(3, "the story")) + f"<p>{NOTICE}</p><p>{part}</p>" + f"<aside><p>{NOTICE}</p></aside>" + tags(paras(2, "the end")))
        answers = []
        for n, step in enumerate((0.0, 1e-9, 3600.0, -3600.0)):
            ticks = itertools.count()
            with mock.patch.object(verdict.time, "monotonic", side_effect=lambda: 1e6 + step * next(ticks)):
                out, meta = through_core(page(html.replace("the story", f"story {n}")))
            self.assertEqual((meta["paragraph_check"], meta["status_line"].split(" · ")[1]), (out["paragraph_check"], out["status_line"].split(" · ")[1]))
            answers.append((out["paragraph_check"], out["status_line"].split(" · ")[1]))
        self.assertEqual(answers, [({"counted": True, "scope": verdict.SCOPE_BODY, "paragraphs": 8, "not_in_text": 1}, "본문 구역 문단 8개 중 1개가 내보낸 글에 없음")] * 4)

    def test_no_word_of_time_is_left_on_the_path(self) -> None:
        """문단 수가 지나는 함수들의 코드에 시계, 기한, 초가 없다. 인자에도 없다."""
        for name in PATH:
            source = inspect.getsource(getattr(verdict, name))
            tree = ast.parse(textwrap.dedent(source))
            names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
            names |= {arg.arg for node in ast.walk(tree) if isinstance(node, ast.arguments) for arg in node.args + node.kwonlyargs}
            self.assertFalse(names & {"time", "until", "monotonic", "perf_counter", "deadline", "late", "PLACE_SECONDS", "GAP_SECONDS", "JOIN_SECONDS", "sleep", "datetime"}, name)
            for word in ("기한", "시간 한도", "초를", "초 안", "seconds", "deadline"):
                self.assertNotIn(word, source.replace("시간 한도가 없다", ""), (name, word))
        self.assertEqual(list(inspect.signature(verdict.place_paragraphs).parameters), ["lines", "keys", "work", "raw"])
        self.assertEqual(list(inspect.signature(verdict._place_counted).parameters), ["lines", "keys", "limit", "raw"])

    def test_the_same_work_under_another_hash_seed(self) -> None:
        """같은 입력은 파이썬을 새로 띄워도, 해시 씨앗이 달라도 같은 일을 쓰고 같은 답을 낸다(사전·집합의 순서에 기대지 않는다)."""
        code = ("import sys, random; sys.path.insert(0, '.'); from acollect import verdict; from test_most_places import AgainstTheTruth\n"
                "rng, m, out = random.Random(575), AgainstTheTruth(), []\n"
                "for _ in range(400):\n"
                "    lines, keys = m.case(rng)\n"
                "    found, done = verdict._place_counted(lines, keys, 10 ** 12, True)\n"
                "    out.append((found, done, verdict.place_paragraphs(lines, keys, work=done // 2, raw=True)))\n"
                "print(__import__('hashlib').sha256(repr(out).encode()).hexdigest())")
        got = set()
        for seed in ("0", "1", "57", "random"):
            env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=os.pathsep.join(p for p in sys.path if p), PYTHONDONTWRITEBYTECODE="1")
            got.add(subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, env=env, check=True, cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip())
        self.assertEqual(len(got), 1, got)
        self.assertEqual(len(got.pop()), 64)


class EveryLoopCounts(unittest.TestCase):
    def loops(self):
        """세는 함수들 안의 모든 반복: (함수, 종류, 도는 대상의 글, 몸통 첫 줄이 일을 적는가)."""
        out = []
        for name in COUNTED:
            tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(verdict, name))))
            for node in ast.walk(tree):
                if isinstance(node, (ast.For, ast.While)):
                    first = node.body[0]
                    pays = (isinstance(first, ast.Expr) and isinstance(first.value, ast.Call) and isinstance(first.value.func, ast.Attribute)
                            and isinstance(first.value.func.value, ast.Name) and first.value.func.value.id == "work" and first.value.func.attr in ("spend", "scan"))
                    out.append((name, "반복문", ast.unparse(node.iter if isinstance(node, ast.For) else node.test), pays))
                elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    out.append((name, "한 줄 반복", " / ".join(ast.unparse(g.iter) for g in node.generators), False))
        return out

    def test_every_loop_writes_its_work_first(self) -> None:
        """반복문은 몸통의 첫 줄에서 일을 적는다. 그렇지 않은 반복은 아래에 하나하나 적어 둔 것뿐이고, 모두 바로 앞에서 도는 횟수만큼 미리 적는다.
        새 반복을 더하고 일을 적지 않으면 이 시험이 떨어진다."""
        loops = self.loops()
        paid_before = {  # 도는 대상 -> 그 반복 앞에서 미리 적는 일(코드에 이 글자가 있어야 한다)
            ("_place_all", "반복문", "kinds[key][:got[n]]"): "work.spend(1 + got[n])",
            ("_place_group", "반복문", "starts[at]"): "work.spend(1 + len(starts[at]) * wide)",
            ("_place_group", "반복문", "moves"): "work.spend(1 + len(starts[at]) * wide)",
            ("_place_all", "한 줄 반복", "names"): "work.spend(2 * len(kinds))",
            ("_place_all", "한 줄 반복", "pack"): "work.spend(1 + len(pack))",
            ("_place_group", "한 줄 반복", "pack"): "work.spend(3 * len(pack))",
            ("_place_group", "한 줄 반복", "members"): "work.spend(3 * len(pack))",
            ("_place_group", "한 줄 반복", "enumerate((n for n in members if tight[n]))"): "work.spend(3 * len(pack))",
            ("_place_group", "한 줄 반복", "starts[at]"): "work.spend(1 + 4 * len(starts[at]))",
            ("_place_group", "한 줄 반복", "free_ones[1:]"): "work.spend(1 + 4 * len(starts[at]))",
            ("_place_group", "한 줄 반복", "range(len(order) + 1)"): "work.spend(len(order) + 1)",
            ("_place_group", "한 줄 반복", "zip(better, used)"): "work.spend(wide)",
            ("_place_group", "한 줄 반복", "kv[0]"): "work.spend(1 + len(table[-1]) * wide)",
        }
        unpaid = {loop[:3] for loop in loops if not loop[3]}
        self.assertEqual(unpaid, set(paid_before))
        for (name, _, _), line in paid_before.items():
            self.assertIn(line, inspect.getsource(getattr(verdict, name)), (name, line))
        self.assertGreaterEqual(sum(loop[3] for loop in loops), 14)
        whole = "".join(inspect.getsource(getattr(verdict, name)) for name in COUNTED)
        for call in (".sort()", "sorted(", "max(", ".find(", ".startswith(", ".join(", "_letters("):  # 글자나 목록을 통째로 훑는 내장 연산
            self.assertIn(call, whole)
        self.assertEqual(whole.count(".find("), 1)  # 찾기는 끊어서 한 곳에서만 한다
        self.assertIn("whole.find(head, at, end + len(head) - 1)", whole)
        self.assertNotIn("PLACE_WORK", "".join(inspect.getsource(getattr(verdict, name)) for name in COUNTED))  # 세는 함수들은 받은 한도만 본다

    def test_the_whole_passes_are_paid_just_before_they_run(self) -> None:
        """글이나 목록을 통째로 훑는 내장 연산 넷(잇기, 자리 정렬, 시작 정렬, 상태 정렬)은 바로 윗줄에서 그 크기만큼 일을 적는다."""
        whole = "".join(inspect.getsource(getattr(verdict, name)) for name in COUNTED)
        for paid, then in (("work.scan(size + len(parts))", 'whole = "".join(parts)'), ("work.spend(len(spots) + len(names))", "spots.sort()"),
                           ("work.spend(len(starts))", "order = sorted(starts)"), ("work.spend(len(here) * wide)", "kept: list = []")):
            lines = [line.strip() for line in whole.splitlines()]
            self.assertEqual(lines[lines.index(then) - 1], paid, then)
            self.assertEqual((lines.count(then), lines.count(paid)), (1, 1), then)

    def test_the_work_of_small_inputs_is_exactly_this(self) -> None:
        """작은 입력이 쓰는 일을 숫자로 못박아 둔다. 일을 적는 줄을 하나라도 빼거나 더하면 이 숫자가 달라진다(셈이 바뀌면 한도의 뜻도 바뀌므로 알고 바꿔야 한다)."""
        pinned = [
            (KNOT, False, 14822), ((["abab"], ["abab", "ab", "ab", "ab", "zz"]), False, 93), ((["ab", "cd"], ["bc", "ab", "cd"]), False, 101), (([], []), False, 1),
            ((["a" * 5000], ["aa", "zz"]), False, 35023), ((["ab" * 3000], ["abab", "baba", "ab" * 5] * 3 + ["zz"]), False, 277718),
            ((["The harbour wall. ", " It was sound."], ["It was sound.", "The harbour wall.", "Not there."]), True, 43),
        ]
        self.assertEqual([used(lines, keys, raw) for (lines, keys), raw, _ in pinned], [want for _, _, want in pinned])
        # 자리는 많지만 위 한계(원본의 건수와 놓을 곳의 수 가운데 작은 쪽)에 닿아 갈래를 다 따지기 전에 끝난다
        self.assertEqual(verdict.place_paragraphs(["ab" * 3000], ["abab", "baba", "ab" * 5] * 3 + ["zz"]), [True] * 9 + [False])

    def test_more_input_is_more_work_in_every_direction(self) -> None:
        """입력을 한 방향으로만 키우면 쓴 일이 반드시 는다: 줄 수, 줄의 길이, 문단 수, 문단의 길이, 후보 자리 수, 얽힌 묶음 수, 갈래 수."""
        def grows(make, sizes=(1, 2, 4, 8, 16, 32)):
            got = [used(*make(n)) for n in sizes]
            self.assertEqual(got, sorted(set(got)), got)
            return got
        grows(lambda n: (["zz"] * n, ["abc"]))  # 줄 수(문단은 없는 글)
        grows(lambda n: (["z" * (4000 * n)], ["abc"]))  # 줄의 길이: 찾기가 훑는 글자
        grows(lambda n: (["zz"], ["abc%d" % i for i in range(n)]))  # 문단의 가짓수
        grows(lambda n: (["zz"], ["abc"] * n))  # 같은 문단의 건수
        grows(lambda n: (["zz"], ["a" * (3000 * n)]))  # 문단의 길이
        grows(lambda n: (["abc."] * n, ["abc."]))  # 후보 자리 수(얽히지 않음)
        grows(lambda n: (["ab" * n], ["abab", "ab", "ab"]))  # 얽힌 자리 수
        grows(lambda n: (["abab."] * n, ["abab", "ab", "ab"] * n))  # 얽힌 묶음 수
        grows(lambda n: (["".join("abc"[i % 3] for i in range(6 * n))], ["ab", "bc", "ca"] * n), sizes=(1, 2, 3, 4, 5, 6))  # 갈래 수
        heads = grows(lambda n: (["abcdefgh" * 40 * n], ["abcdefgh" + "x" * 200]))  # 앞머리만 맞는 곳마다 문단 전체를 견준다
        self.assertGreater(heads[-1], 2 * ((32 * 320 - 208) // 8 + 1))  # 문단이 들어갈 수 있는 곳 가운데 앞머리가 맞은 곳마다 둘(걸음 하나, 견주기 하나) 이상

    def test_the_long_search_is_cut_into_counted_pieces(self) -> None:
        """찾기는 글 전체에 한 번에 걸지 않는다: 내장 찾기를 부를 때마다 훑을 수 있는 글자가 _SCAN + _HEAD를 넘지 않고, 부르기 전에 일이 적혀 있다."""
        calls = []

        class Text(str):
            def find(self, sub, start=0, end=None):
                calls.append((len(sub), end - start, work.done))
                return str.find(self, sub, start, end)

            def startswith(self, prefix, start=0):
                calls.append((0, len(prefix), work.done))
                return str.startswith(self, prefix, start)
        work = verdict._Work(BIG)
        whole = Text("abc" * 4000 + "needle and thread" + "abc" * 4000)
        self.assertEqual(list(verdict._spots_of(whole, "needleandthread", work)), [])
        self.assertEqual(list(verdict._spots_of(whole, "needle and thread", work)), [12000])
        self.assertEqual(list(verdict._spots_of(Text("aaaa"), "aa", work)), [0, 1, 2])
        self.assertEqual(list(verdict._spots_of(Text("ab"), "abc", work)), [])
        self.assertGreater(len(calls), 40)
        done = 0
        for head, span, at in calls:
            self.assertLessEqual(head, verdict._HEAD)
            if head:
                self.assertLessEqual(span, verdict._SCAN + verdict._HEAD)
            self.assertGreater(at, done)  # 부르기 전에 일이 늘어 있다
            done = at
        with self.assertRaises(verdict._TooMuchWork):
            list(verdict._spots_of("abc" * 100_000, "zzz", verdict._Work(100)))


class OneWayOut(unittest.TestCase):
    def test_the_number_leaves_by_one_line_that_checks_the_limit_again(self) -> None:
        """배정이 밖으로 나가는 곳은 _place_counted의 마지막 줄 하나이고, 그 줄은 「쓴 일이 한도 이하」를 다시 본다. 한도를 넘어 그만둔 길은 None만 낸다."""
        tree = ast.parse(textwrap.dedent(inspect.getsource(verdict._place_counted)))
        returns = [ast.unparse(node.value) for node in ast.walk(tree) if isinstance(node, ast.Return)]
        self.assertEqual(sorted(returns), ["(None, work.done)", "(found if work.done <= work.limit else None, work.done)"])
        self.assertEqual(inspect.getsource(verdict.place_paragraphs).count("_place_counted("), 1)
        self.assertEqual(inspect.getsource(verdict.missing_paragraphs).count("place_paragraphs("), 1)
        self.assertEqual(inspect.getsource(verdict.paragraph_check).count("missing_paragraphs("), 1)
        self.assertEqual(inspect.getsource(verdict).count("_place_all("), 2)  # 정의와 부르는 곳 하나
        self.assertEqual(inspect.getsource(verdict).count("_place_counted("), 2)

    def test_a_meter_that_is_over_cannot_give_a_number(self) -> None:
        """세는 함수가 한도를 넘고도 끝까지 가더라도(일을 적는 쪽이 멈추지 못했더라도) 마지막 줄이 막는다."""
        class Loose(verdict._Work):
            __slots__ = ()

            def spend(self, steps: int = 1) -> None:
                self.done += steps  # 넘어도 멈추지 않는 고장 난 계기
        with mock.patch.object(verdict, "_Work", Loose):
            self.assertEqual(verdict._place_counted(["ab"], ["ab"], 10 ** 6, False)[0], [True])
            found, done = verdict._place_counted(["ab"], ["ab"], 3, False)
        self.assertIsNone(found)
        self.assertGreater(done, 3)

    def test_the_meter(self) -> None:
        work = verdict._Work(5)
        work.spend(5)
        with self.assertRaises(verdict._TooMuchWork):
            work.spend()
        work = verdict._Work(10)
        work.scan(verdict._SCAN * 3 + 1)
        self.assertEqual(work.done, 4)
        work.scan(0)
        self.assertEqual(work.done, 5)

    def test_other_failures_are_not_turned_into_a_number(self) -> None:
        """세는 도중의 다른 고장(예: 바깥에서 끊음)은 수가 되지 않는다: 그대로 밖으로 나가고, 결과 칸은 만들어지지 않는다."""
        with mock.patch.object(verdict, "_place_all", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                verdict.paragraph_check("Some text that is long enough to be a paragraph here.", [], ["Some text that is long enough to be a paragraph here."])


class TheStoredRuns(unittest.TestCase):
    def test_a_very_long_screen_is_inside_the_limit(self) -> None:
        keys = ["Line %d of a very long page that goes on and on, as such pages do." % i for i in range(4000)]
        found, done = verdict._place_counted(keys[:3990], keys, verdict.PLACE_WORK, True)
        self.assertEqual((sum(found), done), (3990, used(keys[:3990], keys, True)))
        self.assertLess(done, verdict.PLACE_WORK)
        began = time.perf_counter()  # 관측만 한다. 판정에 쓰이지 않는다
        self.assertIsNone(verdict.place_paragraphs(*HARD))
        self.assertLess(time.perf_counter() - began, 60.0)


if __name__ == "__main__":
    unittest.main()
