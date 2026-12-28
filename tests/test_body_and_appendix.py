"""본문과 덧붙임의 경계, 추출 결과로 정하는 본문 상자."""
from __future__ import annotations

import random
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from acollect import adapters, config, core, verdict
from acollect.adapters import extractors
from acollect.store import Store

ENGINES = ("extract_trafilatura", "extract_markdownify", "extract_html_text")
CT = "text/html; charset=utf-8"


def paras(n: int, topic: str = "the trial") -> list[str]:
    return [f"Paragraph {i} explains how outcome number {i} of {topic} was measured in a separate cohort." for i in range(n)]


def tags(rows, tag="p") -> str:
    return "".join(f"<{tag}>{r}</{tag}>" for r in rows)


def fig(text: str) -> str:
    return f"<figure><img src='a.png'><figcaption>{text}</figcaption></figure>"


def story(rows: list[str], *caps: str) -> str:
    """마지막 문단 앞에 그림이 있는 글."""
    return tags(rows[:-1]) + "".join(map(fig, caps)) + tags(rows[-1:])


def split(html: str, rows: list[str]) -> tuple[list[str], list[str]]:
    found = extractors.shown_captions(f"<html><body>{html}</body></html>", "\n\n".join(rows))
    assert found.boxed
    return found.ours, found.left


def judge(html: str, rows: list[str]):
    """본문만 뽑은 추출기를 흉내 내어 덧붙이고 판정한다. 모든 설명이 글이나 알림에 있는지 함께 센다."""
    page = f"<html><body>{html}</body></html>"
    body = "\n\n".join(rows)
    appendix = extractors._captions_appendix(page, body)
    return appendix, verdict.classify(markdown=body, appendix=appendix, raw_body=page.encode(), url="https://e.org/a", content_type=CT)


def left_notice(n: int) -> str:
    return f"본문 구역 밖 그림·표 설명 {n}개는 넣지 않음"


class BoundaryIsOutsideTheText(unittest.TestCase):
    def test_source_heading_equal_to_ours_is_body(self) -> None:
        """원문 소제목이 덧붙임 제목과 같은 정상 기사."""
        for title in ("Figure and table captions", "References to earlier work"):
            raw = f"<html><body><article><h1>Study</h1><h2>{title}</h2>{tags(paras(30))}</article></body></html>".encode()
            for name in ENGINES:
                doc = getattr(extractors, name)(raw, "https://e.org/a", CT)
                self.assertGreater(len(doc["markdown"]), 2000, name)
                self.assertEqual(doc["appendix"], "", name)
                v = verdict.classify(markdown=doc["markdown"], appendix=doc["appendix"], raw_body=raw, url="https://e.org/a", content_type=CT)
                self.assertEqual((v.status, v.reason), (verdict.STATUS_RECEIVED, "body_received"), (name, title))

    def test_our_heading_in_body_is_judged_as_body(self) -> None:
        body = "Short lead." + verdict.CAPTIONS_HEADING + "\n\n".join(paras(30))
        raw = b"<html><body><article><p>x</p></article></body></html>"
        self.assertEqual(verdict.classify(markdown=body, raw_body=raw, content_type=CT).status, verdict.STATUS_RECEIVED)

    def test_appendix_never_lifts_a_short_body(self) -> None:
        raw = b"<html><body><article><p>x</p></article></body></html>"
        for heading in (verdict.CAPTIONS_HEADING, verdict.REFERENCES_HEADING):
            v = verdict.classify(markdown="a" * 150, appendix=heading + "- " + "b" * 5000, raw_body=raw, content_type=CT)
            self.assertEqual((v.status, v.reason), (verdict.STATUS_PARTIAL, "short_body"))

    def test_phrases_in_appendix_do_not_block(self) -> None:
        raw = b"<html><body><article><p>x</p></article></body></html>"
        v = verdict.classify(markdown="\n\n".join(paras(8)), appendix=verdict.CAPTIONS_HEADING + "- Members only lounge, please enable cookies",
                             raw_body=raw, content_type=CT)
        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, None))

    def _read(self, raw: bytes, body: str, store=None):
        res = adapters.FetchResult(url="https://e.org/a", final_url="https://e.org/a", status=200, content_type=CT, body=raw, engine="urllib")
        with mock.patch.object(core, "_try_engines", return_value=iter([(res, [])])), \
                mock.patch.object(core.netguard, "check_and_pin_url"), mock.patch("trafilatura.extract", return_value=body):
            return core.read(config.load(), "https://e.org/a", store)

    def test_read_joins_after_verdict_and_stores_where_it_starts(self) -> None:
        body = "\n\n".join(paras(12))
        raw = f"<html><body><article>{story(paras(12), 'Figure 1 shows the enrolment flow.')}</article><div>{fig('Side.')}</div></body></html>".encode()
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d))
            seen = {}
            save = store.save
            store.save = lambda **kw: seen.update(kw) or save(**kw)
            out = self._read(raw, body, store)
            store.close()
        self.assertEqual(out["markdown"], body + "\n\n## Figure and table captions\n\n- Figure 1 shows the enrolment flow.")
        self.assertEqual(out["result_status"], verdict.STATUS_SAME)
        meta = seen["meta"]
        self.assertEqual((out["notice"], meta["notice"]), (left_notice(1), left_notice(1)))
        self.assertEqual(meta["appendix_start"], len(body))
        self.assertEqual(seen["text"][meta["appendix_start"]:], out["markdown"][len(body):])
        self.assertEqual(meta["appendix_chars"], len(out["markdown"]) - len(body))

    def test_key_echoed_only_in_appendix_is_caught(self) -> None:
        res = types.SimpleNamespace(engine="elsevier_api")
        with mock.patch("acollect.adapters.elsevier._key", return_value="fake-key-for-test"):
            self.assertTrue(core._elsevier_key_echoed(res, {"markdown": "body", "title": "", "appendix": "- fake-key-for-test"}))


