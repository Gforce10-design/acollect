"""같은 줄을 두고 다투는 항목들을 가장 많이 놓는 방법으로 맞춘다."""
from __future__ import annotations

import itertools
import random
import unittest

from acollect import verdict


class NobodyTakesTheOnlyLineOfAnother(unittest.TestCase):
    def test_items_that_share_a_line(self):
        for first in ("Kim\nGoogle Scholar\nTrial 2020", "Kim\nTrial 2020"):
            for names in ([first, "Kim Trial 2020"], ["Kim Trial 2020", first]):
                for md in ("Kim\n\nTrial 2020\n\nKim Trial 2020", "Kim Trial 2020\n\nKim\n\nTrial 2020"):
                    self.assertEqual(verdict.kept_references(md, names), [True, True], (md, names))
                self.assertEqual(sum(verdict.kept_references("Kim Trial 2020", names)), 1)
                self.assertEqual(verdict.kept_references("Kim\n\nTrial 2020", names), [x == first for x in names])

    def test_as_many_as_any_assignment_can_place(self):
        for seed in range(5000):
            r = random.Random(seed)
            words = ["ab", "cd", "ef"][:r.choice((2, 3))]
            names = ["\n".join(" ".join(r.choice(words) for _ in range(r.randint(1, 2))) if r.random() < 0.85 else "Article" for _ in range(r.randint(1, 3)))
                     for _ in range(r.randint(1, 6))]
            names = [x for x in names if set(x.split("\n")) != {"Article"}]
            real = [[row for row in x.split("\n") if row != "Article"] for x in names]
            lines = []
            for rows in r.sample(real, r.randint(0, len(real))):
                rows = list(rows)
                if r.random() < 0.5 and len(rows) > 1:
                    at = r.randrange(len(rows) - 1)
                    rows[at:at + 2] = [rows[at] + " " + rows[at + 1]]
                lines += rows
            flat, spots = [x.replace(" ", "") for x in lines], []
            for rows in real:
                keys, found = [x.replace(" ", "") for x in rows], set()
                for size in range(1, len(keys) + 1):
                    for cuts in itertools.combinations(range(1, len(keys)), size - 1):
                        ends = [0, *cuts, len(keys)]
                        want = ["".join(keys[a:b]) for a, b in zip(ends, ends[1:])]
                        found |= {(i, i + size) for i in range(len(flat) - size + 1) if flat[i:i + size] == want}
                spots.append(found)
            memo: dict[tuple[int, int], int] = {}

            def best(at, mask):
                if at >= len(flat):
                    return 0
                if (at, mask) not in memo:
                    memo[at, mask] = max([best(at + 1, mask), *(1 + best(b, mask | 1 << n) for n, found in enumerate(spots) if not mask >> n & 1 for a, b in found if a == at)])
                return memo[at, mask]
            got = verdict.kept_references("\n\n".join(lines), names)
            self.assertTrue(all(spots[n] for n, ok in enumerate(got) if ok), (seed, names, lines))
            self.assertEqual(sum(got), best(0, 0), (seed, names, lines))

    def test_many_tangled_items_are_still_never_over_counted(self):
        for size in (13, 40):
            names = ["ab\ncd"] * size + ["ab cd"] * size
            for shown in (0, 1, size, 2 * size):
                self.assertEqual(sum(verdict.kept_references("\n\n".join(["ab cd"] * shown), names)), shown)


if __name__ == "__main__":
    unittest.main()
