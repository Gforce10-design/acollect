"""통합 피드. 네트워크는 연결 자리(_PinnedHTTPSConnection)에서 바꿔 나간 요청을 모두 적는다."""
import asyncio, contextlib, io, json, sqlite3, sys, tempfile, unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from acollect import cli, config, feeds, mcp_server, netguard, robots, transport  # noqa: E402
from acollect.store import Store  # noqa: E402

T0 = datetime(2026, 12, 28, 6, 0, 30, tzinfo=timezone.utc)
RSS_HOSTS = {"www.federalreserve.gov": "fed", "www.sec.gov": "sec", "www.ecb.europa.eu": "ecb", "www.bls.gov": "bls"}


def ago(**kw):
    return T0 - timedelta(**kw)


def rss(*rows):
    items = "".join(f"<item><title>{t}</title><link>https://example.gov/{g}</link><guid>{g}</guid>"
                    + (f"<pubDate>{w if isinstance(w, str) else format_datetime(w)}</pubDate>" if w else "") + "</item>" for g, t, w in rows)
    return f"<rss><channel>{items}</channel></rss>".encode()


def post(n, actor, when, link=None, reposted=None):
    e = {"post": {"uri": f"at://x/{n}", "author": {"handle": actor}, "indexedAt": when.isoformat(),
                  "record": {"text": f"글 {n}", "createdAt": when.isoformat(),
                             **({"embed": {"external": {"uri": link}}} if link else {})}}}
    return e | ({"reason": {"indexedAt": reposted.isoformat()}} if reposted else {})


class Net:
    """가짜 바깥. answers: 주소 앞머리 → (상태, 본문, 머리글) 또는 함수(path)."""

    def __init__(self):
        self.log, self.answers, self.now = [], {}, T0
        old = ago(days=30)
        for host, s in RSS_HOSTS.items():
            self.answers[f"https://{host}/"] = (200, rss((f"{s}1", f"{s} news", ago(minutes=20)), (f"{s}0", f"{s} old", old)), {})
        for n in ("cpi", "empsit", "ppi", "bls_latest"):
            self.answers[f"https://www.bls.gov/feed/{n}.rss"] = (200, rss((n, f"bls {n}", ago(minutes=30)), (n + "0", "old", old)), {})
        self.posts = {a: [{"feed": [post(s + "1", a, ago(minutes=10), f"https://{h}/{s}1"), post(s + "0", a, old)]}]
                      for (s, a), h in zip(feeds.BSKY.items(), feeds.SHORT_HOSTS)}
        self.answers["https://public.api.bsky.app/"] = self.bsky
        for h in feeds.SHORT_HOSTS:
            self.answers[f"https://{h}/"] = (301, b"", {"Location": "https://www.reuters.com/a?utm_source=x&id=1"})

    def bsky(self, path):
        q = parse_qs(urlsplit(path).query)
        pages = self.posts[q["actor"][0]]
        at = int(q.get("cursor", ["0"])[0])
        return 200, json.dumps(pages[at]).encode(), {}

    def answer(self, method, url):
        self.log.append((method, url))
        if url.endswith("/robots.txt") and url not in self.answers:
            return 404, b"", {}
        got = self.answers[max((k for k in self.answers if url.startswith(k)), key=len)]
        if isinstance(got, Exception):
            raise got
        return got(url) if callable(got) else got

    def connection(self):
        net = self

        class Conn:
            def __init__(self, ip, host, port, timeout, context=None):
                self.host = host

            def request(self, method, path, headers=None):
                self.got = net.answer(method, f"https://{self.host}{path}")

            def getresponse(self):
                status, body, headers = self.got
                r = mock.Mock(status=status)
                r.getheaders.return_value = list(headers.items())
                r.getheader.side_effect = lambda k, d=None: headers.get(k, d)
                r.read.side_effect = lambda n=-1: body
                return r

            def close(self):
                pass
        return Conn


class Base(unittest.TestCase):
    def setUp(self):
        self.net = Net()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = replace(config.load(), store_root=Path(tmp.name))
        robots.clear_cache()
        for p in (mock.patch.object(transport, "_PinnedHTTPSConnection", self.net.connection()),
                  mock.patch.object(netguard, "_resolve_ips", lambda *a, **k: ["93.184.216.34"]),
                  mock.patch.object(feeds, "PAUSE_SECONDS", 0),
                  mock.patch.object(feeds, "datetime", mock.Mock(wraps=datetime, min=datetime.min, now=lambda tz=None: self.net.now))):
            p.start()
            self.addCleanup(p.stop)

    def call(self, store=True, **args):
        return mcp_server.call("feed_watch", args, self.cfg, use_store=store)

    def asked(self, host):
        return [(m, u) for m, u in self.net.log if urlsplit(u).hostname == host]