class BodyBox(unittest.TestCase):
    def test_sibling_section_of_article_in_main(self) -> None:
        """main 안 article과 나란한 section. 세 추출기 모두 덧붙이지 않는다."""
        rows = paras(20)
        html = f"<main><article><h1>Study</h1>{story(rows, 'Inside caption.')}</article><section><h2>More</h2>{fig('Unrelated teaser caption.')}</section></main>"
        self.assertEqual(split(html, rows), (["Inside caption."], ["Unrelated teaser caption."]))
        for name in ENGINES:
            doc = getattr(extractors, name)(f"<html><body>{html}</body></html>".encode(), "https://e.org/a", CT)
            self.assertNotIn("Unrelated teaser", doc["appendix"], name)

    def test_box_without_article_or_main(self) -> None:
        rows = paras(10)
        html = (f"<div class='page'><div class='fulltext-view'>{tags(rows[:5])}<div class='fig'><div class='fig-caption'>Fig 1 inside.</div></div>"
                f"<div class='table-caption'>Table 1 inside.</div>{tags(rows[5:])}</div><div class='side'>{fig('Side story photo.')}</div></div>")
        self.assertEqual(split(html, rows), (["Fig 1 inside.", "Table 1 inside."], ["Side story photo."]))

    def test_nearest_article_not_the_outer_one(self) -> None:
        rows = paras(10)
        html = f"<article><div>{fig('Outer list caption.')}</div><article>{story(rows, 'Inner caption.')}</article></article>"
        self.assertEqual(split(html, rows), (["Inner caption."], ["Outer list caption."]))

    def test_head_photo_above_the_text_box(self) -> None:
        rows = paras(10)
        self.assertEqual(split(f"<article>{fig('Head photo.')}<div class='col'>{tags(rows)}</div></article>", rows), (["Head photo."], []))

    def test_one_or_two_paragraphs(self) -> None:
        for n in (1, 2):
            rows = paras(n)
            html = f"<div>{fig('Other story.')}</div><div class='story'>{story(rows, 'Own photo.')}</div>"
            self.assertEqual(split(html, rows), (["Own photo."], ["Other story."]), n)

    def test_text_without_p_tags(self) -> None:
        rows = paras(6)
        html = f"<div id='story'>{'<br><br>'.join(rows[:3])}{fig('Own photo.')}{'<br>'.join(rows[3:])}</div><div>{fig('Other story.')}</div>"
        self.assertEqual(split(html, rows), (["Own photo."], ["Other story."]))
        self.assertEqual(split(f"<div id='story'>{fig('Own photo.')}{tags(rows, 'div')}</div>", rows), (["Own photo."], []))

    def test_unknown_box_adds_nothing_but_is_partial(self) -> None:
        rows = paras(10, "another page")
        page = f"<article>{story(paras(10), 'A caption.')}</article>"
        appendix, v = judge(page, rows)
        self.assertEqual((appendix, v.status, v.reason), ("", verdict.STATUS_PARTIAL, "missing_captions"))
        # 이미 본문에 있거나, 메뉴·곁글·꼬리말 안의 설명뿐이면 낮추지 않는다. 뒤의 것은 알림으로 센다
        self.assertEqual(judge(page, rows + ["A caption."])[1].status, verdict.STATUS_RECEIVED)
        for tag in ("aside", "nav", "footer", "header"):
            v = judge(f"<article>{tags(paras(10))}</article><{tag}>{fig('A caption.')}</{tag}>", rows)[1]
            self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, left_notice(1)), tag)

    def test_box_follows_what_was_extracted(self) -> None:
        one, two = paras(10, "story one"), paras(10, "story two")
        html = f"<div>{story(one, 'Photo one.')}</div><div>{story(two, 'Photo two.')}</div>"
        self.assertEqual(split(html, one), (["Photo one."], ["Photo two."]))
        self.assertEqual(split(html, two), (["Photo two."], ["Photo one."]))

    def test_ninety_percent(self) -> None:
        rows = [("w%02d" % i) + "x" * 97 for i in range(10)]
        for cut, want in ((9, ["A."]), (8, ["A.", "B."])):
            html = f"<div>{story(rows[:cut], 'A.')}</div><div>{fig('B.')}{tags(rows[cut:])}</div>"
            self.assertEqual(split(html, rows)[0], want, cut)

    def test_caption_text_is_not_evidence_for_the_box(self) -> None:
        rows = paras(2)
        long = "A very long caption " * 40
        self.assertEqual(split(f"<div>{fig(long)}</div><div>{story(rows, 'Own.')}</div>", rows + [long])[0], ["Own."])

    def test_only_the_captions_we_should_add_lower_the_verdict(self) -> None:
        rows = paras(20)
        for where in ("in", "after", "out"):
            page = (f"<html><body><main><article>{story(rows, *(['Lost.'] if where == 'in' else []))}{fig('Lost.') if where == 'after' else ''}</article>"
                    f"<section>{fig('Lost.') if where == 'out' else ''}</section></main></body></html>")
            v = verdict.classify(markdown="\n\n".join(rows), raw_body=page.encode(), content_type=CT)
            want = (verdict.STATUS_PARTIAL, "그림·표 설명 일부가 생략됨") if where == "in" else (verdict.STATUS_RECEIVED, left_notice(1))
            self.assertEqual((v.status, v.notice), want, where)


