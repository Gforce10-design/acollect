"""회사·금융·뉴스·SNS 공급자 28개. 바깥은 연결 자리(_PinnedHTTPSConnection)에서 바꿔 나간 요청을 모두 적는다."""
import contextlib, copy, io, json, os, sqlite3, sys, tempfile, unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from acollect import cli, config, data, feeds, mcp_server, netguard, robots, transport, verdict  # noqa: E402
from acollect.providers import _gate, _http  # noqa: E402

# 공급자의 이름과 입력. !는 필수, :int는 정수
CONTRACT = {
    "companies.eu.vat": "vat!",
    "companies.fr.search": "query! limit:int",
    "companies.gleif.record": "lei!",
    "companies.gleif.search": "query! country limit:int",
    "companies.sec.lookup": "query! limit:int",
    "companies.uk.company": "company_number!",
    "companies.uk.search": "query! limit:int",
    "companies.wikidata.entity": "qid! lang",
    "companies.wikidata.search": "query! lang limit:int",
    "companies.wikipedia.summary": "title! lang",
    "finance.dbnomics.series": "series! last:int",
    "finance.ecb.series": "dataset! key! start end last:int",
    "finance.sec.company": "ticker cik forms limit:int",
    "finance.sec.document": "url!",
    "finance.sec.facts": "ticker cik concept! taxonomy unit forms",
    "finance.sec.fulltext": "query! forms ticker cik start end limit:int",
    "finance.worldbank.indicator": "indicator! country start end last:int",
    "news.feed.official": "name! limit:int",
    "news.feed.read": "url! limit:int",
    "news.gdelt.search": "query! timespan limit:int",
    "news.hn.search": "query! tags sort limit:int",
    "news.hn.stories": "list limit:int",
    "social.bsky.posts": "actor! limit:int",
    "social.bsky.profile": "actor!",
    "social.bsky.thread": "post! depth:int limit:int",
    "social.lemmy.search": "query! sort instance limit:int",
    "social.mastodon.account": "account! instance limit:int",
    "social.mastodon.tag": "tag! instance limit:int",
}
KEY = "fake-key-0123456789"
CIK = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Example Devices Inc."}}
LEI = {"id": "549300G81RQKP7XW2N18", "attributes": {"lei": "549300G81RQKP7XW2N18", "entity": {
    "legalName": {"name": "Example Ops"}, "legalAddress": {"addressLines": ["1 Road"], "city": "Cork", "country": "IE"}}, "registration": {"status": "ISSUED"}}}
POST = {"uri": "at://did:plc:aaaaaaaaaaaaaaaaaaaaaaaa/app.bsky.feed.post/3n4x", "author": {"handle": "bsky.app", "did": "did:plc:a"},
        "record": {"text": "hello", "createdAt": "2026-12-01T00:00:00Z"}, "likeCount": 3}
TOOT = {"id": "1", "url": "https://mastodon.social/@a/1", "visibility": "public", "content": "<p>one &amp;lt;b&amp;gt;</p><p>two</p>",
        "created_at": "2026-12-01T00:00:00Z", "account": {"acct": "a"}, "tags": [{"name": "economics"}]}


def rss(*rows, head=""):
    return ("<rss><channel><title>Feed</title>" + head + "".join(
        f"<item><title>{t}</title><link>{u}</link><pubDate>{w}</pubDate><description>{d}</description></item>" for t, u, w, d in rows)
        + "</channel></rss>").encode()


def snak(value, kind="wikibase-entityid", rank="normal", **qualifiers):
    return {"rank": rank, "mainsnak": {"datavalue": {"type": kind, "value": value}},
            "qualifiers": {p: [{"datavalue": {"type": k, "value": v}}] for p, (k, v) in qualifiers.items()}}


def day(text, precision=11):
    return ("time", {"time": f"+{text}T00:00:00Z", "precision": precision})


CLAIMS = {"P17": [snak({"id": "Q884"})], "P856": [snak("https://www.example.com/kr?a=1", "string")],
          "P571": [snak(day("1970-02-03")[1], "time")], "P414": [snak({"id": "Q495"}, P249=("string", "005930"))],
          "P169": [snak({"id": "Q1"}, P582=day("2020-01-01")), snak({"id": "Q2"})],
          "P1128": [snak({"amount": "+10", "unit": "1"}, "quantity", P585=day("2010-00-00", 9)),
                    snak({"amount": "+20", "unit": "1"}, "quantity", P585=day("2020-00-00", 9))]}


def wikidata(url):
    q = parse_qs(urlsplit(url).query)
    if q["action"] == ["wbsearchentities"]:
        return {"search": [{"id": "Q20718", "label": "Example", "description": "company"}]}
    if q["props"] == ["labels"]:
        return {"entities": {i: {"labels": {"en": {"value": f"name {i}"}}} for i in q["ids"][0].split("|")}}
    return {"entities": {"Q20718": {"id": "Q20718", "labels": {"ko": {"value": "예시전자"}}, "descriptions": {}, "claims": CLAIMS,
                                    "sitelinks": {"kowiki": {"title": "예시전자", "site": "kowiki"}}}}}


