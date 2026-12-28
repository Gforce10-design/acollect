"""도구가 원문대로 덧붙인 항목은 어떤 모양이든 남은 것으로 센다."""
from __future__ import annotations

import random
import unittest
from unittest import mock

from acollect import verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20
BITS = ("Kim", "RNA", "Nature", "-RNA", "+x", "#Me", "1. A", "[2] B", "- c", "* d", "*e* f", "_g_", "`h`", "i|j", "| k", "[l](m)", "\\*n", "<https://e.org/a_b>", "2020", "3)", "C++", "김", "가 나", "x\u00ady", "~5 °C", "!", "**", "> q", "^r")
MARKS = ("12", "[3]", "7.", "Article", "Google Scholar", "PubMed/NCBI", "CrossRef PubMed")


class WhatWeAddCounts(unittest.TestCase):
    def test_a_button_line_may_stand_anywhere(self):
        for item in ("Kim 2020\n12\nNature", "Kim 2020\nGoogle Scholar\nNature", "[1]\nKim 2020\nCrossRef\n4\nNature\nPubMed"):
            for md in ("Kim 2020 Nature", "Kim 2020\n\nNature", "- " + " ".join(item.split()), item.replace("\n", "\n\n")):
                self.assertEqual(verdict.kept_references(md, [item]), [True], (md, item))
            for md in ("Kim 2020", "Nature", "Kim 2020 Natur"):
                self.assertEqual(verdict.kept_references(md, [item]), [False], (md, item))

    def test_every_added_item_counts(self):
        """무작위 항목을 하나도 남기지 않은 글에, 도구가 스스로 덧붙인 뒤 판정까지 간다."""
        for seed in range(4000):
            r = random.Random(seed)
            items = []
            for _ in range(r.randint(1, 6)):
                rows = [" ".join(r.choice(BITS) for _ in range(r.randint(1, 3))) if r.random() < 0.7 else r.choice(MARKS) for _ in range(r.randint(1, 5))]
                items.append("\n".join(rows))
            items = [x for x in dict.fromkeys(items) if any(ch.isalpha() for row in x.splitlines() if verdict.is_item_line(row) for ch in row)]
            if not items:
                continue
            with mock.patch("trafilatura.extract", return_value=PROSE), mock.patch.object(extractors, "_listed_references", return_value=items):
                doc = extractors.extract_trafilatura(b"<html><title>S</title></html>", "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
            self.assertEqual(verdict.kept_references(md, items), [True] * len(items), (seed, items, md[len(PROSE):]))


if __name__ == "__main__":
    unittest.main()