class NothingIsLeftOutSilently(unittest.TestCase):
    """화면에 보이는 설명은 글에 있거나, 덧붙였거나, 알림에 세어져 있다."""

    def check(self, html: str, rows: list[str], added: list[str], left: int) -> None:
        appendix, v = judge(html, rows)
        self.assertEqual([x[2:] for x in appendix.splitlines() if x.startswith("- ")], added)
        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, left_notice(left) if left else None))

    def test_a_related_section_inside_the_article(self) -> None:
        rows = paras(20)
        self.check(f"<main><article>{story(rows, 'Own.')}<section>{fig('Other.')}</section></article></main>", rows, ["Own."], 1)

    def test_b_related_card_inside_the_article(self) -> None:
        rows = paras(20)
        self.check(f"<main><article>{story(rows, 'Own.')}<article>{fig('Other.')}</article><article>{fig('Third.')}</article></article></main>", rows, ["Own."], 2)

    def test_d_related_box_without_article(self) -> None:
        rows = paras(20)
        self.check(f"<div>{story(rows, 'Own.')}<div class='related'>{fig('Other.')}</div></div>", rows, ["Own."], 1)

    def test_e_head_photo_outside_the_box(self) -> None:
        rows = paras(20)
        self.check(f"<main>{fig('Own.')}<div class='col'>{tags(rows)}</div></main>", rows, [], 1)

    def test_captions_in_page_parts_are_counted(self) -> None:
        """기사 머리말의 사진, 곁글 상자, 메뉴, 꼬리말."""
        rows = paras(20)
        self.check(f"<article><header><h1>Study</h1>{fig('Head.')}</header>{tags(rows)}</article>", rows, [], 1)
        self.check(f"<article>{tags(rows[:9])}<aside>{fig('Box.')}</aside>{fig('Own.')}{tags(rows[9:])}</article>", rows, ["Own."], 1)
        self.check(f"<nav>{fig('Menu.')}</nav><article>{story(rows, 'Own.')}</article><footer>{fig('Foot.')}</footer>", rows, ["Own."], 2)
        self.check(f"<article>{tags(rows)}</article><footer>{fig(rows[3])}</footer>", rows, [], 0)  # 글에 이미 있는 것

    def test_page_wrapped_in_a_form(self) -> None:
        rows = paras(20)
        self.check(f"<form><div>{fig('Own.')}{tags(rows)}</div><div>{fig('Other.')}</div></form>", rows, ["Own."], 1)

    def test_same_caption_twice_is_counted_once(self) -> None:
        rows = paras(20)
        self.check(f"<article>{story(rows, 'Own.')}{fig('Own.')}{fig('Other.')}{fig('Other.')}</article>", rows, ["Own."], 1)

    def test_with_the_paid_link_notice(self) -> None:
        rows = paras(40)
        page = f"<html><body><article>{tags(rows)}{fig('Other.')}</article></body></html>"
        v = verdict.classify(markdown="\n\n".join(rows) + "\n\n[Unlock more](https://e.org/pro)", raw_body=page.encode(), url="https://e.org/a", content_type=CT)
        self.assertEqual((v.status, v.notice), (verdict.STATUS_RECEIVED, "유료 안내 링크가 있음 · " + left_notice(1)))

    def test_results_lowered_for_other_reasons_say_it_too(self) -> None:
        rows = paras(1)
        page = f"<article>{tags(rows)}{fig('Other.')}</article>"
        v = judge(page, rows)[1]
        self.assertEqual((v.status, v.reason, v.notice), (verdict.STATUS_PARTIAL, "short_body", "일부만 읽음 가능 · " + left_notice(1)))
        v = judge(page, ["Too short to find."])[1]
        self.assertEqual((v.reason, v.notice), ("short_body", "일부만 읽음 가능 · 그림·표 설명 일부가 생략됨"))

    def test_random_pages_against_the_principle(self) -> None:
        for seed in range(400):
            r = random.Random(seed)
            rows, n = paras(r.randint(4, 12)), 0
            parts = [f"<p>{x}</p>" for x in rows]
            names = [f"Caption number {i} of page {seed}." for i in range(r.randint(1, 6))]
            for name in names:
                cap = fig(name)
                if r.random() < 0.5:
                    tag = r.choice(["section", "article", "div", "aside", "header", "footer", "nav"])
                    cap = f"<{tag}>{cap}</{tag}>"
                parts.insert(r.randint(0, len(parts)), cap)
            a, b = sorted(r.sample(range(len(parts) + 1), 2))
            tag = r.choice(["article", "div", "main"])
            html = "".join(parts[:a]) + f"<{tag}>" + "".join(parts[a:b]) + f"</{tag}>" + "".join(parts[b:])
            appendix, v = judge(html, rows)
            told = re.search(r"설명 (\d+)개는", v.notice or "")
            self.assertEqual(sum(x in appendix for x in names) + (int(told[1]) if told else 0), len(names), (seed, v))