def answers():
    """원천마다 짧은 진짜 모양의 답. 앞머리가 긴 것이 먼저 맞는다."""
    uk, sec, api = "https://api.company-information.service.gov.uk", "https://www.sec.gov", "https://data.sec.gov"
    recent = {"form": ["10-K", "8-K"], "filingDate": ["2026-11-01", "2026-10-01"], "reportDate": ["2026-09-30", ""],
              "accessionNumber": ["0000320193-26-000001", "0000320193-26-000002"], "primaryDocument": ["a.htm", "b.htm"]}
    page = rss(("New <![CDATA[<b>rule</b>]]>", "https://example.gov/a?utm_source=x&amp;id=1", "Mon, 28 Dec 2026 05:00:00 GMT", "&lt;p&gt;sum &amp;amp; more&lt;/p&gt;"),
               ("Old", "https://example.gov/b", "Mon, 21 Dec 2026 05:00:00 GMT", ""))
    return {
        f"{uk}/search/companies": {"total_results": 1, "items": [{"company_number": "02557590", "title": "EXAMPLE CHIPS LIMITED"}]},
        f"{uk}/company/02557590": {"company_number": "02557590", "company_name": "EXAMPLE CHIPS LIMITED", "registered_office_address": {"locality": "Exampleton"}},
        f"{uk}/company/02557590/officers": {"active_count": 1, "total_results": 80, "items": [
            {"name": "NOW", "officer_role": "director"}, {"name": "GONE", "resigned_on": "2020-01-01"}]},
        f"{uk}/company/02557590/persons": (404, b"", {}),
        "https://api.gleif.org/api/v1/lei-records": {"meta": {"pagination": {"total": 1}}, "data": [LEI]},
        "https://api.gleif.org/api/v1/lei-records/": {"data": LEI},
        "https://api.gleif.org/api/v1/lei-records/549300G81RQKP7XW2N18/ultimate": (404, b"", {}),
        f"{sec}/files/company_tickers_exchange.json": {"fields": ["cik", "name", "ticker", "exchange"], "data": [
            [1, "Big Semiconductor Co", "ON-P", "NYSE"], [2, "ON Corp", "ON", "Nasdaq"]]},
        f"{sec}/files/company_tickers.json": CIK,
        "https://recherche-entreprises.api.gouv.fr/search": {"total_results": 1, "results": [
            {"siren": "123456789", "nom_complet": "EXEMPLE", "siege": {"adresse": "Lyon"}, "dirigeants": [{"nom": "X", "qualite": "PDG"}]}]},
        "https://ec.europa.eu/taxation_customs/vies/rest-api/ms/IE/vat/6388047V": {"isValid": True, "userError": "VALID", "name": "EXAMPLE IRELAND", "address": "---"},
        "https://www.wikidata.org/w/api.php": wikidata,
        "https://ko.wikipedia.org/api/rest_v1/page/summary/": {"title": "예시전자", "extract": "회사", "content_urls": {"desktop": {"page": "https://ko.wikipedia.org/wiki/예시전자"}}},
        "https://efts.sec.gov/LATEST/search-index": {"hits": {"total": {"value": 399}, "hits": [
            {"_id": "0000320193-26-000001:x.htm", "_source": {"ciks": ["0000320193"], "adsh": "0000320193-26-000001", "form": "10-K", "file_date": "2025-02-01"}}]}},
        f"{api}/submissions/CIK0000320193.json": {"cik": "0000320193", "name": "Example Devices Inc.", "filings": {"recent": recent, "files": [{"name": "old"}]}},
        f"{api}/api/xbrl/companyconcept/CIK0000320193/us-gaap/NetIncomeLoss.json": {"entityName": "Example Devices Inc.", "label": "Net Income", "units": {
            "USD": [{"end": "2026-09-30", "val": 5, "form": "10-K"}, {"end": "2026-06-30", "val": 1, "form": "10-Q"}]}},
        f"{sec}/Archives/": b"<html><head><title>t</title><body><ix:header>hidden</ix:header><p>Item 1. Business</p><script>x()</script></body></html>",
        "https://data-api.ecb.europa.eu/service/data/EXR/": "KEY,FREQ,TIME_PERIOD,OBS_VALUE,TITLE,UNIT\nE.USD,D,2026-12-18,1.07,Dollar,USD\nE.USD,D,2026-12-17,NaN,Dollar,USD\n".encode(),
        "https://api.worldbank.org/v2/country/KR/": [{"page": 1, "pages": 1, "total": 2}, [
            {"countryiso3code": "KOR", "country": {"id": "KR", "value": "Korea"}, "indicator": {"id": "GDP", "value": "GDP"}, "date": d, "value": v}
            for d, v in (("2025", 2), ("2024", 1))]],
        "https://api.db.nomics.world/v22/series/FED/H15/": {"series": {"docs": [{"provider_code": "FED", "dataset_code": "H15", "series_code": "T10",
                                                                           "period": ["2026-12-09", "2026-12-10"], "value": ["NA", 4.93]}]}},
        "https://hn.algolia.com/api/v1/": {"nbHits": 9, "hits": [{"objectID": "77", "title": "Nvidia", "url": "https://example.com/n?a=1"}]},
        "https://hacker-news.firebaseio.com/v0/topstories.json": [1, 2, 3, 4],
        "https://hacker-news.firebaseio.com/v0/item/": {"id": 1, "title": "Top", "url": "https://example.com/t", "time": 1798000000},
        "https://hacker-news.firebaseio.com/v0/item/2.json": None,
        "https://api.gdeltproject.org/api/v2/doc/doc": {"articles": [{"title": "Chips", "url": "https://example.com/c", "domain": "example.com"}]},
        "https://www.federalreserve.gov/feeds/": page, "https://www.sec.gov/news/": page, "https://www.ecb.europa.eu/rss/": page,
        "https://www.bok.or.kr/portal/": page, "https://www.bls.gov/feed/": page,
        "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile": {"did": "did:plc:a", "handle": "bsky.app", "description": "see https://bsky.app/x"},
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed": {"feed": [{"post": POST}, {"post": POST, "reason": {"$type": "app.bsky.feed.defs#reasonRepost"}}]},
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread": {"thread": {"post": POST, "replies": [{"post": POST, "replies": [{"post": POST}]}, {"notFound": True}]}},
        "https://mastodon.social/api/v1/timelines/tag/economics": [TOOT, {**TOOT, "visibility": "unlisted"}],
        "https://mastodon.social/api/v1/accounts/lookup": {"id": "13", "acct": "Gargron"},
        "https://mastodon.social/api/v1/accounts/13/statuses": [TOOT],
        "https://lemmy.world/api/v3/search": {"posts": [{"post": {"id": 5, "name": "chips", "ap_id": "https://lemmy.world/post/5", "body": "b" * 3000}}]},
    }


