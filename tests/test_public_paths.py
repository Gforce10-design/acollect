"""DART 뷰어와 PubMed → Europe PMC. 모두 가짜 응답이며 네트워크를 쓰지 않는다."""
import json
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from acollect import adapters, config, core, transport, verdict
from acollect.adapters import FetchResult, NotApplicable, RefusedStop, Unavailable, public_apis as p

RCP = "20300101000001"
DART = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + RCP
PUBMED = "https://pubmed.ncbi.nlm.nih.gov/12345678/"
LONG = "<html><body><p>" + "회사의 사업 내용을 설명하는 문장입니다. " * 30 + "</p></body></html>"


def node(name, ele, offset, length, rcp=RCP, dcm="11", **drop):
    f = dict(text=name, rcpNo=rcp, dcmNo=dcm, eleId=ele, offset=offset, length=length, dtd="dart4.xsd")
    f.update(drop)
    return "var node1 = {};\n" + "\n".join("node1['%s'] = \"%s\";" % kv for kv in f.items() if kv[1] is not None)


def resp(url, body, status=200, ctype="text/html; charset=utf-8", final=None, cut=False):
    return transport.TransportResponse(url, final or url, status, body.encode("utf-8"), ctype, {}, cut)


class Site:
    """가짜 DART. 부른 구역 번호와 쉰 횟수를 기억한다."""

    def __init__(self, nodes, sections=None, **main):
        self.nodes, self.sections, self.main, self.asked, self.options = nodes, sections or {}, main, [], []

    def __call__(self, url, **options):
        self.options.append(options)
        q = parse_qs(urlsplit(url).query)
        if "main.do" in url:
            return resp(url, "\n".join(self.nodes), **self.main)
        self.asked.append(q["eleId"][0])
        got = self.sections.get(q["eleId"][0], LONG)
        if isinstance(got, Exception):
            raise got
        return got(url) if callable(got) else resp(url, got)

    def read(self, url=DART, **k):
        with mock.patch.object(p.time, "sleep") as rest:
            try:
                return p.fetch_dart_viewer(url, requester=self, **k)
            finally:
                self.rests = rest.call_count


