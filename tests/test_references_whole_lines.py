"""참고문헌은 줄 단위로만 맞춘다."""
from __future__ import annotations

import itertools
import random
import unittest

from acollect import verdict


class LeadingMarksBelongToTheLine(unittest.TestCase):
    def test_signs_and_numbers_of_a_title_are_kept(self):
        for title, cut in (("+RNA replication review", "RNA replication review"), ("#MeToo and boards 2020", "MeToo and boards 2020"), ("100 years of folding", "years of folding"),
                           ("3 Idiots and markets", "Idiots and markets"), ("1984 revisited", "revisited"), ("C++ models", "C models"), ("5% rule 2020", "rule 2020")):
            self.assertEqual(verdict.kept_references(cut, [title]), [False], title)
            for line in (title, "- " + title, "+ " + title, "* " + title, "12. " + title, "3) " + title, "[7] " + title, "\\[7\\] " + title, "- [7](#c7) " + title, "- ↑ " + title,
                         "**" + title + "**", "> " + title, "## " + title, "| " + title + " |", "1. 2. " + title):
                self.assertEqual(verdict.kept_references("글\n" + line + "\n글", [title]), [True], (title, line))

    def test_a_source_number_may_go_only_when_it_stood_on_its_own_line(self):
        for item, ok in (("1. Kim 2020", False), ("[1] Kim 2020", False), ("12.\nKim 2020", True), ("[3]\nKim 2020", True), ("100 Kim 2020", False)):
            self.assertEqual(verdict.kept_references("- Kim 2020", [item]), [ok], item)
            self.assertEqual(verdict.kept_references("- " + " ".join(item.split()), [item]), [True], item)


class LineRuns(unittest.TestCase):
    def test_random_runs_against_every_possible_assignment(self):
        words = ["ab", "cd", "ef"]
        short = 0
        for seed in range(4000):
            r = random.Random(seed)
            names = ["\n".join(" ".join(r.choice(words) for _ in range(r.randint(1, 2))) for _ in range(r.randint(1, 3))) for _ in range(r.randint(1, 4))]
            lines = []
            for name in r.sample(names, r.randint(0, len(names))):
                parts = name.split("\n")
                if r.random() < 0.4 and len(parts) > 1:
                    at = r.randrange(len(parts) - 1)
                    parts[at:at + 2] = [parts[at] + " " + parts[at + 1]]
                lines += [r.choice(("%s", "- %s", "%s", "%s.")) % x for x in parts]
            flat = [x.removeprefix("- ").replace(" ", "") for x in lines]
            spots = []
            for name in names:
                parts, found = [x.replace(" ", "") for x in name.split("\n")], []
                for size in range(1, len(parts) + 1):
                    for cuts in itertools.combinations(range(1, len(parts)), size - 1):
                        ends = [0, *cuts, len(parts)]
                        want = ["".join(parts[a:b]) for a, b in zip(ends, ends[1:])]
                        found += [frozenset(range(i, i + size)) for i in range(len(flat) - size + 1) if flat[i:i + size] == want]
                spots.append(found)

            def best(n, taken):
                if n == len(names):
                    return 0
                return max([best(n + 1, taken), *(1 + best(n + 1, taken | s) for s in spots[n] if not s & taken)])
            got = verdict.kept_references("\n\n".join(lines), names)
            for n, ok in enumerate(got):
                self.assertFalse(ok and not spots[n], (seed, names, lines))
            most = best(0, frozenset())
            self.assertLessEqual(sum(got), most, (seed, names, lines))
            short += sum(got) < most
        self.assertEqual(short, 0, "가장 많이 놓는 방법을 찾는다")


if __name__ == "__main__":
    unittest.main()