class Net:
    def __init__(self):
        self.answers, self.log, self.sent = answers(), [], []

    def reply(self, url):
        if url.endswith("/robots.txt") and url not in self.answers:
            return 404, b"", {}
        got = self.answers.get(max((k for k in self.answers if unquote(url).startswith(k)), key=len, default=None), (404, b"", {}))
        got = got(url) if callable(got) else got
        if isinstance(got, Exception):
            raise got
        if isinstance(got, tuple):
            return got
        return 200, got if isinstance(got, bytes) else json.dumps(got).encode(), {}

    def connection(self):
        net = self

        class Conn:
            def __init__(self, ip, host, port, timeout, context=None):
                self.host = host

            def request(self, method, path, headers=None):
                url = f"https://{self.host}{path}"
                net.log.append(url)
                net.sent.append((method, self.host, dict(headers)))
                self.got = net.reply(url)

            def getresponse(self):
                status, body, headers = self.got
                r = mock.Mock(status=status)
                r.getheaders.return_value = list(headers.items())
                r.getheader.side_effect = lambda k, d=None: headers.get(k, d)
                r.read.side_effect = lambda n=-1: body if n < 0 else body[:n]
                return r

            def close(self):
                pass
        return Conn

    def data(self):
        return [u for u in self.log if not u.endswith("/robots.txt")]

    def hosts(self):
        return {urlsplit(u).hostname for u in self.log}


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.net = Net()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = replace(config.load(), store_root=self.root)
        self.paces = []
        pace = lambda host, seconds, *a: self.paces.append((host, seconds))  # noqa: E731
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPANIES_HOUSE", "ACOLLECT"))} | {"COMPANIES_HOUSE_API_KEY": KEY}
        from acollect.providers.news import sources
        for p in (mock.patch.object(transport, "_PinnedHTTPSConnection", self.net.connection()),
                  mock.patch.object(transport, "_PinnedHTTPConnection", mock.Mock(side_effect=AssertionError("http로 나감"))),
                  mock.patch.object(netguard, "_resolve_ips", lambda *a, **k: ["93.184.216.34"]),
                  mock.patch.object(_gate, "_pace", pace), mock.patch.object(sources, "_pace", pace),
                  mock.patch.object(_gate.time, "sleep", lambda s: None), mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(config, "load", lambda *_: self.cfg)):
            p.start()
            self.addCleanup(p.stop)
        self.fresh()

    def fresh(self):
        robots.clear_cache()
        self.net.log.clear()
        self.net.sent.clear()

    def run_(self, pid, options=None, **more):
        o = {**data.inspect(pid)["example"], **more} if options is None else options
        return mcp_server.call("data_run", {"provider": pid, "options": o}, self.cfg, use_store=False)

    def ok(self, pid, options=None, **more):
        out = self.run_(pid, options, **more)
        self.assertIn("data", out, (pid, out))
        return out["data"]

    def failed(self, out, status=verdict.STATUS_TOOL_ERROR, error="unavailable"):
        self.assertEqual((out.get("ok"), out.get("result_status"), out.get("error")), (False, status, error), out)
        self.assertTrue(out["message"])
        return out["message"]


def policy_of(pid):
    return data.inspect(pid)["policy"]


def default_server(pid):
    return {"social.mastodon.tag": "mastodon.social", "social.mastodon.account": "mastodon.social", "social.lemmy.search": "lemmy.world",
            "news.feed.read": "www.federalreserve.gov"}.get(pid)


def expected_hosts(pid):
    server = default_server(pid)
    return {server} if server else {h.replace("{언어}", "ko") for h in policy_of(pid)["hosts"]}


class Listed(Base):
    def test_names_and_inputs_are_the_promised_ones(self):
        got = {p["id"]: p for c in ("companies", "finance", "news", "social") for p in data.discover("", c)}
        self.assertEqual(set(got), set(CONTRACT))
        self.assertEqual(len(data.discover()), 34)
        for pid, text in CONTRACT.items():
            spec = data.inspect(pid)
            have = {k: (v["type"], v["required"]) for k, v in spec["inputs"].items()}
            want = {w.split(":")[0].rstrip("!"): ("integer" if w.endswith(":int") else "string", "!" in w) for w in text.split()}
            self.assertEqual(have, want, pid)
            self.assertEqual((spec["cost"], spec["category"]), ("free", pid.split(".")[0]))

    def test_policy_says_where_it_goes_and_whether_robots_is_read(self):
        for pid in CONTRACT:
            for k in ("auth", "rate", "min_interval", "hosts", "robots_checked", "robots", "data_license", "fulltext", "source"):
                self.assertIn(k, policy_of(pid), pid)

    def test_inspect_through_the_door_keeps_addresses(self):
        for pid in CONTRACT:
            blob = json.dumps(mcp_server.call("data_inspect", {"provider": pid}, self.cfg, use_store=False), ensure_ascii=False)
            self.assertNotIn("잘못된 주소", blob, pid)
            self.assertNotIn("[링크", blob, pid)


