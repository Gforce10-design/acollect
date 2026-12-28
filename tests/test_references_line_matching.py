"""참고문헌의 줄 맞추기를 무작위 항목과 정답으로 본다."""
from __future__ import annotations

import random
import time
import unittest
from unittest import mock

from acollect import verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20


def page(names):
    return ("<html><head><title>S</title></head><body><article><h1>S</h1><p>" + PROSE + "</p><h2>References</h2><ol>"
            + "".join(f"<li>{x}</li>" for x in names) + "</ol></article></body></html>").encode()


class EachItemNeedsItsOwnLine(unittest.TestCase):
    def test_items_that_differ_only_in_marks(self):
        for a, b in (("C++ in numerical modelling", "C in numerical modelling"), ("C# in practice 2020", "C in practice 2020"), ("Vitamin D & bone 2019", "Vitamin D bone 2019"),
                     ("Growth at 5% 2020", "Growth at 5 2020"), ("Kim A. 2020", "Kim A, 2020"), ("Re-form 2020", "Reform 2020")):
            for names in ([a, b], [b, a]):
                raw = page(names)
                self.assertEqual(verdict.kept_references("\n".join(names), names), [True, True])
                for left in names:
                    self.assertEqual(verdict.kept_references("- " + left, names), [x == left for x in names], (left, names))
                    self.assertEqual(verdict.classify(markdown=PROSE + "\n\n- " + left, raw_body=raw, content_type="text/html").reason, "missing_references")
                    with mock.patch("trafilatura.extract", return_value=PROSE + "\n\n- " + left):
                        doc = extractors.extract_trafilatura(raw, "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
                    self.assertEqual(sorted(x[2:] for x in md.splitlines() if x.startswith("- ")), sorted(names))

    def test_same_words_twice_need_two_lines(self):
        self.assertEqual(sum(verdict.kept_references("Kim 2020", ["Kim 2020", "Kim 2020"])), 1)
        self.assertEqual(verdict.kept_references("Kim 2020\n\n1. Kim 2020", ["Kim 2020", "Kim 2020"]), [True, True])

    def test_a_cut_or_longer_line_never_counts(self):
        for size in (39, 40, 41, 80, 120):
            item = "".join(chr(97 + (i * 7 + i // 26) % 26) for i in range(size))
            for cut in range(1, size + 1):
                self.assertEqual(verdict.kept_references("글\n" + item[:cut] + "\n글", [item]), [cut == size], (size, cut))
            self.assertEqual(verdict.kept_references(item + "z", [item]), [False], size)

    def test_random_look_alikes_against_the_answer_key(self):
        for seed in range(3000):
            r = random.Random(seed)
            authors = ["Kim J", "Kim J, Lee S", "Kim J, Lee S, Park H, Choi M, Jung K", "Müller Ä", "김철수, 이영희"]
            titles = ["C++ models", "C models", "A long study of folding in water at room temperature", "A long study of folding in water", "단백질 접힘 연구", "Growth & trade", "Growth trade"]
            names = list(dict.fromkeys(f"{r.choice(authors)}. {r.choice(titles)}. {r.choice(['Nature', 'Science', 'J Tests'])} {r.randint(2018, 2021)}" for _ in range(r.randint(2, 9))))
            left = [n for n in names if r.random() < 0.6]
            shown = [r.choice(("- %s", "%s", "3. %s", "[7] %s", "**%s**", "[%s](https://e.org/a_(b))", "| %s |")) % n for n in left]
            r.shuffle(shown)
            self.assertEqual(verdict.kept_references("앞 글\n\n" + "\n\n".join(shown) + "\n\n뒤 글", names), [n in left for n in names], (seed, names, shown))

    def test_many_look_alikes_are_quick(self):
        names = [f"Kim J, Lee S, Park H. A long study of folding in water. Part {i}. Nature 2020" for i in range(3000)]
        began = time.process_time()
        self.assertEqual(sum(verdict.kept_references("plain line\n" * 20000 + "\n".join(names[::2]), names)), 1500)
        self.assertLess(time.process_time() - began, 20)


if __name__ == "__main__":
    unittest.main()
