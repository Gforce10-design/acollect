"""설명은 보이는 글에 있을 때만 있는 것이고, DART 구역의 알림은 끝까지 간다."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from acollect import config, core, verdict
from acollect.adapters import extractors
from acollect.store import Store
from test_public_paths import DART, Site, node
from test_body_and_appendix import CT, ENGINES, fig, left_notice, paras, story, tags

CAP = "A visible caption of the chart"


class CaptionMustBeSeen(unittest.TestCase):
    def test_unseen_places_in_every_extractor(self) -> None:
        """링크 제목, 그림의 대체 글과 제목."""
        for hidden in (f'<a href="/x" title="{CAP}">the chart</a>', f'<img src="a.png" alt="{CAP}">', f'<img src="a.png" alt="x" title="{CAP}">',
                       f'<img src="a.png" alt="[1] {CAP} [2]">', f'<a href="/x" title="{CAP}"><img src="a.png" alt="{CAP}"></a>'):
            rows = paras(20)
            raw = f"<html><body><article>{tags(rows[:9])}<p>Look at {hidden} here for the details.</p>{tags(rows[9:])}</article><footer>{fig(CAP)}</footer></body></html>".encode()
            for name in ENGINES:
                doc = getattr(extractors, name)(raw, "https://e.org/a", CT)
                v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=raw, url="https://e.org/a", content_type=CT)
                # markdownify는 꼬리말까지 옮겨 설명이 실제로 보인다. 나머지는 꼬리말을 빼므로 알림이 있어야 한다
                want = None if name == "extract_markdownify" else left_notice(1)
                self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, want), (name, hidden))
                cut = doc["markdown"].rsplit(CAP, 1)[0] if want is None else doc["markdown"]
                self.assertEqual(verdict.lost_captions(cut, [CAP]), [CAP], (name, hidden))

    def test_markdown_shapes(self) -> None:
        lost = (f'[x](/a "{CAP}")', f"[x](/a '{CAP}')", f'[x](/a "note) {CAP}")', f'[x](</a b> "say \\"hi\\" {CAP}")', f"![{CAP}](a.png)",
                f'[![{CAP}](a.png "{CAP}")](/b "{CAP}")', f"![a [b] {CAP}](a_(1).png)")
        kept = (CAP, f"[{CAP}](/a)", f"**{CAP}**", f"[A visible](/a) caption of [the](/b 't') chart", f"\\[x\\](/a {CAP})", "A *visible* caption\nof **the** _chart_", "| A visible | caption of the chart |", f"[x] (see {CAP})", f"[x](/a b {CAP})")
        for md in lost:
            self.assertEqual(verdict.lost_captions(f"See {md} here.", [CAP]), [CAP], md)
        for md in kept:
            self.assertEqual(verdict.lost_captions(f"See {md} here.", [CAP]), [], md)

    def test_part_of_another_word_is_not_the_caption(self) -> None:
        """낱말 한가운데, 따로 나온 같은 낱말(한계), 한국어·일본어·중국어 문장 안."""
        for md, cap, lost in (("The paper was read.", "AP", True), ("Photo: AP.", "AP", False), ("AP reported that", "AP", False), ("기념사진을 찍었다", "사진", False), ("이 사진은 좋다", "사진", False),
                              ("Table 12 shows", "Table 1", True), ("Table 1: shows", "Table 1", False), ("山田日銀の総裁", "日銀", False), ("カタログ写真だ", "写真", False), ("国家主席说", "主席", False), ("AP통신은", "AP", False), ("Привет", "вет", True), ("ISS-01 test", "S-0", True), ("Chart1 A", "Chart 1", False)):
            self.assertEqual(bool(verdict.lost_captions(md, [cap])), lost, (md, cap))

    def test_symbols_in_two_captions_do_not_pair_up(self) -> None:
        rows = paras(20)
        page = f"<html><body><article>{story(rows, 'Dose x*y shown', 'Dose z*w shown', '*p < 0.05', '__init__ call')}</article></body></html>"
        body = "\n\n".join(rows)
        v = verdict.classify(markdown=body, appendix=extractors._captions_appendix(page, body), raw_body=page.encode(), content_type=CT)
        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None))

    def test_caption_that_looks_like_markdown(self) -> None:
        for cap in ("Values [95% CI](n=20) by group", "Values a*b*c and x_1_ | pipes", "See ![one](two) three"):
            rows = paras(20)
            page = f"<html><body><article>{story(rows, cap)}</article></body></html>"
            body = "\n\n".join(rows)
            appendix = extractors._captions_appendix(page, body)
            self.assertTrue(verdict.SeenText(appendix).has(cap), appendix)  # 읽는 사람에게 글자 그대로 보인다
            v = verdict.classify(markdown=body, appendix=appendix, raw_body=page.encode(), content_type=CT)
            self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None), cap)

    def test_crafted_text_does_not_hang(self) -> None:
        began = time.process_time()
        for bad in ('[a](x "' * 20000, "![" * 50000, "[a](" * 50000, "[[a]" * 40000, "ap" * 200000):
            verdict.lost_captions(bad, ["AP", CAP])
            verdict.kept_references(bad, [CAP])
        self.assertLess(time.process_time() - began, 20)


class ReferenceMustBeSeen(unittest.TestCase):
    """참고문헌도 보이는 글에 있을 때만 남은 것이다."""
    ITEM = "Kim J. et al., Protein folding methods, Nature 2021."

    def test_hidden_line_is_not_the_reference(self) -> None:
        for md in (f'See [x](/a "note\n{self.ITEM}\nend") here.', f"See [x](/a 'note\n{self.ITEM}\nend') here.", f"![note\n{self.ITEM}\nend](a.png)",
                   f'![x](a.png "note\n{self.ITEM}\nend")', f'[![x\n{self.ITEM}\ny](a.png)](/b "z\n{self.ITEM}\nw")'):
            self.assertEqual(verdict.kept_references(md, [self.ITEM]), [False], md)

    def test_shown_reference_is_kept(self) -> None:
        for md in (f"- {self.ITEM}", f"[1](#r1) {self.ITEM}", f"1. [{self.ITEM}](/a 'title')", f"- Kim J. et al., [Protein folding methods](/a \"t\"), *Nature* 2021.",
                   f"![logo](a.png) {self.ITEM}", f"- {self.ITEM}\n![fig](a.png)"):
            self.assertEqual(verdict.kept_references(md, [self.ITEM]), [True], md)
        for item in ("Lee K. Values [95% CI](n=20), 2020.", "Lee K. See ![one](two) three, 2020."):
            self.assertEqual(verdict.kept_references(f"- {item}", [item]), [False], item)  # 링크로 읽혀 기호와 주소가 사라진다
            escaped = item.replace("[", "\\[").replace("]", "\\]")
            self.assertEqual(verdict.kept_references(f"- {escaped}", [item]), [True], item)

    def test_every_extractor_with_a_reference_only_in_a_link_title(self) -> None:
        rows = paras(20)
        raw = (f"<html><body><article>{tags(rows)}<p>See <a href='/x' title='note\n{self.ITEM}\nend'>this</a> for the details.</p>"
               f"<div><h2>References</h2><ol><li>{self.ITEM}</li></ol></div></article></body></html>").encode()
        for name in ENGINES:
            doc = getattr(extractors, name)(raw, "https://e.org/a", CT)
            shown = verdict.with_appendix(doc["markdown"], doc["appendix"])
            self.assertEqual(verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=raw, content_type=CT).status, verdict.STATUS_RECEIVED, name)
            # 보이는 항목만 지우면, 링크 제목에 같은 줄이 남아 있어도 빠진 것이다
            lines = [x for x in shown.split("\n") if not (x.lstrip().startswith(("1.", "-")) and self.ITEM in x)]
            v = verdict.classify(markdown="\n".join(lines), raw_body=raw, content_type=CT)
            self.assertEqual((v.status, v.reason), (verdict.STATUS_PARTIAL, "missing_references"), name)


class BlockedPreview(unittest.TestCase):
    def test_preview_of_a_blocked_page_keeps_the_notice(self) -> None:
        rows = paras(3)
        first = f"<html><body><iframe src='/v'></iframe><article>{tags(rows)}{fig('Other.')}</article></body></html>".encode()
        make = lambda body, engine: core.adapters.FetchResult("https://e.org/a", "https://e.org/a", 200, body, CT, engine)
        pages = [(make(first, "one"), []), (make(b"<html><body><p>You have been blocked</p></body></html>", "two"), [])]
        with mock.patch.object(core, "_try_engines", return_value=iter(pages)), mock.patch.object(core.netguard, "check_and_pin_url"), \
                mock.patch("trafilatura.extract", side_effect=["\n\n".join(rows), "You have been blocked"]), self.assertRaises(core.AllEnginesFailed) as got:
            core.read(config.load(), "https://e.org/a")
        self.assertEqual(got.exception.result_status, verdict.STATUS_BLOCKED)
        self.assertIn(left_notice(1), got.exception.partial_preview["notice"])


class DartNoticeReachesTheEnd(unittest.TestCase):
    TEXT = tags(paras(20, "the filing"))
    TOC = [node("I", 1, 0, 9), node("II", 2, 9, 9)]

    def get(self, *sections: str):
        site = Site(self.TOC, {str(i): f"<html><body>{s}</body></html>" for i, s in enumerate(sections, 1)})
        # html_text로 넘어가면 머리말의 설명이 글에 없다
        with mock.patch("markdownify.markdownify", side_effect=ValueError):
            return site.read()

    def test_left_captions_of_every_section_are_summed(self) -> None:
        got = self.get(f"<header>{fig('Head one.')}</header>{self.TEXT}", f"<header>{fig('Head two.')}{fig('Head three.')}</header>{self.TEXT}")
        self.assertEqual((got.truncated, got.notice), (False, left_notice(3)))
        self.assertIsNone(self.get(self.TEXT, self.TEXT).notice)

    def test_other_notices_of_a_section_are_kept_too(self) -> None:
        got = self.get(self.TEXT, "<p>짧은 구역 글</p>")
        self.assertEqual((got.truncated, got.notice), (False, "구역 1개: 본문 완전성 미확인"))

    def test_notice_is_in_the_answer_and_the_store(self) -> None:
        got = self.get(f"<header>{fig('Head one.')}</header>{self.TEXT}", self.TEXT)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), \
                mock.patch.object(core.netguard, "check_and_pin_url"):
            store = Store(Path(d))
            seen = {}
            save = store.save
            store.save = lambda **kw: seen.update(kw) or save(**kw)
            out = core.read(config.load(), DART, store)
            store.close()
        self.assertEqual((out["result_status"], out["notice"], seen["meta"]["notice"]), (verdict.STATUS_SAME, left_notice(1), left_notice(1)))

    def test_partial_keeps_both(self) -> None:
        got = self.get(f"<header>{fig('Head one.')}</header>{self.TEXT}", "")
        with mock.patch.object(core, "_try_engines", return_value=iter([(got, [])])), mock.patch.object(core.netguard, "check_and_pin_url"):
            out = core.read(config.load(), DART)
        self.assertEqual((out["result_status"], out["partial_notice"]), (verdict.STATUS_PARTIAL, "일부만 읽음 가능 · " + left_notice(1)))

    def test_section_that_lost_its_own_caption_is_named(self) -> None:
        real = verdict.classify
        with mock.patch.object(verdict, "classify", side_effect=lambda **k: verdict.dataclasses.replace(real(**k), captions=verdict.Captions(["글에 없는 설명"], [], True))):
            got = self.get(self.TEXT, self.TEXT)
        self.assertTrue(got.truncated)
        self.assertIn("그림·표 설명이 빠진 구역: I, II", got.body.decode())


if __name__ == "__main__":
    unittest.main()