class KnownLimits(unittest.TestCase):
    """알려진 한계. 결함이 아니라 지금 동작을 적어 둔다."""

    def test_c_other_story_extracted_as_body_brings_its_caption(self) -> None:
        one, two = paras(20), paras(12, "another story")
        html = f"<main><article>{story(one, 'Own.')}</article><section>{story(two, 'Other.')}</section></main>"
        self.assertEqual(split(html, one + two), (["Own.", "Other."], []))

    def test_related_box_in_the_middle_of_the_body(self) -> None:
        rows = paras(20)
        html = f"<article>{tags(rows[:10])}<section>{fig('Other.')}</section>{tags(rows[10:])}</article>"
        self.assertEqual(split(html, rows), (["Other."], []))

    def test_own_caption_right_after_the_body_is_only_counted(self) -> None:
        rows = paras(20)
        self.assertEqual(split(f"<article>{tags(rows)}{fig('Own last figure.')}</article>", rows), ([], ["Own last figure."]))

    def test_whole_page_extractors_carry_other_captions(self) -> None:
        raw = f"<html><body><article>{story(paras(20), 'Own.')}</article><section>{fig('Other.')}</section></body></html>".encode()
        for name in ENGINES[1:]:
            doc = getattr(extractors, name)(raw, "https://e.org/a", CT)
            self.assertIn("Other.", doc["markdown"], name)
            self.assertEqual(doc["appendix"], "", name)


if __name__ == "__main__":
    unittest.main()
