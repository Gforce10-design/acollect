"""로그인 벽을 보인 바로 그 쪽의 첫 문장만 낸다. 문장 끝을 가리는 이웃 경우."""
from __future__ import annotations

import itertools
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from acollect import adapters, config, core, mcp_server, netguard, verdict
from acollect.adapters import extractors

WALL = ("<html><head><title>Wall title</title></head><body><h1>Wall title</h1><p>Wall lead sentence is here. Wall second one.</p>"
        "<p><strong>This is a premium only article. Please sign in to continue.</strong></p>"
        "<form><input type='password' name='pw'></form></body></html>")
PARTIAL = "<html><head><title>Teaser title</title></head><body><p>Teaser body from another engine.</p><p>More teaser.</p></body></html>"
DOWN = "<html><head><title>Down title</title></head><body><p>" + "The service is down for maintenance now. " * 60 + "</p></body></html>"
FORBID = "<html><head><title>Forbidden title</title></head><body><p>Forbidden.</p></body></html>"
PAGES = {"일부": (200, PARTIAL), "장애": (503, DOWN), "벽": (200, WALL), "금지": (403, FORBID)}


class SeparatePreviews(unittest.TestCase):
    def read(self, kinds, store_root=None):
        names = [f"_t_{i}" for i in range(len(kinds))]
        made = {}
        for name, kind in zip(names, kinds):
            status, body = PAGES[kind]
            made[name] = adapters.FetchResult(url="https://e.org/1", final_url="https://e.org/1", status=status,
                                              content_type="text/html; charset=utf-8", body=body.encode(), engine=name)
        cfg = replace(config.load(), fetch_engines=tuple(names), extract_engines=("html_text",))
        with mock.patch.object(netguard, "check_and_pin_url", return_value=None), \
             mock.patch.object(core, "_fetch_one", side_effect=lambda *a, **k: next(made[x] for x in (*a, *k.values()) if isinstance(x, str) and x in made)):
            return mcp_server.call("read_page", {"url": "https://e.org/1"}, cfg, use_store=False)

    def test_every_order_keeps_each_preview_with_its_own_page(self):
        for size in (1, 2, 3):
            for kinds in itertools.permutations(PAGES, size):
                out = self.read(kinds)
                if out.get("error") != "login_wall":
                    self.assertNotIn("wall_preview", out, kinds)
                    continue
                with self.subTest(kinds):
                    wall = out["wall_preview"]
                    self.assertEqual((wall["title"], wall["first_sentence"]), ("Wall title", "Wall lead sentence is here."))
                    self.assertEqual(wall["engine"], f"_t_{kinds.index('벽')}")
                    self.assertEqual("partial_preview" in out, "일부" in kinds[:kinds.index("벽")])
                    if "partial_preview" in out:
                        self.assertEqual(out["partial_preview"]["title"], "Teaser title")
                        self.assertNotIn("Wall", out["partial_preview"]["markdown"])
                    self.assertEqual((out["ok"], out["result_status"]), (False, verdict.STATUS_BLOCKED))
        self.assertEqual(self.read(("일부", "벽"))["error"], "login_wall", "이 조합은 반드시 벽으로 끝난다")

    def test_sentence_ends_before_a_lower_case_product_name(self):
        for text, want in {
            "Apple shipped a phone. iPhone sales rose.": "Apple shipped a phone.",
            "Shares fell today. adidas said so.": "Shares fell today.",
            "Acme Inc. reported data. Next.": "Acme Inc. reported data.",
            "It was sold to Acme Inc. iPhone sales rose.": "It was sold to Acme Inc.",
            "It was sold to Acme Inc. The next one.": "It was sold to Acme Inc.",
            "Kim et al. found it. Next.": "Kim et al. found it.",
        }.items():
            self.assertEqual(core._first_sentence(text), want)


class ReferenceHeadings(unittest.TestCase):
    BODY = "<p>" + "Detailed experimental methodology and results for protein folding. " * 20 + "</p>"

    def judge(self, tail):
        raw = ("<html><head><title>S</title></head><body><article><h1>S</h1>" + self.BODY + tail + "</article></body></html>").encode()
        doc = extractors.extract_html_text(raw, "https://e.org/p", "text/html")
        return verdict.classify(markdown=doc["markdown"], raw_body=raw, http_status=200)

    def test_empty_reference_section_is_partial_at_every_level_and_shape(self):
        for level in range(1, 7):
            for inner in ("References", " references ", "<span>References</span>", "8. References", "VI. Bibliography", "참고 문헌", "참고문헌:", "<a id=x></a>References&nbsp;"):
                for after in ("", "<ol></ol>", "<ol><li>[1]</li></ol>"):
                    got = self.judge(f"<h{level} class='t'>{inner}</h{level}>{after}")
                    self.assertEqual((got.status, got.reason), (verdict.STATUS_PARTIAL, "missing_references"), (level, inner, after))

    def test_filled_section_and_other_headings_are_complete(self):
        self.assertEqual(self.judge("<h5>References</h5><ol><li>Kim 2020 Nature</li></ol>").status, verdict.STATUS_RECEIVED)
        for other in ("Preferences", "References to other teams", "참고문헌 쓰는 법", "Cross references"):
            self.assertEqual(self.judge(f"<h5>{other}</h5><p>글</p>").status, verdict.STATUS_RECEIVED, other)

    def test_extractor_uses_the_same_heading_rule(self):
        for inner in ("8. References", "<span>참고 문헌</span>"):
            self.assertEqual(extractors._extract_html_references(f"<html><body><h6>{inner}</h6><ul><li>Kim 2020</li></ul></body></html>"), ["Kim 2020"])


if __name__ == "__main__":
    unittest.main()