class Every(Base):
    """28개 모두에 같은 물음을 던진다."""

    def test_example_gives_data_from_named_hosts_only(self):
        for pid in CONTRACT:
            with self.subTest(pid):
                self.fresh()
                got = self.ok(pid)
                rows = next((got[k] for k in ("results", "observations", "filings") if k in got), got)
                self.assertTrue(rows)
                self.assertLessEqual(self.net.hosts(), expected_hosts(pid))
                checked = expected_hosts(pid) if default_server(pid) or pid == "news.feed.official" else set(policy_of(pid)["robots_checked"])
                asked = {urlsplit(u).hostname for u in self.net.log if u.endswith("/robots.txt")}
                self.assertEqual(asked, checked & self.net.hosts())
                for method, host, headers in self.net.sent:
                    self.assertEqual((method, headers["User-Agent"]), ("GET", robots.DEFAULT_USER_AGENT))
                    self.assertNotIn("@", json.dumps(headers))
                    self.assertEqual("Authorization" in headers, pid.startswith("companies.uk."))
                blob = json.dumps(got, ensure_ascii=False)
                self.assertNotIn(KEY, blob)
                self.assertNotIn("잘못된 주소", blob)

    def test_both_doors_answer_the_same(self):
        for pid in CONTRACT:
            example = json.dumps(data.inspect(pid)["example"], ensure_ascii=False)
            rc, out = cli.run(["data", "run", pid, "--options", example])
            self.assertEqual((rc, out), (0, self.run_(pid)), pid)

    def test_refusal_is_asked_once_and_reported(self):
        for pid in CONTRACT:
            for code in (401, 402, 403, 407, 429):
                with self.subTest(pid=pid, code=code):
                    self.net.answers = {"https://": (code, b"", {"Retry-After": "1"})}
                    self.fresh()
                    said = self.failed(self.run_(pid), verdict.STATUS_BLOCKED, "refused")
                    self.assertIn(f"HTTP {code}", said)
                    self.assertEqual(len(self.net.data()), 1)
        self.assertEqual(cli.run(["data", "run", "news.hn.search", "--options", '{"query":"x"}'])[0], 4)

    def test_robots_that_forbids_stops_before_the_data(self):
        for pid in CONTRACT:
            self.net.answers = answers() | {f"https://{h}/robots.txt": (200, b"User-agent: *\nDisallow: /", {}) for h in expected_hosts(pid)}
            self.fresh()
            out = self.run_(pid)
            if policy_of(pid)["robots_checked"]:
                self.failed(out, verdict.STATUS_BLOCKED, "robots_disallow")
                self.assertEqual([u for u in self.net.data() if urlsplit(u).hostname != "data.sec.gov"], [], pid)
            else:
                self.assertIn("data", out, pid)

    def test_moved_to_another_host_is_not_followed(self):
        for pid in CONTRACT:
            self.net.answers = {"https://": (302, b"", {"Location": "https://elsewhere.example/x"})} | {
                f"https://{h}/robots.txt": (404, b"", {}) for h in expected_hosts(pid)}
            self.fresh()
            self.failed(self.run_(pid), verdict.STATUS_BLOCKED, "denied")
            self.assertNotIn("elsewhere.example", self.net.hosts(), pid)
            if policy_of(pid)["robots_checked"]:
                self.net.answers = answers() | {f"https://{h}/robots.txt": (301, b"", {"Location": "https://elsewhere.example/r"}) for h in expected_hosts(pid)}
                self.fresh()
                self.failed(self.run_(pid), verdict.STATUS_BLOCKED, "denied")
                self.assertNotIn("elsewhere.example", self.net.hosts(), pid)

    def test_forbidden_sites_of_the_settings_are_never_asked(self):
        for pid in CONTRACT:
            self.cfg.deny_hosts = sorted(expected_hosts(pid))
            self.fresh()
            self.failed(self.run_(pid), verdict.STATUS_BLOCKED, "denied")
            self.assertEqual(self.net.log, [], pid)

    def test_size_limit_is_a_failure_not_a_cut_answer(self):
        self.cfg.max_bytes = 5
        with mock.patch.object(feeds, "MAX_BYTES", 5):
            for pid in CONTRACT:
                self.fresh()
                self.assertIn("5바이트를 넘", self.failed(self.run_(pid)))
                self.assertEqual(len(self.net.data()), 1, pid)

    def test_server_error_and_lost_connection_are_retried_three_times(self):
        for pid in CONTRACT:
            tries = 1 if pid.startswith("news.feed.") else 3  # 피드 문은 다시 묻지 않는다
            for answer, kind in (((500, b"", {}), "server"), (ConnectionResetError("x"), "network"), (transport.http.client.BadStatusLine("x"), "network")):
                self.net.answers = {"https://": answer} | {f"https://{h}/robots.txt": (404, b"", {}) for h in expected_hosts(pid)}
                self.fresh()
                self.assertIn(f"{kind}:", self.failed(self.run_(pid)))
                self.assertEqual(len(self.net.data()), tries, pid)

    def test_no_provider_asks_again_when_told_to_wait(self):
        """공급자 전부: 429, 503, Retry-After가 온 답은 한 번만 묻고, 상태와 헤더 글자가 결과에 남는다."""
        for pid in CONTRACT:
            for status in (429, 503, 500):
                self.net.answers = {"https://": (status, b"", {"Retry-After": "Fri, 01 Jan 2100 00:00:00 GMT"})} | {f"https://{h}/robots.txt": (404, b"", {}) for h in expected_hosts(pid)}
                self.fresh()
                out = self.run_(pid)
                self.assertEqual((out["ok"], out["http_status"], out["retry_after"], len(self.net.data())), (False, status, ["Fri, 01 Jan 2100 00:00:00 GMT"], 1), (pid, status))

    def test_nonsense_is_a_failure_never_an_empty_answer(self):
        zero = {("news.gdelt.search", b"{}"), ("social.mastodon.tag", b"[]")}  # 이 둘은 원천이 0건을 그렇게 준다
        for pid in CONTRACT:
            for body in (b"", b"<html>Sorry, try later</html>", b"[]", b"{}", b"null", b'"x"', b"[1]", b'{"error": "x"}', b"\xff\xfe", b"[" * 5000):
                if pid == "finance.sec.document" and body.strip():
                    continue  # 어떤 글이든 문서다
                self.net.answers = {"https://": (200, body, {})} | {f"https://{h}/robots.txt": (404, b"", {}) for h in expected_hosts(pid)}
                self.fresh()
                out = self.run_(pid)
                if (pid, body) in zero:
                    self.assertEqual(out["data"]["results"], [])
                else:
                    self.failed(out)
        self.assertEqual(cli.run(["data", "run", "news.hn.search", "--options", '{"query":"x"}'])[0], 5)

    def test_no_shape_of_answer_breaks_the_tool(self):
        """답의 칸을 하나씩 빼거나 다른 것으로 바꾼다. 결과나 까닭 있는 실패여야 하고 예외가 새면 안 된다."""
        def spots(x, path=()):
            for k in (list(x) if isinstance(x, dict) else range(len(x)) if isinstance(x, list) else ()):
                yield (*path, k)
                yield from spots(x[k], (*path, k))
        count = 0
        for pid in CONTRACT:
            self.net.answers = answers()
            self.fresh()
            self.run_(pid)
            for url in dict.fromkeys(self.net.data()):
                status, body, _ = Net.reply(self.net, url)
                if status != 200 or body[:1] not in b"{[":
                    continue
                whole = json.loads(body)
                for path in list(spots(whole)):
                    for new in (None, 7, "x", [], {}, [None], "빼기"):
                        broken = copy.deepcopy(whole)
                        at = broken
                        for k in path[:-1]:
                            at = at[k]
                        if new == "빼기":
                            del at[path[-1]]
                        else:
                            at[path[-1]] = new
                        self.net.answers = answers() | {unquote(url): broken}
                        out = self.run_(pid)
                        self.assertTrue("data" in out or (out["ok"] is False and out["error"] in ("unavailable", "refused")), (pid, path, new, out))
                        count += 1
        self.assertGreater(count, 1500)

    def test_nothing_is_written_to_history(self):
        for pid in CONTRACT:
            mcp_server.call("data_run", {"provider": pid, "options": data.inspect(pid)["example"]}, self.cfg)
        with contextlib.closing(sqlite3.connect(self.root / "meta.sqlite")) as db:
            for table in ("items", "feed_seen", "feed_checked"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))


