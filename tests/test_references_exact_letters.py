"""남은 항목의 뜻은 하나다: 글자가 그대로 있어야 남은 것이다."""
from __future__ import annotations

import random
import time
import unittest
from unittest import mock

from acollect import config, verdict
from acollect.adapters import extractors

PROSE = "Detailed experimental methodology and results. " * 20
TITLES = ("-RNA replication review", "+RNA replication review", "#MeToo and boards 2020", "[7] Kim and Lee Methods for Protein Folding in Temperate Waters", "1984. A study", "3) Idiots", "100 years of folding",
          "A* search in games 2019", "snake_case and __init__ in Python 2021", "C++ | C# models", "x < y > z bounds 2020", "`grep` and *nix tools", "Vitamin D & bone (2019)", "Re-form, 5% [in German]", "김철수, 이영희. 단백질 접힘 연구. 2021",
          "–––, 2011b, “Philosophy of Mind”", "Data. https://e.org/a_(b)_c?x=1&y=2", "~5 °C growth; doi:10.1/a_b_c", "Article", "MATH for all 2020", "2020")


def page(items):
    body = "".join(f"<li>{x}</li>" for x in items)
    return ("<html><head><title>S</title></head><body><article><h1>S</h1><p>" + PROSE + "</p><h2>References</h2><ol>" + body + "</ol></article></body></html>").encode()


def written(title):
    """추출기가 바르게 적은 글. 「__init__」과 「`grep`」을 그대로 적으면 서식으로 읽혀 기호가 사라진다."""
    return title.replace("__init__", "\\_\\_init\\_\\_").replace("`", "\\`")


def escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class OneMeaningOfKept(unittest.TestCase):
    def test_any_missing_character_means_not_kept(self):
        for title in TITLES:
            if not any(ch.isalpha() for ch in title) or title == "Article":
                continue
            for lead in ("", "- ", "12. "):
                self.assertEqual(verdict.kept_references("글\n\n" + lead + written(title) + "\n\n글", [title]), [True], title)
                for i, ch in enumerate(title):
                    if not ch.isspace():
                        self.assertEqual(verdict.kept_references("글\n\n" + lead + title[:i] + title[i + 1:] + "\n\n글", [title]), [False], (title, i, lead))

    def test_what_our_extractors_write_is_kept(self):
        for title in TITLES:
            raw = page([escape(title), "<i>Kim</i> J. <b>Other</b> work 2020"])
            for engine in ("extract_html_text", "extract_markdownify", "extract_trafilatura"):
                doc = getattr(extractors, engine)(raw, "https://e.org", "text/html")
                self.assertEqual(verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=raw, content_type="text/html").reason, "body_received", (engine, title))

    def test_a_number_and_buttons_on_their_own_lines_do_not_matter(self):
        item = "[1].\nRowan R. Structural insights. Chem Biol 2005.\nOpenUrlCrossRefPubMedWeb of Science"
        for md in ("Rowan R. Structural insights. Chem Biol 2005.", "[1]. Rowan R. Structural insights. Chem Biol 2005.\n\n[CrossRef](https://e.org)[PubMed](https://e.org)",
                   "Rowan R. *Structural insights*. **Chem Biol** 2005. OpenUrlCrossRefPubMedWeb of Science"):
            self.assertEqual(verdict.kept_references(md, [item]), [True], md)
        for md in ("Rowan R. Structural insights. Chem Biol 2005", "Rowan R. Structural insights.", "OpenUrlCrossRefPubMedWeb of Science", "[1]."):
            self.assertEqual(verdict.kept_references(md, [item]), [False], md)

    def test_a_leading_mark_or_a_cut_tail_is_a_loss(self):
        item = "[7] Kim and Lee Methods for Protein Folding in Temperate Waters"
        self.assertEqual(verdict.kept_references("RNA replication review", ["-RNA replication review"]), [False])
        self.assertEqual(verdict.kept_references("Kim and Lee Methods for Protein Folding", [item]), [False])
        raw = page(["-RNA replication review", item])
        with mock.patch("trafilatura.extract", return_value=PROSE + "\n\n- RNA replication review\n- Kim and Lee Methods for Protein Folding"):
            doc = extractors.extract_trafilatura(raw, "https://e.org", "text/html"); md = verdict.with_appendix(doc["markdown"], doc["appendix"])
        self.assertTrue(md.endswith("\n- -RNA replication review\n- " + item.replace("[", "\\[").replace("]", "\\]")), "빠진 항목은 원본 글자로 덧붙는다")  # 대괄호는 언제나 이스케이프한다
        self.assertIn(item, verdict.seen_text(md))

    def test_dart_screen_reader_is_off_by_default(self):
        self.assertNotIn("dart_viewer", config.load().fetch_engines)

    def test_crafted_repeats_do_not_hang(self):
        began = time.process_time()
        verdict.kept_references("\n".join(["ab"] * 3000), ["\n".join(["ab"] * 1500) + "\nx"] * 20)
        verdict.kept_references("\\*" * 150000 + "\n<https://e.org/\U000f0000>\nKim 2020", ["Kim 2020"])
        self.assertLess(time.process_time() - began, 20)

    def test_emphasis_may_cross_a_line(self):
        item = "Walker F., 1996, The Colour of\nRain and Thunder, Oxford."
        self.assertEqual(verdict.kept_references("- Walker F., 1996, *The Colour of\n  Rain and Thunder*, Oxford.", [item]), [True])

    def test_random_losses_against_the_answer_key(self):
        for seed in range(1500):
            r = random.Random(seed)
            names = [f"{r.choice(TITLES[:18])} / {chr(97 + i)}{seed % 7}" for i in range(r.randint(1, 8))]
            left, lines = [], []
            for name in names:
                kind = r.randrange(4)
                left.append(kind < 2)
                if kind < 2:
                    lines.append(r.choice(("- %s", "%s", "3. %s")) % written(name))
                elif kind == 2:
                    at = r.choice([i for i, ch in enumerate(name) if not ch.isspace()])
                    lines.append("- " + name[:at] + name[at + 1:])
            r.shuffle(lines)
            self.assertEqual(verdict.kept_references("앞 글\n\n" + "\n\n".join(lines), names), left, (seed, names, lines))


if __name__ == "__main__":
    unittest.main()
