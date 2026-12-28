"""참고문헌 구역의 여러 모양과, 약어의 점을 문장 끝으로 보지 않는 첫 문장."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from unittest import mock

from acollect import adapters, config, core, mcp_server, netguard, verdict
from acollect.adapters import extractors

NAME = "k" + "ey"
NUMBER = "20260209170010192010"


class References(unittest.TestCase):
    def refs(self, body: str) -> list[str]:
        return extractors._extract_html_references("<html><body>" + body + "</body></html>")

    def test_void_tags_do_not_merge_items_or_leak_past_the_area(self):
        got = self.refs(
            "<div id='references'><h2>References</h2><ol><li>Kim A<br>Nature 2020<li>Lee <img src=x> B<sup>2</sup> 2021</ol></div>"
            "<h2>Related</h2><ul><li>관련 기사</li></ul>")
        self.assertEqual(got, ["Kim A Nature 2020", "Lee B2 2021"])

    def test_heading_counts_only_when_the_list_is_the_very_next_element(self):
        self.assertEqual(self.refs("<h2 id='references'>References</h2><ol><li>Kim 2020</li></ol>"), ["Kim 2020"])
        self.assertEqual(self.refs("<h2>References</h2><!-- c --><ul><li>Kim 2020</li></ul>"), ["Kim 2020"])
        for between in ("<p>없음</p>", "<h2>Related</h2>", "<nav><a>메뉴</a></nav>", "글"):
            self.assertEqual(self.refs("<h2>References</h2>" + between + "<ul><li>관련 기사</li></ul>"), [], between)

    def test_area_stops_at_another_heading_and_ignores_numbers_only(self):
        self.assertEqual(self.refs(
            "<section class='references'><h3>References</h3><ul><li>Kim 2020</li><li>[2]</li></ul><h3>Related</h3><ul><li>광고</li></ul></section>"),
            ["Kim 2020"])
        self.assertEqual(self.refs("<ol class='references'><li>A <ul><li>안쪽</li></ul></li></ol>"), ["A 안쪽"])
        self.assertEqual(self.refs("<div class='references'></div><script>var a='<li>x</li>'</script>"), [])

    def test_related_list_does_not_turn_a_partial_paper_into_complete(self):
        html = ("<html><head><title>Study</title></head><body><article><h1>Study</h1><p>"
                + "Detailed experimental methodology and results for protein folding. " * 20
                + "</p><h2>References</h2><h2>Related articles</h2><ul><li>Other story one</li><li>Other story two</li></ul>"
                "</article></body></html>").encode()
        doc = extractors.extract_trafilatura(html, "https://example.org/p", "text/html")
        self.assertNotIn("## References\n\n- Other", doc["markdown"])

    def test_items_need_words(self):
        for empty in ("[1]", "- [1]", "1. [1](https://e.org/a)", "\\[3\\]", "- **", "***", "(2)", "[^4]:", "- [5], [6]", "| | |", "12."):
            self.assertEqual(verdict.kept_references("## References\n\n" + empty + "\n", ["Kim 2020", "[1]", "12."]), [False] * 3, empty)
        for real, item in (("- [1] Kim 2020", "Kim 2020"), ("[2] https://doi.org/10.1/x", "https://doi.org/10.1/x"), ("3. 김철수 2021", "김철수 2021"),
                           ("[Kim 2020](https://e.org)", "Kim 2020")):
            self.assertEqual(verdict.kept_references("## References\n\n" + real + "\n", [item]), [True], real)


class LoginWallPreview(unittest.TestCase):
    WALL = ("<html><head><title>Acme reports data</title></head><body><h1>Acme reports data</h1>"
            "<p>Dr. J. Kim of Acme Inc. reported U.S. trial data today. Second sentence stays out.</p>"
            "<p><strong>This is a premium only article. Please sign in to continue.</strong></p>"
            "<form><input type='password' name='pw'></form></body></html>")
    DOWN = "<html><head><title>Service unavailable</title></head><body><p>" + "The service is down for maintenance now. " * 60 + "</p></body></html>"

    def read(self, pages):
        cfg = replace(config.load(), fetch_engines=tuple(name for name, _, _ in pages), extract_engines=("html_text",))
        made = {name: adapters.FetchResult(url="https://e.org/1", final_url="https://e.org/1", status=status,
                                           content_type="text/html; charset=utf-8", body=body.encode(), engine=name)
                for name, status, body in pages}
        with mock.patch.object(netguard, "check_and_pin_url", return_value=None), \
             mock.patch.object(core, "_fetch_one", side_effect=lambda *a, **k: next(made[x] for x in (*a, *k.values()) if isinstance(x, str) and x in made)):
            return mcp_server.call("read_page", {"url": "https://e.org/1"}, cfg, use_store=False)

    def test_preview_comes_from_the_page_that_showed_the_wall(self):
        out = self.read([("curl_cffi", 503, self.DOWN), ("httpx", 200, self.WALL)])
        self.assertEqual((out["result_status"], out["error"]), (verdict.STATUS_BLOCKED, "login_wall"))
        seen = out["wall_preview"]
        self.assertEqual((seen["engine"], seen["title"]), ("httpx", "Acme reports data"))
        self.assertEqual(seen["first_sentence"], "Dr. J. Kim of Acme Inc. reported U.S. trial data today.")

    def test_first_sentence(self):
        for text, want in {
            "Dr. Kim said so. Next one.": "Dr. Kim said so.",
            "Sales rose 3.5 percent. Next.": "Sales rose 3.5 percent.",
            "매출이 늘었다. 다음 문장이다.": "매출이 늘었다.",
            "The U.S. Food agency approved it! Next.": "The U.S. Food agency approved it!",
            "Trial data were strong... more": "Trial data were strong...",
            "No ending here": "No ending here",
            "Ends with Dr.": "Ends with Dr.",
        }.items():
            self.assertEqual(core._first_sentence(text), want)


class ExactNumericName(unittest.TestCase):
    def test_only_the_exact_name_keeps_its_number(self):
        plain = [NAME, "%6bey", "%256bey"]
        other = [NAME.upper(), NAME.title(), "%20" + NAME, NAME + "%20", "+" + NAME, "%4bey", "api_" + NAME, "to" + "ken"]
        for name in plain + other:
            url = "https://e.org/n?" + name + "=" + NUMBER
            for made in (netguard.sanitize_url(url), netguard.sanitize_json_text(json.dumps({"u": url}))):
                self.assertEqual(NUMBER in made, name in plain, name)
        self.assertIn(NUMBER, netguard.sanitize_text("기사 " + NAME + "=" + NUMBER))
        self.assertNotIn(NUMBER, netguard.sanitize_text("기사 " + NAME.upper() + "=" + NUMBER))


if __name__ == "__main__":
    unittest.main()