class Gate(Base):
    def test_recovers_after_one_server_error(self):
        seen = iter([(502, b"", {}), ConnectionResetError("x")])
        good = answers()["https://hn.algolia.com/api/v1/"]
        self.net.answers["https://hn.algolia.com/api/v1/"] = lambda url: next(seen, good)
        self.assertEqual(self.ok("news.hn.search")["total"], 9)
        self.assertEqual(len(self.net.data()), 3)

    def test_retry_stops_at_the_deadline(self):
        with mock.patch.object(_gate, "DEADLINE", 0):
            self.net.answers["https://hn.algolia.com/"] = self.net.answers["https://hn.algolia.com/api/v1/"] = (500, b"", {})
            self.failed(self.run_("news.hn.search"))
        self.assertEqual(len(self.net.data()), 1)

    def test_cut_off_answer_is_not_taken(self):
        self.net.answers["https://www.sec.gov/Archives/"] = (200, b"<html><p>half", {"Content-Length": "900"})
        self.assertIn("도중에 끊김", self.failed(self.run_("finance.sec.document")))

    def test_missing_is_not_found_and_other_codes_are_failures(self):
        body = json.dumps(answers()["https://hn.algolia.com/api/v1/"]).encode()
        for code, kind in ((206, "bad_response"), (404, "not_found"), (410, "not_found"), (400, "bad_request"), (422, "bad_request"), (204, "bad_response"), (304, "bad_response")):
            self.net.answers["https://hn.algolia.com/api/v1/"] = (code, body, {})
            self.assertIn(kind, self.failed(self.run_("news.hn.search")))

    def test_only_https_port_443_and_named_host(self):
        source = {"hosts": ("a.example",), "robots_checked": (), "min_interval": 0}
        for url in ("http://a.example/", "http://a.example:443/", "https://a.example:8443/", "https://b.example/", "https://a.example.b.example/", "nonsense"):
            with self.assertRaises(_gate.policy.Denied):
                _gate.fetch(source, url)
        with self.assertRaises(_gate.policy.Denied):
            _gate.fetch(source, "https://a.example/", server="c.example")
        self.assertEqual(self.net.log, [])

    def test_waits_between_calls_as_the_source_asks(self):
        self.ok("news.gdelt.search")
        self.ok("companies.gleif.search")
        self.assertEqual(self.paces, [("api.gdeltproject.org", 5.5), ("api.gleif.org", 1.0)])

    def test_sec_refusal_points_to_the_official_guide(self):
        self.net.answers["https://data.sec.gov/"] = self.net.answers["https://data.sec.gov/submissions/CIK0000320193.json"] = (403, b"", {})
        self.assertIn("accessing-edgar-data", self.run_("finance.sec.company", {"cik": "320193"})["hint"])

    def test_settings_of_the_call_are_used_not_the_defaults(self):
        strict = replace(self.cfg, deny_hosts=["algolia.com"])
        out = mcp_server.call("data_run", {"provider": "news.hn.search", "options": {"query": "x"}}, strict, use_store=False)
        self.failed(out, verdict.STATUS_BLOCKED, "denied")
        self.ok("news.hn.search")

    def test_settings_do_not_leak_to_the_next_call(self):
        self.ok("news.hn.search")
        self.assertIsNone(_gate._cfg.get())


class KeyNeeded(Base):
    def test_without_key_nothing_is_sent(self):
        for value in ("", "  "):
            with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_API_KEY": value}):
                for pid in ("companies.uk.search", "companies.uk.company"):
                    self.assertIn("열쇠 필요", self.failed(self.run_(pid), verdict.STATUS_BLOCKED, "key_required"))
        self.assertEqual(self.net.log, [])

    def test_key_from_a_file_and_unreadable_file(self):
        path = self.root / "k"
        path.write_text(KEY + "\n")
        with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_API_KEY": "", "COMPANIES_HOUSE_API_KEY_FILE": str(path)}):
            self.ok("companies.uk.search")
        with mock.patch.dict(os.environ, {"COMPANIES_HOUSE_API_KEY": "", "COMPANIES_HOUSE_API_KEY_FILE": str(path) + "x"}):
            self.failed(self.run_("companies.uk.search"), verdict.STATUS_BLOCKED, "key_required")

    def test_key_goes_nowhere_else(self):
        self.ok("companies.uk.company")
        self.assertEqual({h for _, h, x in self.net.sent if "Authorization" in x}, {"api.company-information.service.gov.uk"})
        for answer in ({"items": [{"title": KEY}]}, (403, KEY.encode(), {}), (400, KEY.encode(), {}), KEY.encode()):
            self.net.answers["https://api.company-information.service.gov.uk/search/companies"] = answer
            out = self.run_("companies.uk.search")
            self.assertIs(out["ok"], False)
            self.assertNotIn(KEY, json.dumps(out, ensure_ascii=False))