class Sources(Base):
    def test_seven_sources_ten_feeds_newest_first(self):
        o = self.call()
        self.assertEqual([f["feed"] for f in o["feeds"]],
                         ["fed", "sec", "ecb", "bls/cpi", "bls/empsit", "bls/ppi", "bls/bls_latest", "reuters", "bloomberg", "yahoo"])
        self.assertEqual({i["source"] for i in o["items"]}, set(feeds.GROUPS["all"]))
        times = [i["published"] for i in o["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual((o["ok"], o["errors"], o["window_covered"], o["count"]), (True, [], True, 10))
        urls = {u.split("?")[0] for _, u in self.net.log}
        for s in feeds.RSS.values():
            self.assertLessEqual(set(s.values()), urls)
        self.assertEqual([parse_qs(urlsplit(u).query)["actor"][0] for _, u in self.net.log if "getAuthorFeed" in u],
                         ["reuters.com", "bloomberg.com", "yahoofinance.com"])

    def test_empty_window_says_why(self):
        f = self.call(window="5m", sources="fed")["feeds"][0]
        self.assertEqual((f["ok"], f["received"], f["in_window"], f["reason"]), (True, 2, 0, "기간 안 새 글 0건"))

    def test_each_bls_feed_reports_and_others_survive(self):
        self.net.answers["https://www.bls.gov/feed/ppi.rss"] = (500, b"", {})
        self.net.answers["https://www.sec.gov/"] = OSError("끊김")
        self.net.answers["https://www.ecb.europa.eu/robots.txt"] = (200, b"User-agent: *\nDisallow: /", {})
        o = self.call()
        self.assertTrue(o["ok"])
        self.assertEqual([(f["feed"], f["kind"]) for f in o["errors"]], [("sec", "failed"), ("ecb", "refused"), ("bls/ppi", "failed")])
        self.assertIn("HTTP 500", o["errors"][2]["reason"])
        self.assertIn("robots.txt", o["errors"][1]["reason"])
        self.assertEqual(len([i for i in o["items"] if i["source"] == "bls"]), 3)

    def test_all_failed_exits_nonzero(self):
        self.net.answers["https://www.federalreserve.gov/"] = (503, b"", {})
        self.net.answers["https://www.sec.gov/"] = (403, b"", {})
        with mock.patch.object(config, "load", lambda *_: self.cfg):
            rc, o = cli.run(["feed", "--sources", "fed,sec"])
            self.assertEqual((rc, o["ok"], o["error"]), (4, False, "all_feeds_failed"))
            self.assertEqual(cli.run(["feed", "--sources", "fed,ecb"])[0], 0)


class NewOnly(Base):
    def test_second_call_and_shared_history(self):
        with mock.patch.object(config, "load", lambda *_: self.cfg):
            self.assertEqual(cli.run(["feed"])[1]["new"], 10)
        o = self.call()
        self.assertEqual((o["new"], o["count"]), (0, 10))
        self.assertEqual(self.call(new_only=True)["items"], [])

    def test_filtered_out_is_not_marked(self):
        self.assertEqual(self.call(sources="fed,sec", query="FED")["new"], 1)
        self.assertEqual(self.call(sources="fed,sec")["new"], 1)
        self.assertEqual(self.call(sources="fed,sec", window="60d")["new"], 2)

    def test_failed_source_comes_back_as_new(self):
        a = feeds.BSKY["reuters"]
        good = self.net.posts[a]
        self.net.posts[a] = [{"feed": good[0]["feed"][:1], "cursor": "1"}, {"broken": 1}]
        self.assertEqual(self.call(sources="fed,reuters")["new"], 1)
        self.net.posts[a] = good
        self.assertEqual([i["source"] for i in self.call(sources="fed,reuters", new_only=True)["items"]], ["reuters"])

    def test_no_store_leaves_history_alone(self):
        self.call(sources="fed")
        db = self.cfg.store_root / "meta.sqlite"
        before = list(sqlite3.connect(db).iterdump())
        o = self.call(store=False)
        self.assertEqual((o["new"], {i["new"] for i in o["items"]}), (None, {None}))
        self.assertEqual(before, list(sqlite3.connect(db).iterdump()))

    def test_failure_before_the_end_marks_nothing(self):
        with mock.patch.object(Store, "save", side_effect=OSError("디스크 참")), self.assertRaises(OSError):
            self.call(sources="fed")
        self.assertEqual(self.call(sources="fed")["new"], 1)

    def test_history_of_the_old_version_is_kept(self):
        s = Store(self.cfg.store_root)
        s.db.execute("INSERT INTO feed_seen VALUES('feed:unified','fed:fed1','2026-12-22T00:00:00+00:00')")
        s.db.commit(); s.close()
        self.assertEqual(self.call(sources="fed")["new"], 0)


class Delay(Base):
    def delays(self, *rows, first=(), wait=timedelta(minutes=10)):
        url = "https://www.federalreserve.gov/"
        self.net.answers[url] = (200, rss(*first, ("old", "old", ago(days=40))), {})
        self.first = self.call(sources="fed", window="2d")
        self.net.answers[url] = (200, rss(*rows, *first, ("old", "old", ago(days=40))), {})
        self.net.now = T0 + wait
        return {i["title"]: i for i in self.call(sources="fed", window="2d")["items"]}

    def test_only_what_came_out_after_the_last_check(self):
        got = self.delays(("a", "뒤에 나옴", T0 + timedelta(minutes=4)), ("b", "늦게 실림", ago(minutes=5)),
                          ("c", "날짜만", "Mon, 28 Dec 2026 00:00:00 -1200"), ("d", "시각 없음", None),
                          ("e", "앞선 시각", T0 + timedelta(hours=1)), first=[("z", "처음", ago(minutes=1))])
        z = self.first["items"][0]
        self.assertEqual((z["delay_seconds"], z["delay_note"], z["notified"]), (None, "이 원천을 처음 읽음", "2026-12-28T06:00:30Z"))
        a = got["뒤에 나옴"]
        self.assertEqual((a["published"], a["notified"], a["delay_seconds"], a["delay_note"]),
                         ("2026-12-28T06:04:30Z", "2026-12-28T06:10:30Z", 360, None))
        self.assertEqual({k: (v["delay_seconds"], v["delay_note"]) for k, v in got.items() if k not in ("뒤에 나옴", "처음")},
                         {"늦게 실림": (None, "앞 확인 때 이미 있었을 수 있음"), "날짜만": (None, "발행 시각이 날짜로만 적힘"),
                          "시각 없음": (None, "발행 시각이 없음"), "앞선 시각": (None, "발행 시각이 알린 시각보다 뒤로 적힘")})
        self.assertNotIn("delay_seconds", got["처음"])
        self.assertEqual(list(got)[-1], "시각 없음")
        self.assertIn("기간을 가리지 못함", got["시각 없음"]["published_note"])

    def test_notified_is_the_time_in_the_history(self):
        o = self.call(sources="fed")
        at = sqlite3.connect(self.cfg.store_root / "meta.sqlite").execute("SELECT first_seen FROM feed_seen").fetchone()[0]
        self.assertEqual(feeds.iso(datetime.fromisoformat(at)), o["items"][0]["notified"])

    def test_on_the_hour_is_not_day_only(self):
        for raw in ("2026-12-28T10:00:00.000Z", "2026-12-28T13:50:10+00:00", "Mon, 28 Dec 2026 10:00:00 +0000", "2026-12-28T00:00:01Z"):
            self.assertFalse(feeds._day_only(raw), raw)
        for raw in ("2026-12-28", "2026-12-28T00:00:00Z", "Mon, 28 Dec 2026 00:00:00 -0500", "Mon, 28 Dec 2026 00:00 GMT"):
            self.assertTrue(feeds._day_only(raw), raw)


class Coverage(Base):
    A = "reuters.com"

    def run_pages(self, *pages, window="1d"):
        self.net.posts[self.A] = list(pages)
        o = self.call(sources="reuters", window=window)
        return o, o["feeds"][0]

    def test_reads_to_the_end_and_old_repost_does_not_stop_it(self):
        o, f = self.run_pages({"feed": [post(1, self.A, ago(hours=1)), post(9, "x.com", ago(days=99), reposted=ago(hours=2))], "cursor": "1"},
                              {"feed": [post(2, self.A, ago(hours=20)), post(3, self.A, ago(hours=30))], "cursor": "2"})
        self.assertEqual((o["count"], f["window_covered"], f["pages"]), (2, True, 2))

    def test_one_backdated_post_does_not_stop_it(self):
        o, f = self.run_pages({"feed": [post(8, self.A, ago(days=50)), post(1, self.A, ago(hours=1))], "cursor": "1"},
                              {"feed": [post(2, self.A, ago(hours=30))]})
        self.assertEqual((f["pages"], f["window_covered"]), (2, True))

    def test_stops_short_and_says_so(self):
        p = lambda n, c: {"feed": [post(n, self.A, ago(hours=n))]} | ({"cursor": c} if c else {})  # noqa: E731
        cases = {"없어짐": [p(1, "1"), p(2, None)], "되풀이": [p(1, "1"), p(2, "1")],
                 "상한(10쪽)": [p(n + 1, str(n + 1)) for n in range(12)]}
        for word, pages in cases.items():
            with self.subTest(word):
                o, f = self.run_pages(*pages)
                self.assertEqual((o["window_covered"], f["window_covered"]), (False, False))
                self.assertIn(word, f["not_covered_reason"])
                self.assertEqual(f["read_back_to"], feeds.iso(ago(hours=min(len(pages), 10))))

    def test_rss_tail_inside_window(self):
        f = self.call(sources="fed", window="90d")["feeds"][0]
        self.assertEqual((f["window_covered"], f["read_back_to"]), (False, feeds.iso(ago(days=30))))


class Network(Base):
    def test_only_expected_requests(self):
        o = self.call()
        self.assertEqual({urlsplit(u).hostname for _, u in self.net.log}, {*RSS_HOSTS, "public.api.bsky.app", *feeds.SHORT_HOSTS})
        for h in feeds.SHORT_HOSTS:
            self.assertEqual([m for m, _ in self.asked(h)], ["GET", "HEAD"])  # robots.txt, 그다음 HEAD 한 번
            self.assertTrue(self.asked(h)[0][1].endswith("/robots.txt"))
        for h in RSS_HOSTS:
            self.assertTrue(self.asked(h)[0][1].endswith("/robots.txt"))
        self.assertEqual({i["url"] for i in o["items"] if i["source"] in feeds.BSKY}, {"https://www.reuters.com/a?id=1"})
        self.call()
        self.assertEqual(len([1 for m, _ in self.net.log if m == "HEAD"]), 3)  # 이미 알린 글은 다시 풀지 않는다

    def test_short_link_stays_when_not_https_redirect(self):
        for got in ((301, b"", {"Location": "http://www.reuters.com/a"}), (301, b"", {}), (200, b"x", {"Location": "https://a.com/"}),
                    (403, b"", {"Location": "https://a.com/"}), (301, b"", {"Location": "/relative"}), OSError("끊김")):
            with self.subTest(got=got):
                self.net.answers["https://reut.rs/"] = got
                o = self.call(store=False, sources="reuters")
                self.assertEqual((o["items"][0]["url"], o["short_links_left"]), ("https://reut.rs/reuters1", 1))

    def test_robots_of_short_host_may_not_lead_to_news_site(self):
        self.net.answers["https://reut.rs/robots.txt"] = (301, b"", {"Location": "https://www.reuters.com/robots.txt"})
        o = self.call(sources="reuters")
        self.assertEqual((o["items"][0]["url"], self.asked("www.reuters.com")), ("https://reut.rs/reuters1", []))
        self.assertNotIn("HEAD", [m for m, _ in self.net.log])

    def test_feed_may_not_lead_to_news_site(self):
        self.net.answers["https://www.federalreserve.gov/feeds"] = (302, b"", {"Location": "https://www.bloomberg.com/x"})
        self.assertEqual(self.call(sources="fed")["errors"][0]["kind"], "denied")
        self.assertEqual(self.asked("www.bloomberg.com"), [])

    def test_refusal_stops_that_source_only(self):
        for code in (401, 402, 403, 407, 429):
            with self.subTest(code):
                self.net.log.clear()
                self.net.answers["https://www.bls.gov/feed/cpi.rss"] = (code, b"", {})
                o = self.call(sources="bls,fed")
                self.assertEqual((o["ok"], [f["kind"] for f in o["errors"]]), (True, ["refused"] * 4))
                self.assertEqual(len([u for _, u in self.asked("www.bls.gov") if u.endswith(".rss")]), 1)

    def test_refused_short_host_is_not_asked_again(self):
        a = feeds.BSKY["reuters"]
        self.net.posts[a] = [{"feed": [post(n, a, ago(minutes=n), f"https://reut.rs/{n}") for n in (1, 2, 3)] + [post(9, a, ago(days=9))]}]
        self.net.answers["https://reut.rs/"] = (429, b"", {})
        self.assertEqual(self.call(sources="reuters")["short_links_left"], 3)
        self.assertEqual([m for m, _ in self.asked("reut.rs")], ["GET", "HEAD"])

    def test_xml_declarations_are_refused(self):
        evil = '<!DOCTYPE r [<!ENTITY a "x">]><rss><channel/></rss>'
        for raw in (evil.encode(), evil.lower().encode(), ('<?xml version="1.0" encoding="utf-16"?>' + evil).encode("utf-16")):
            self.net.answers["https://www.federalreserve.gov/feeds"] = (200, raw, {})
            self.assertIn("DOCTYPE", self.call(sources="fed")["errors"][0]["reason"])
        self.net.answers["https://www.federalreserve.gov/feeds"] = (200, b"<html><body/></html>", {})
        self.assertIn("RSS나 Atom이 아닌", self.call(sources="fed")["errors"][0]["reason"])


class Doors(Base):
    def test_same_list_from_both_doors(self):
        app = mcp_server.build_app(self.cfg)
        with mock.patch.object(config, "load", lambda *_: self.cfg):
            for text, n in (("all", 7), ("primary", 4), ("wire", 3), ("yahoo, FED", 2), ("wire,fed,reuters", 4)):
                for window in ("1h", "60d"):
                    got = asyncio.run(app.call_tool("feed_watch", {"sources": text, "window": window}))
                    a = json.loads(got.content[0].text)
                    rc, b = cli.run(["feed", "--sources", text, "--window", window])
                    self.assertEqual((rc, len(a["sources"])), (0, n))
                    for o in (a, b):
                        for i in o["items"]:
                            for k in ("new", "notified", "delay_seconds", "delay_note", "url"):
                                i.pop(k, None)
                    self.assertEqual((a["items"], a["lines"], a["feeds"]), (b["items"], b["lines"], b["feeds"]))

    def test_same_history_same_answer(self):
        app = mcp_server.build_app(self.cfg)
        a = json.loads(asyncio.run(app.call_tool("feed_watch", {"sources": "all"})).content[0].text)
        with tempfile.TemporaryDirectory() as other, mock.patch.object(config, "load", lambda *_: replace(self.cfg, store_root=Path(other))):
            self.assertEqual(a, cli.run(["feed"])[1])

    def test_every_tool_registers_and_answers(self):
        app = mcp_server.build_app(self.cfg)
        tools = {t.name: t for t in asyncio.run(app.list_tools())}
        self.assertEqual(set(tools), set(mcp_server.TOOLS))
        want = {"read_page": {"url": "https://a.com"}, "find_web": {"query": "x", "limit": 3, "categories": "science"},
                "data_discover": {"query": "openalex", "category": None}, "data_inspect": {"provider": "p"},
                "data_run": {"provider": "p", "options": {"a": 1}}, "store_search": {"query": "x", "limit": 5},
                "feed_watch": {"query": "x", "window": "2h", "sources": "fed", "new_only": True}}
        for name, args in want.items():
            with mock.patch.object(mcp_server, "call", return_value={"ok": True}) as c:
                got = asyncio.run(app.call_tool(name, args))
            self.assertEqual(c.call_args.args[:2], (name, args))
            self.assertEqual(json.loads(got.content[0].text), {"ok": True})
            self.assertNotIn("kwargs", json.dumps(tools[name].model_dump(), default=str))

    def test_lines_and_new_only(self):
        with mock.patch.object(config, "load", lambda *_: self.cfg):
            for args, n in ((["--lines"], 10), (["--lines", "--new-only"], 0), (["--lines", "--new-only", "--window", "60d"], 10)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(cli.main(["feed", *args]), 0)
                rows = out.getvalue().splitlines()
                self.assertEqual(len(rows), n, args)
                self.assertTrue(all(r.startswith("2026-") and "] " in r for r in rows))

    def test_bad_input_sends_nothing(self):
        with mock.patch.object(config, "load", lambda *_: self.cfg):
            for args in (["--sources", "cnn"], ["--sources", "fed,"], ["--sources", ""], ["--window", "1y"], ["--window", ""],
                         ["--window", "0h"], ["--new-only"]):
                self.assertEqual(cli.run((["--no-store"] if args == ["--new-only"] else []) + ["feed", *args])[0], 5, args)
        for bad in ({"new_only": "yes"}, {"window": 1}, {"lang": "en"}):
            self.assertEqual(self.call(**bad)["error"], "invalid_args")
        self.assertEqual(self.net.log, [])


if __name__ == "__main__":
    unittest.main()