class Dart(unittest.TestCase):
    def test_whole_document_without_repeats(self):
        site = Site([node("I", 1, 0, 100), node("I-1", 2, 10, 50), node("II", 3, 100, 100)])
        got = site.read()
        self.assertEqual((site.asked, site.rests, got.truncated), (["1", "3"], 2, False))
        self.assertNotIn("일부만", got.body.decode())
        for o in site.options:
            self.assertEqual((o["require_https"], o["allowed_exact_host"], o["allow_redirects"]), (True, "dart.fss.or.kr", False))

    def test_another_filing_is_never_the_answer(self):
        for nodes in ([node("I", 1, 0, 100, rcp="20250101000001")], [node("I", 1, 0, 100), node("II", 2, 100, 9, rcp="20250101000001")]):
            site = Site(nodes)
            with self.assertRaises(Unavailable):
                site.read()
            self.assertEqual(site.asked, [])
        for final in ("https://dart.fss.or.kr.example.com/dsaf001/main.do?rcpNo=" + RCP, "https://dart.fss.or.kr/dsaf001/main.do", DART.replace("2030", "2029")):
            with self.assertRaises(Unavailable):
                Site([node("I", 1, 0, 100)], final=final).read()
        for change in (("eleId=2", "eleId=9"), ("dcmNo=11", "dcmNo=22"), ("rcpNo=" + RCP + "&", "")):
            site = Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"2": lambda u: resp(u, LONG, final=u.replace(*change))})
            self.assertIn("받지 못한 구역: II", site.read().body.decode(), change)
        for url in (DART + "&rcpNo=20250101000001", DART + "&dcmNo=", DART + "&dcmNo=11&dcmNo=11", DART + "&dcmNo=11&eleId=2", DART + "&x=1", "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1", "https://dart.fss.or.kr/other.do?rcpNo=" + RCP):
            with self.assertRaises(NotApplicable):
                Site([]).read(url)

    def test_named_document_is_kept(self):
        for nodes in ([node("I", 1, 0, 9)], [node("I", 1, 0, 9), node("첨부", 2, 0, 9, dcm="22")]):
            site = Site(nodes)
            with self.assertRaises(Unavailable):
                site.read(DART + "&dcmNo=22")
            self.assertEqual(site.asked, [])
        got = Site([node("첨부", 2, 0, 9, dcm="22")]).read(DART + "&dcmNo=22")
        self.assertEqual((got.final_url, got.truncated), (DART + "&dcmNo=22", False))

    def test_failed_calls_also_count_and_rest(self):
        nodes = [node("구역%d" % i, i, i * 10, 10) for i in range(20)]
        bad = {str(i): (lambda u: resp(u, "오류", status=500)) for i in range(20)}
        site = Site(nodes, bad)
        with self.assertRaises(Unavailable):
            site.read()
        self.assertEqual((len(site.asked), site.rests), (p.DART_MAX_SECTIONS, p.DART_MAX_SECTIONS))

    def test_same_range_in_another_document_is_kept(self):
        site = Site([node("본문", 1, 0, 100), node("첨부", 2, 0, 100, dcm="22"), node("본문 되풀이", 3, 0, 100), node("작은 앞", 4, 200, 5), node("큰 뒤", 5, 200, 50)])
        site.read()
        self.assertEqual(site.asked, ["1", "2", "5"])

    def test_every_gap_is_named(self):
        cases = (
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], cut=True), {}, "목차 화면이 잘려"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"2": lambda u: resp(u, LONG, cut=True)}), {}, "중간에 잘린 구역: II"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"2": ConnectionResetError("끊김")}), {}, "받지 못한 구역: II"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"2": "<html><body></body></html>"}), {}, "받지 못한 구역: II"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)]), {"max_sections": 1}, "부르지 않은 구역: II"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9)]), {"max_chars": 100}, "중간에 잘린 구역: I\n- 부르지 않은 구역: II"),
            (Site([node("I", 1, 0, 9), node("II", 2, 9, 9, dtd=None)]), {}, "목차에서 읽지 못한 구역: 1개"),
        )
        for site, k, want in cases:
            with self.subTest(want):
                got = site.read(**k)
                self.assertTrue(got.truncated and got.final_partial)
                self.assertIn(want, got.body.decode())

    def test_refusal_page_stops_the_rest(self):
        wall = "<html><head><title>x</title></head><body>You have been blocked</body></html>"
        for nodes in ([wall], [wall, "<script>" + node("I", 1, 0, 9) + "</script>"]):
            site = Site(nodes)
            with self.assertRaises(RefusedStop):
                site.read()
            self.assertEqual(site.asked, [])
        lost = "<html><head><title>404 Not Found</title></head><body>" + "안내 문장입니다. " * 40 + "</body></html>"
        self.assertIn("받지 못한 구역: II", Site([node("I", 1, 0, 9), node("II", 2, 9, 9)], {"2": lost}).read().body.decode())
        site = Site([node("I", 1, 0, 9), node("II", 2, 9, 9), node("III", 3, 18, 9)], {"2": wall})
        with self.assertRaises(RefusedStop):
            site.read()
        self.assertEqual(site.asked, ["1", "2"])


def paper(**k):
    hit = dict(id="12345678", source="MED", pmid="12345678", title="AI drugs", authorString="A B.", pubYear="2024", doi="10.1/x",
               abstractText="<h4>Background</h4>" + "Phase I success. " * 20, journalInfo={"journal": {"title": "DDT"}})
    hit.update(k)
    return {"resultList": {"result": [hit]}}