class BadInput(Base):
    CASES = [
        ("companies.uk.company", {"company_number": "../../x"}), ("companies.uk.company", {"company_number": "123456789"}),
        ("companies.gleif.search", {"query": "x", "country": "KOR"}), ("companies.gleif.record", {"lei": "549300G81RQKP7XW2N1"}),
        ("companies.gleif.record", {"lei": "549300G81RQKP7XW2N18/x"}), ("companies.eu.vat", {"vat": "US123456"}), ("companies.eu.vat", {"vat": "IE1/../2"}),
        ("companies.wikidata.entity", {"qid": "P31"}), ("companies.wikidata.search", {"query": "x", "lang": "en.evil.com/"}),
        ("companies.wikipedia.summary", {"title": "a/../b"}), ("companies.wikipedia.summary", {"title": ".."}),
        ("companies.wikipedia.summary", {"title": "Special:Export"}), ("companies.wikipedia.summary", {"title": "x", "lang": "evil.com#"}),
        ("finance.sec.company", {}), ("finance.sec.company", {"cik": "12a"}), ("finance.sec.company", {"ticker": "a/b"}),
        ("finance.sec.facts", {"cik": "1", "concept": "../x"}), ("finance.sec.facts", {"cik": "1", "concept": "A", "taxonomy": "a/b"}),
        ("finance.sec.fulltext", {"query": "x", "start": "2025-13-01"}), ("finance.sec.fulltext", {"query": "x", "end": "yesterday"}),
        ("finance.sec.fulltext", {"query": "x", "forms": "10-K&q=1"}),
        *(("finance.sec.document", {"url": u}) for u in ("http://www.sec.gov/a", "https://www.sec.gov.evil.com/a", "https://evil.com/www.sec.gov",
                                                         "https://x@www.sec.gov/a", "https://www.sec.gov:444/a", "www.sec.gov/a")),
        ("finance.ecb.series", {"dataset": "..", "key": "x"}), ("finance.ecb.series", {"dataset": "EXR", "key": "a/b"}),
        ("finance.ecb.series", {"dataset": "EXR", "key": "a", "start": "2026-1"}), ("finance.worldbank.indicator", {"indicator": "x?y"}),
        ("finance.worldbank.indicator", {"indicator": "x", "country": "../x"}), ("finance.worldbank.indicator", {"indicator": "x", "start": "2020-01"}),
        ("finance.dbnomics.series", {"series": "FED/H15"}), ("finance.dbnomics.series", {"series": "FED/../X"}),
        ("news.hn.search", {"query": "x", "sort": "new"}), ("news.hn.search", {"query": "x", "tags": "a&b"}), ("news.hn.stories", {"list": "job"}),
        ("news.gdelt.search", {"query": "x", "timespan": "1y"}), ("news.gdelt.search", {"query": "x", "timespan": "0d"}),
        ("news.feed.read", {"url": "http://example.gov/feed"}), ("news.feed.read", {"url": "file:///etc/passwd"}), ("news.feed.official", {"name": "cnn"}),
        ("social.bsky.profile", {"actor": "not a handle"}), ("social.bsky.posts", {"actor": "x&y.com"}), ("social.bsky.thread", {"post": "https://evil.com/profile/a.b/post/1"}),
        ("social.bsky.thread", {"post": "at://a.b/app.bsky.graph.list/1"}), ("social.mastodon.tag", {"tag": "a/b"}), ("social.mastodon.account", {"account": "a/../b"}),
        *(("social.lemmy.search", {"query": "x", "instance": h}) for h in ("localhost", "127.0.0.1", "a.local", "a.b:8080", "https://a.b", "a.b/c", "x@a.b", "a.internal")),
        ("social.lemmy.search", {"query": "x", "sort": "Best"}),
    ]

    def test_refused_before_anything_is_sent(self):
        for pid, options in self.CASES:
            self.failed(self.run_(pid, options), error="invalid_args")
        self.assertEqual(self.net.log, [])

    def test_empty_or_wrong_type_in_every_required_input(self):
        for pid, text in CONTRACT.items():
            for name in (w.split(":")[0][:-1] for w in text.split() if "!" in w):
                for bad in ("", "  ", None, [], {"a": 1}, True):
                    self.failed(self.run_(pid, **{name: bad}), error="invalid_args")
        self.assertEqual(self.net.log, [])

    def test_unknown_and_missing_inputs(self):
        for pid, text in CONTRACT.items():
            self.failed(self.run_(pid, bogus=1))
            if "!" in text:
                self.failed(self.run_(pid, {}))
        self.assertEqual(self.net.log, [])