class PubMed(unittest.TestCase):
    def read(self, data, **k):
        body = data if isinstance(data, str) else json.dumps(data)
        return p.fetch_pubmed_epmc(PUBMED, requester=lambda u, **o: resp(u, body, ctype="application/json", **k))

    def test_abstract_is_not_called_full_text(self):
        got = self.read(paper())
        text = got.body.decode()
        self.assertTrue(got.truncated and got.final_partial)
        for part in ("# AI drugs", "PMID 12345678", "학술지: DDT", "DOI: 10.1/x", "전문이 아닙니다", "Phase I success."):
            self.assertIn(part, text)
        self.assertEqual(self.read(paper(abstractText=None)).headers["oa_scope"], "metadata_only")

    def test_other_papers_and_odd_answers_are_refused(self):
        odd = (paper(id="1", pmid="1"), paper(id="1"), paper(pmid="1"), paper(source="PPR"), paper(title=None), {"resultList": {"result": []}},
               {"resultList": []}, {"resultList": {"result": "글"}}, {"resultList": {"result": ["글"]}}, [], "null", "{깨짐")
        for data in odd:
            with self.subTest(str(data)[:60]), self.assertRaises(Unavailable):
                self.read(data)
        for k in (dict(status=503), dict(cut=True), dict(final="https://example.com/x")):
            with self.subTest(k), self.assertRaises(Unavailable):
                self.read(paper(), **k)
        for journal in ([], "글", {"journal": []}, {"journal": "글"}, None):
            self.assertNotIn("학술지", self.read(paper(journalInfo=journal)).body.decode())

    def test_only_pubmed_number_pages(self):
        self.assertEqual(p.extract_pmid("https://www.ncbi.nlm.nih.gov/pubmed/123"), "123")
        for url in ("https://example.org/12345678/", "https://pubmed.ncbi.nlm.nih.gov/?term=ai", "https://www.ncbi.nlm.nih.gov/123/", PUBMED + "refs"):
            self.assertIsNone(p.extract_pmid(url))


class Core(unittest.TestCase):
    def read(self, *results):
        cfg, calls = config.load(), []
        cfg.fetch_engines = ["e%d" % i for i in range(len(results))]

        def engine(i):
            return lambda *a, **k: calls.append(i) or results[i]
        with mock.patch("acollect.netguard.check_and_pin_url", return_value=None), \
             mock.patch.dict(adapters.REGISTRY["fetch"], {"e%d" % i: engine(i) for i in range(len(results))}):
            return core.read(cfg, PUBMED, store=None), calls

    def result(self, text, engine, **k):
        return FetchResult(PUBMED, PUBMED, 200, text.encode(), k.pop("ctype", "text/plain"), engine, **k)

    def test_public_path_partial_ends_the_search_and_is_returned(self):
        menu = self.result("<html><body>" + "".join("<li>메뉴 항목 %d</li>" % i for i in range(30)) + "</body></html>", "앞", ctype="text/html")
        mine = self.result("초록입니다. " * 40, "pubmed_epmc", truncated=True, final_partial=True)
        out, calls = self.read(menu, mine, self.result("뒤", "뒤"))
        self.assertEqual((calls, out["engine"], out["result_status"]), ([0, 1], "pubmed_epmc", verdict.STATUS_PARTIAL))

    def test_origin_header_cannot_end_the_search(self):
        fake = self.result("잘린 글 " * 60, "일반", truncated=True, headers={"oa_stop_fallback": "1", "final_partial": "1"})
        out, calls = self.read(fake, self.result("온전한 글 " * 80, "다음"))
        # 일반 글은 견줄 원본 화면이 없다. 견주지 못했으면 「미확인」이다
        self.assertEqual((calls, out["engine"], out["result_status"], out["reason"], out["compared"]), ([0, 1], "다음", verdict.STATUS_UNVERIFIED, "shown_not_compared", "not_compared"))


if __name__ == "__main__":
    unittest.main()