class Companies(Base):
    def test_uk_company_tells_what_was_not_seen(self):
        c = self.ok("companies.uk.company", {"company_number": "2557590"})
        self.assertEqual([x["name"] for x in c["officers"]], ["NOW"])
        self.assertEqual((c["officers_active"], c["officers_note"]), (1, "전체 80명 가운데 2명까지만 봄"))
        self.assertEqual((c["significant_control"], c["significant_control_note"]), (None, "등기에 이 목록이 없음"))
        self.net.answers["https://api.company-information.service.gov.uk/company/02557590/officers"] = (500, b"", {})
        self.failed(self.run_("companies.uk.company"))

    def test_gleif_parents(self):
        r = self.ok("companies.gleif.record")
        self.assertEqual((r["name"], r["direct_parent"]["lei"], r["ultimate_parent"], r["legal_address"]), ("Example Ops", LEI["id"], None, "1 Road, Cork, IE"))
        self.net.answers["https://api.gleif.org/api/v1/lei-records/549300G81RQKP7XW2N18/ultimate"] = (503, b"", {})
        self.failed(self.run_("companies.gleif.record"))

    def test_sec_exact_ticker_first(self):
        got = self.ok("companies.sec.lookup", {"query": "on"})["results"]
        self.assertEqual([(x["ticker"], x["cik"]) for x in got], [("ON", "0000000002"), ("ON-P", "0000000001")])
        self.assertEqual(self.ok("companies.sec.lookup", {"query": "zzz"})["results"], [])
        self.net.answers["https://www.sec.gov/files/company_tickers_exchange.json"] = {"fields": ["cik", "name", "ticker", "exchange"], "data": []}
        self.failed(self.run_("companies.sec.lookup"))

    def test_vat_unknown_is_not_invalid(self):
        url = "https://ec.europa.eu/taxation_customs/vies/rest-api/ms/IE/vat/6388047V"
        self.assertEqual((self.ok("companies.eu.vat")["valid"], self.ok("companies.eu.vat")["address"]), (True, None))
        self.net.answers[url] = {"isValid": False, "userError": "INVALID"}
        self.assertIs(self.ok("companies.eu.vat", {"vat": "ie 6388047-v"})["valid"], False)
        for broken in ({"isValid": False, "userError": "MS_UNAVAILABLE"}, {"isValid": False, "userError": "VALID"}, {"userError": "INVALID"}, {"isValid": False}):
            self.net.answers[url] = broken
            self.failed(self.run_("companies.eu.vat"))
        self.net.answers["https://ec.europa.eu/taxation_customs/vies/rest-api/ms/EL/vat/094014201"] = {"isValid": True, "userError": "VALID"}
        self.assertEqual(self.ok("companies.eu.vat", {"vat": "GR094014201"})["vat"], "EL094014201")

    def test_french_company(self):
        self.assertEqual(self.ok("companies.fr.search")["results"][0]["officers"], ["X (PDG)"])

    def test_wikidata_profile(self):
        e = self.ok("companies.wikidata.entity")
        self.assertEqual((e["label"], e["founded"], e["links"]), ("예시전자", "1970-02-03", ["https://www.example.com/kr?a=1"]))
        self.assertEqual((e["exchange"][0]["ticker"], e["exchange"][0]["label"], e["ceo"]["qid"]), ("005930", "name Q495", "Q2"))
        self.assertEqual((e["employees"]["amount"], e["employees"]["as_of"]), ("20", "2020"))

    def test_wikidata_errors(self):
        url = "https://www.wikidata.org/w/api.php"
        self.net.answers[url] = {"error": {"code": "ratelimited"}}
        self.failed(self.run_("companies.wikidata.search"), verdict.STATUS_BLOCKED, "refused")
        for answer, kind in (({"error": {"code": "maxlag"}}, "server"), ({"error": {"code": "badvalue"}}, "bad_request")):
            self.net.answers[url] = answer
            self.assertIn(kind, self.failed(self.run_("companies.wikidata.search")))
        self.net.answers[url] = {"entities": {"Q20718": {"id": "Q20718", "missing": True}}}
        self.assertIn("not_found", self.failed(self.run_("companies.wikidata.entity")))

    def test_wikipedia_moves_within_its_own_host(self):
        self.net.answers["https://ko.wikipedia.org/api/rest_v1/page/summary/옛_이름"] = (302, b"", {"Location": "%EC%82%BC"})
        s = self.ok("companies.wikipedia.summary", {"title": "옛 이름", "lang": "KO"})
        self.assertEqual((s["title"], s["url"]), ("예시전자", "https://ko.wikipedia.org/wiki/예시전자"))


class Finance(Base):
    def test_sec_company(self):
        c = self.ok("finance.sec.company")
        self.assertEqual([f["url"] for f in c["filings"]], ["https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/a.htm"])
        self.assertEqual((c["searched_back_to"], c["older_filings_not_searched"]), ("2026-10-01", True))
        self.assertEqual(len(self.ok("finance.sec.company", {"cik": "320193", "limit": 1})["filings"]), 1)
        broken = copy.deepcopy(self.net.answers["https://data.sec.gov/submissions/CIK0000320193.json"])
        broken["filings"]["recent"]["filingDate"].pop()
        self.net.answers["https://data.sec.gov/submissions/CIK0000320193.json"] = broken
        self.failed(self.run_("finance.sec.company"))

    def test_unknown_ticker(self):
        self.assertIn("SEC 목록에 없는 티커", self.failed(self.run_("finance.sec.company", {"ticker": "ZZZZ"})))
        self.assertEqual(len(self.net.data()), 1)

    def test_sec_facts(self):
        f = self.ok("finance.sec.facts")
        self.assertEqual((f["unit"], [x["value"] for x in f["observations"]]), ("USD", [5]))
        self.assertIn("있는 단위: USD", self.failed(self.run_("finance.sec.facts", unit="EUR")))

    def test_sec_fulltext(self):
        r = self.ok("finance.sec.fulltext", ticker="aapl")
        self.assertEqual((r["total"], r["results"][0]["url"]), (399, "https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/x.htm"))
        q = parse_qs(urlsplit(self.net.data()[-1]).query)
        self.assertEqual((q["ciks"], q["startdt"], q["enddt"], q["forms"]), (["0000320193"], ["2025-01-01"], ["2025-03-01"], ["10-K"]))

    def test_sec_document(self):
        d = self.ok("finance.sec.document")
        self.assertEqual((d["text"], d["truncated"]), ("Item 1. Business", False))
        for body in (b"%PDF-1.7 x", b"PK\x03\x04\x00\x00", b"<html><body> </body></html>"):
            self.net.answers["https://www.sec.gov/Archives/"] = body
            self.failed(self.run_("finance.sec.document"))
        self.net.answers["https://www.sec.gov/Archives/"] = b"plain <TYPE>10-K text"
        self.assertIn("<TYPE>", self.ok("finance.sec.document", {"url": "https://www.sec.gov/Archives/edgar/data/1/x.txt"})["text"])

    def test_series(self):
        e = self.ok("finance.ecb.series")
        self.assertEqual((e["id"], e["count"], e["observations"]), ("E.USD", 2, [{"period": "2026-12-17", "value": None}, {"period": "2026-12-18", "value": 1.07}]))
        w = self.ok("finance.worldbank.indicator", last=1)
        self.assertEqual((w["id"], w["observations"]), ("KOR:GDP", [{"period": "2025", "value": 2}]))
        d = self.ok("finance.dbnomics.series")
        self.assertEqual((d["id"], [x["value"] for x in d["observations"]]), ("FED/H15/T10", [None, 4.93]))

    def test_several_series_are_not_mixed_into_one(self):
        self.net.answers["https://data-api.ecb.europa.eu/service/data/EXR/"] = (
            b"KEY,TIME_PERIOD,OBS_VALUE,TITLE\nA,2024,1,a\nA,2025,2,a\nB,2024,3,b\nB,2025,4,b\n")
        r = self.ok("finance.ecb.series", {"dataset": "EXR", "key": "D..EUR", "last": 1})
        self.assertEqual((r["id"], r["series_count"], [(x["series"], x["value"]) for x in r["observations"]]), (None, 2, [("A", 2.0), ("B", 4.0)]))

    def test_series_without_values_say_why(self):
        self.net.answers["https://data-api.ecb.europa.eu/service/data/EXR/"] = b"KEY,TIME_PERIOD,OBS_VALUE\n"
        self.assertIn("관측값 없음", self.failed(self.run_("finance.ecb.series")))
        url = "https://api.worldbank.org/v2/country/KR/"
        for answer, word in (([{"message": [{"id": "120", "key": "Invalid value", "value": "bad indicator"}]}], "bad indicator"),
                             ([{"pages": 0, "total": 0}, None], "관측값 없음"), ([{"pages": 3, "total": 50000}, [1]], "50000개")):
            self.net.answers[url] = answer
            self.assertIn(word, self.failed(self.run_("finance.worldbank.indicator")))
        self.net.answers["https://api.db.nomics.world/v22/series/FED/H15/"] = {"series": {"docs": []}}
        self.assertIn("없는 계열", self.failed(self.run_("finance.dbnomics.series")))


class News(Base):
    def test_hacker_news(self):
        r = self.ok("news.hn.search", sort="date")["results"][0]
        self.assertIn("/search_by_date?", self.net.log[-1])
        self.assertEqual((r["url"], r["self"]), ("https://example.com/n?a=1", "https://news.ycombinator.com/item?id=77"))
        s = self.ok("news.hn.stories")
        self.assertEqual((len(s["results"]), s["deleted"], s["results"][0]["created"]), (2, 1, "2026-12-23T04:26:40Z"))

    def test_gdelt_note_is_a_failure(self):
        self.net.answers["https://api.gdeltproject.org/api/v2/doc/doc"] = b"Your query was too short or too long."
        self.assertIn("too short", self.failed(self.run_("news.gdelt.search")))

    def test_feed(self):
        r = self.ok("news.feed.read", limit=1)
        self.assertEqual((r["feed_title"], r["received"], len(r["results"])), ("Feed", 2, 1))
        self.assertEqual(r["results"][0], {"title": "New <b>rule</b>", "url": "https://example.gov/a?id=1", "published": "2026-12-28T05:00:00Z", "summary": "sum & more"})

    def test_five_official_feeds(self):
        for name, host in (("fed-press", "www.federalreserve.gov"), ("sec-press", "www.sec.gov"), ("ecb-press", "www.ecb.europa.eu"),
                           ("bok-news", "www.bok.or.kr"), ("bls-latest", "www.bls.gov")):
            self.fresh()
            self.assertEqual(len(self.ok("news.feed.official", {"name": name})["results"]), 2)
            self.assertEqual(self.net.hosts(), {host})

    def test_news_sites_are_never_opened(self):
        for host in ("www.reuters.com", "feeds.bloomberg.com", "finance.yahoo.com", "fnguide.com"):
            self.failed(self.run_("news.feed.read", {"url": f"https://{host}/rss"}), verdict.STATUS_BLOCKED, "denied")
        for pid, more in (("social.mastodon.tag", {"tag": "x"}), ("social.lemmy.search", {"query": "x"})):
            self.failed(self.run_(pid, {**more, "instance": "www.reuters.com"}), verdict.STATUS_BLOCKED, "denied")
        self.assertEqual(self.net.log, [])

    def test_feed_kinds(self):
        rdf = ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">'
               '<channel><title>R</title></channel><item><title>a</title><link>https://e.gov/1</link><dc:date>2026-12-01</dc:date></item></rdf:RDF>')
        atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title><entry><title/><link href="https://e.gov/2"/><id>2</id>'
                '<updated>2026-12-02T00:00:00Z</updated><content>words</content></entry></feed>')
        for body, title, url in ((rdf, "R", "https://e.gov/1"), (atom, "A", "https://e.gov/2")):
            self.net.answers["https://www.federalreserve.gov/feeds/"] = body.encode()
            r = self.ok("news.feed.read")
            self.assertEqual((r["feed_title"], [x["url"] for x in r["results"]]), (title, [url]))
        self.net.answers["https://www.federalreserve.gov/feeds/"] = b"<!DOCTYPE x><rss/>"
        self.assertIn("DOCTYPE", self.failed(self.run_("news.feed.read")))
        self.net.answers["https://www.federalreserve.gov/feeds/"] = (404, b"", {})
        self.assertIn("not_found", self.failed(self.run_("news.feed.read")))


class Social(Base):
    def test_bluesky(self):
        self.assertEqual([x["repost"] for x in self.ok("social.bsky.posts")["results"]], [False, True])
        t = self.ok("social.bsky.thread", {"post": "https://bsky.app/profile/bsky.app/post/3n4x", "limit": 1})
        self.assertEqual((t["replies_received"], len(t["replies"]), t["post"]["url"]), (2, 1, "https://bsky.app/profile/bsky.app/post/3n4x"))
        self.assertEqual(parse_qs(urlsplit(self.net.log[-1]).query)["uri"], ["at://bsky.app/app.bsky.feed.post/3n4x"])
        url = "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread"
        self.net.answers[url] = {"thread": {"blocked": True}}
        self.failed(self.run_("social.bsky.thread"), verdict.STATUS_BLOCKED, "refused")
        self.net.answers[url] = {"thread": {"notFound": True}}
        self.assertIn("not_found", self.failed(self.run_("social.bsky.thread")))

    def test_mastodon_public_only_and_text(self):
        r = self.ok("social.mastodon.tag", {"tag": "#economics"})
        self.assertEqual((r["not_public"], [x["text"] for x in r["results"]]), (1, ["one &lt;b&gt;\ntwo"]))
        self.net.answers["https://mastodon.social/api/v1/accounts/lookup"] = {"id": "../x"}
        self.failed(self.run_("social.mastodon.account"))

    def test_chosen_server_only(self):
        self.net.answers["https://lemmy.example/api/v3/search"] = {"posts": []}
        self.assertEqual(self.ok("social.lemmy.search", instance="Lemmy.example"), {"instance": "lemmy.example", "results": []})
        self.assertEqual(self.net.hosts(), {"lemmy.example"})

    def test_lemmy(self):
        p = self.ok("social.lemmy.search")["results"][0]
        self.assertEqual((p["self"], len(p["text"])), ("https://lemmy.world/post/5", 1000))


if __name__ == "__main__":
    unittest.main()
