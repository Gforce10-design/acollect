"""사이트 훑기. 바깥은 연결 자리에서 바꿔 나간 요청을 시각과 함께 적는다. 시계는 가짜다."""
import asyncio, contextlib, http.client, io, json, os, socket, sqlite3, subprocess, sys, tempfile, threading, time, unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from acollect import cli, config, crawl, mcp_server, netguard, policy, robots, transport, verdict  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
S = "https://site.example"


def html(text, *links, head="", n=60):
    body = f"{text} says a full sentence about its own subject here. " * n
    return f"<html><head><title>{text}</title>{head}</head><body><article><p>{body}</p></article>{''.join(f'<a href="{u}">x</a>' for u in links)}</body></html>".encode()


class Net:
    """주소 → 본문 | (상태, 본문, 머리글) | 예외 | 함수. 없는 주소는 404. 시계를 함께 가진다."""

    def __init__(self):
        self.site, self.log, self.sent, self.skew, self.cost = {}, [], [], 0.0, 0.0

    def now(self):
        return time.monotonic() + self.skew

    def sleep(self, seconds):
        self.skew += seconds

    def connection(net, scheme):
        class Conn:
            sock = None

            def __init__(self, ip, host, port, timeout, context=None):
                self.origin = f"{scheme}://{host}" + ("" if port in (80, 443) else f":{port}")

            def request(self, method, path, headers=None):
                url = self.origin + path
                net.log.append((round(net.now(), 2), url))
                net.sent.append((method, dict(headers)))
                net.skew += net.cost
                got = net.site.get(url, (404, b"", {}))
                got = got() if callable(got) else got
                if isinstance(got, Exception):
                    raise got
                self.got = got if isinstance(got, tuple) else (200, got, {})

            def getresponse(self):
                status, body, headers = self.got
                headers = {"Content-Type": "text/html; charset=utf-8"} | headers
                r = mock.Mock(status=status)
                r.getheaders.return_value = list(headers.items())
                r.getheader.side_effect = lambda k, d=None: headers.get(k, d)
                r.read.side_effect = lambda n=-1: body if n < 0 else body[:n]
                return r

            def close(self):
                pass
        return Conn


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.net = Net()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = replace(config.load(), store_root=self.root / "store")
        robots.clear_cache()
        for p in (mock.patch.object(transport, "_PinnedHTTPSConnection", self.net.connection("https")),
                  mock.patch.object(transport, "_PinnedHTTPConnection", self.net.connection("http")),
                  mock.patch.object(netguard, "_resolve_ips", lambda *a, **k: ["93.184.216.34"]),
                  mock.patch.object(crawl, "_now", self.net.now), mock.patch.object(crawl, "_sleep", self.net.sleep),
                  mock.patch.object(tempfile, "gettempdir", lambda: str(self.root)),
                  mock.patch.object(config, "load", lambda *_: self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def site(self, **pages):
        self.net.site |= {S + "/" + k.replace("__", "/"): v for k, v in pages.items()}

    def go(self, url=S + "/", store=False, **args):
        return mcp_server.call("crawl_site", {"url": url, **args}, self.cfg, use_store=store)

    def asked(self):
        return [u for _, u in self.net.log if not u.endswith("/robots.txt")]

    def paths(self, out):
        return [p["url"].removeprefix(S) for p in out["pages"]]

    def skipped(self, out):
        return {s["reason"]: s["count"] for s in out["skipped"]}


class Doors(Base):
    def setUp(self):
        super().setUp()
        self.site(**{"": html("Home", "/a", "/b"), "a": html("Aa", "/"), "b": html("Bb")})

    def test_old_names_and_fields(self):
        out = self.go(store=True)
        self.assertEqual((out["ok"], out["start"], self.paths(out)), (True, S + "/", ["/", "/a", "/b"]))
        for page in out["pages"]:
            self.assertLessEqual({"url", "title", "chars", "stored"}, set(page))
            self.assertTrue(Path(page["stored"]).read_text())
        self.assertEqual((out["failed"], out["duplicates"], out["fetches"], out["remaining"]), ([], [], 3, 0))
        self.assertEqual((out["complete"], out["result_status"], out["stopped"]), (True, "결과 3건", None))
        self.assertEqual(out["limits"]["max_pages"], 20)

    def test_command_and_tool_give_the_same(self):
        tool = self.go(max_pages=2, max_depth=1, path_prefix="/", max_seconds=50)
        rc, line = cli.run(["--no-store", "crawl", S + "/", "--max-pages", "2", "--max-depth", "1", "--path-prefix", "/", "--max-seconds", "50"])
        for o in (tool, line):
            o.pop("seconds")
        self.assertEqual((rc, line), (0, tool))
        self.assertEqual({k: tool["limits"][k] for k in ("max_pages", "max_depth", "max_seconds")}, {"max_pages": 2, "max_depth": 1, "max_seconds": 50})

    def test_registered_with_named_arguments(self):
        app = mcp_server.build_app(self.cfg)
        got = asyncio.run(app.call_tool("crawl_site", {"url": S + "/", "max_pages": 1}))
        self.assertEqual(len(json.loads(got.content[0].text)["pages"]), 1)
        tool = next(t for t in asyncio.run(app.list_tools()) if t.name == "crawl_site")
        for name in ("max_pages", "path_prefix", "max_depth", "max_seconds"):
            self.assertIn(name, json.dumps(tool.model_dump(), default=str))

    def test_bad_input_sends_nothing(self):
        for args in ({"max_pages": 0}, {"max_pages": "3"}, {"max_depth": 0}, {"max_seconds": -1}, {"max_pages": True}, {"path_prefix": "docs"}, {"any_host": True},
                     {"path_prefix": "/x?y"}, {"url": "ftp://site.example/"}, {"url": "site.example"}, {"url": "https://u:p@site.example/"}, {"url": ""}):
            out = self.go(**args)
            self.assertEqual((out["ok"], out["error"]), (False, "invalid_args"), args)
        self.assertEqual(self.net.log, [])
        self.assertEqual(cli.run(["crawl", S + "/", "--path-prefix", "/docs/"])[0], 5)


class InScope(Base):
    def test_only_the_same_host_and_prefix(self):
        self.site(docs__=html("Docs", "/docs/a", "b", "/blog", "https://other.example/", "//sub.site.example/", "http://site.example/docs/c",
                              "https://site.example:8443/docs/d", "/docs/../blog", "/docs/%2e%2e/blog", "/docs/%252e%252e/blog", "/docs/x%2f..%2f..%2fy",
                              "mailto:a@b.example", "javascript:void(0)", "https://u@site.example/docs/e", "https://[bad/"),
                  docs__a=html("Aa"), docs__b=html("Bb"), docs__c=html("Cc"))
        out = self.go(S + "/docs/", path_prefix="/docs/")
        self.assertEqual(self.paths(out), ["/docs/", "/docs/a", "/docs/b", "/docs/c"])
        self.assertEqual({urlsplit(u)[:2] for _, u in self.net.log}, {("https", "site.example")})
        self.assertTrue(all(u.startswith(S + "/docs/") and ".." not in u and "%2" not in u.lower() for u in self.asked()))
        self.assertEqual(self.skipped(out), {"other_host": 3, "other_path": 4})

    def test_start_outside_the_prefix_is_refused_before_any_request(self):
        self.assertEqual(self.go(path_prefix="/docs/")["error"], "invalid_args")
        self.assertEqual(self.net.log, [])

    def test_moved_page_is_checked_before_the_next_request(self):
        for to in ("https://other.example/x", "/blog", "http://other.example/docs/x", "http://site.example/blog", "http://site.example/docs/a", "/docs/%2e%2e/blog", "/docs/logout"):
            self.net.log.clear()
            robots.clear_cache()
            self.site(docs__=html("Docs", "/docs/a", "/docs/b"), docs__a=(302, b"", {"Location": to}), docs__b=html("Bb"))
            out = self.go(S + "/docs/", path_prefix="/docs/")
            self.assertEqual(self.asked(), [S + "/docs/", S + "/docs/a", S + "/docs/b"], to)
            self.assertEqual([f["reason"] for f in out["failed"]], ["moved_out_of_scope"])
            self.assertFalse(out["complete"])

    def test_moved_to_http_is_opened_as_https(self):
        """https 쪽이 http 주소로 옮겨 가라고 답하는 사이트가 있다."""
        self.site(**{"": html("Home", "/author/A"), "author/A": (308, b"", {"Location": "http://site.example/author/A/"}), "author/A/": html("Author")})
        out = self.go()
        self.assertEqual((self.paths(out), out["pages"][1]["final_url"], out["complete"]), (["/", "/author/A"], S + "/author/A/", True))
        self.assertEqual({urlsplit(u).scheme for _, u in self.net.log}, {"https"})

    def test_moved_inside_is_followed_once(self):
        self.site(**{"": html("Home", "/old", "/new", "/old2"), "old": (301, b"", {"Location": "/new"}), "old2": (301, b"", {"Location": "/new"}), "new": html("New", "sub")})
        out = self.go()
        self.assertEqual((self.paths(out), out["pages"][1]["final_url"]), (["/", "/old"], S + "/new"))
        self.assertEqual(out["duplicates"], [{"url": S + "/old2", "same_as": S + "/old", "reason": "same-address"}])
        self.assertEqual([u for u in self.asked() if u.endswith("/new")], [S + "/new"] * 2)  # 옮겨 간 두 번뿐, 따로 또 읽지 않는다

    def test_robots_moved_to_another_host_is_not_followed(self):
        self.net.site[S + "/robots.txt"] = (302, b"", {"Location": "https://other.example/robots.txt"})
        self.assertEqual(self.go()["error"], "denied")
        self.assertEqual([u for _, u in self.net.log], [S + "/robots.txt"])

    def test_http_start_may_move_up_to_https(self):
        self.net.site["http://site.example/"] = (301, b"", {"Location": S + "/"})
        self.site(**{"": html("Home", "/a", "http://site.example/a"), "a": html("Aa")})
        out = self.go("http://site.example/")
        self.assertEqual(([p["url"] for p in out["pages"]], out["complete"]), (["http://site.example/", S + "/a"], True))

    def test_base_tag_and_other_letters(self):
        self.site(**{"": html("Home", "x y", "%ED%95%9C", head='<base href="/d/">'), "d/x%20y": html("Xy"), "d/%ED%95%9C": html("Han", "/d/한")})
        self.assertEqual(self.paths(self.go()), ["/", "/d/x%20y", "/d/%ED%95%9C"])


class PageChecks(Base):
    def test_forbidden_and_private_starts(self):
        self.assertEqual(self.go("https://fnguide.com/")["error"], "denied")
        with mock.patch.object(netguard, "_resolve_ips", lambda *a, **k: ["10.0.0.1"]):
            self.assertEqual(self.go()["error"], "denied")
        self.assertEqual(self.net.log, [])

    def test_robots_pages_are_not_asked(self):
        self.site(**{"robots.txt": b"User-agent: *\nDisallow: /p", "": html("Home", "/p1", "/p2", "/p3", "/p4", "/ok"), "ok": html("Ok")})
        out = self.go()
        self.assertEqual((self.paths(out), self.asked(), self.skipped(out)), (["/", "/ok"], [S + "/", S + "/ok"], {"robots": 4}))
        robots.clear_cache()
        self.net.log.clear()
        self.site(**{"robots.txt": b"User-agent: *\nDisallow: /"})
        out = self.go()
        self.assertEqual((out["ok"], out["error"], out["result_status"], self.asked()), (False, "robots_disallow", verdict.STATUS_BLOCKED, []))

    def test_unreadable_robots_stops(self):
        self.site(**{"robots.txt": (503, b"", {}), "": html("Home")})
        out = self.go()
        self.assertEqual((out["error"], self.asked()), ("robots_unreachable", []))

    def test_robots_lost_on_the_way_stops_and_keeps_the_pages(self):
        def home():
            robots.clear_cache()  # 받아 둔 robots.txt의 기한이 끝남
            self.site(**{"robots.txt": (503, b"", {})})
            return html("Home", "/a", "/b")
        self.site(**{"": home, "a": html("Aa")})
        out = self.go()
        self.assertEqual((out["ok"], self.paths(out), out["stopped"], self.asked(), out["complete"]), (True, ["/"], "robots_unreachable", [S + "/"], False))

    def test_login_wall_and_missing_page_are_failures_not_pages(self):
        self.site(**{"": html("Home", "/login", "/gone", "/pic", "/ok"), "login": b"<html><title>Login</title><form>Login <input type='password'></form><a href='/in'>x</a></html>",
                     "pic": (200, b"\x89PNG", {"Content-Type": "image/png"}), "ok": html("Ok")})
        out = self.go()
        self.assertEqual(self.paths(out), ["/", "/ok"])
        self.assertEqual([(f["reason"], bool(f["attempts"])) for f in out["failed"]], [("login_wall", True), ("http_404", True), ("unsupported_content_type", True)])
        self.assertNotIn(S + "/in", self.asked())
        self.assertFalse(out["complete"])

    def test_429_stops_at_once_and_keeps_what_was_read(self):
        self.site(**{"": html("Home", "/a", "/b", "/c"), "a": html("Aa"), "b": (429, b"", {}), "c": html("Cc")})
        out = self.go()
        self.assertEqual((out["ok"], self.paths(out), out["stopped"], out["remaining"], out["result_status"]), (True, ["/", "/a"], "rate_limited", 1, verdict.STATUS_PARTIAL))
        self.assertEqual(self.asked(), [S + "/", S + "/a", S + "/b"])
        self.assertIn("429", out["stop_reason"])

    def test_three_troubles_in_a_row_stop(self):
        for bad in ((403, b"", {}), (401, b"", {}), (503, b"", {}), ConnectionResetError("x"), http.client.BadStatusLine("x")):
            self.net.log.clear()
            self.site(**{"": html("Home", *"abcde"), **dict.fromkeys("abcde", bad)})
            out = self.go()
            self.assertEqual((out["stopped"], len(self.asked()), len(out["failed"]), out["remaining"], self.paths(out)), ("repeated_refusals", 4, 3, 2, ["/"]), bad)

    def test_troubles_apart_and_missing_pages_do_not_stop(self):
        bad = (403, b"", {})
        self.site(**{"": html("Home", *"abcdefghi"), "a": bad, "b": bad, "c": html("Cc"), "d": bad, "e": bad, "f": html("Ff")})
        out = self.go()
        self.assertEqual((out["stopped"], self.paths(out), len(out["failed"]), out["remaining"]), (None, ["/", "/c", "/f"], 7, 0))

    def test_first_page_failure_is_the_failure_of_the_whole(self):
        for bad, error in (((403, b"", {}), "refused"), ((404, b"", {}), "http_404"), (ConnectionResetError("x"), "all_engines_failed"), ((429, b"", {}), "refused"),
                           ((302, b"", {"Location": "https://www.site.example/"}), "moved_out_of_scope")):
            self.net.site[S + "/"] = bad
            out = self.go()
            self.assertEqual((out["ok"], out["error"], out["pages"], out["complete"]), (False, error, [], False))
            self.assertTrue(out["message"] and out["stop_reason"])
            self.assertEqual(cli.run(["--no-store", "crawl", S + "/"])[0], 4)


class Limits(Base):
    def many(self, n=50):
        self.site(**{"": html("Home", *(f"/p{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(n)))},
                  **{f"p{chr(97 + i // 26)}{chr(97 + i % 26)}": html(f"Page {i}") for i in range(n)})

    def test_page_limit_tells_what_is_left(self):
        self.many()
        out = self.go(max_pages=5)
        self.assertEqual((len(out["pages"]), out["stopped"], out["remaining"], out["complete"], out["result_status"]), (5, "page_limit", 46, False, verdict.STATUS_PARTIAL))
        self.assertIn("46개", out["summary"])
        self.assertIn("다 보지 못함", out["summary"])

    def test_exactly_enough_is_complete(self):
        self.many(4)
        out = self.go(max_pages=5)
        self.assertEqual((len(out["pages"]), out["stopped"], out["complete"]), (5, None, True))
        self.assertIn("모두 봄", out["summary"])

    def test_depth(self):
        self.site(**{"": html("Home", "/a"), "a": html("Aa", "/b"), "b": html("Bb", "/c", "/d"), "c": html("Cc")})
        out = self.go(max_depth=2)
        self.assertEqual((self.paths(out), out["remaining"], out["remaining_too_deep"], out["stopped"], out["complete"]), (["/", "/a", "/b"], 2, 2, None, False))
        self.assertEqual([p["depth"] for p in out["pages"]], [0, 1, 2])

    def test_fetch_limit_when_everything_is_the_same(self):
        self.many()
        for k in list(self.net.site):
            if k != S + "/":
                self.net.site[k] = html("Same")
        out = self.go(max_pages=4)
        self.assertEqual((out["fetches"], out["stopped"], len(out["pages"]), len(out["duplicates"])), (12, "fetch_limit", 2, 10))

    def test_settings_have_the_last_word(self):
        self.many()
        for k, v in dict(crawl_max_pages=2, crawl_max_depth=1, crawl_max_seconds=30).items():
            setattr(self.cfg, k, v)
        out = self.go(max_pages=500, max_depth=500, max_seconds=5000)
        self.assertEqual((len(out["pages"]), out["limits"]["max_pages"], out["limits"]["max_depth"], out["limits"]["max_seconds"]), (2, 2, 1, 30))

    def test_time_limit(self):
        self.many()
        self.net.cost = 3
        out = self.go(max_seconds=20)
        self.assertEqual((out["stopped"], out["complete"]), ("time_limit", False))
        self.assertEqual(len(out["pages"]) + out["remaining"], 51)
        self.assertLessEqual(self.net.log[-1][0] - self.net.log[0][0], 20)
        self.assertEqual(out["failed"], [])

    def test_size_limit(self):
        self.many()
        self.cfg.crawl_max_total_bytes = 10_000
        out = self.go()
        self.assertEqual((out["stopped"], out["received_bytes"], out["complete"]), ("size_limit", 10_000, False))

    def test_cut_page_is_not_the_whole(self):
        self.site(**{"": html("Home", "/a")})
        self.cfg.max_bytes = 3000
        out = self.go()
        self.assertEqual((len(out["pages"]), out["remaining"], out["complete"]), (1, 0, False))

    def test_too_many_addresses(self):
        self.many()
        with mock.patch.object(crawl, "MAX_FOUND", 10):
            out = self.go(max_pages=50)
        self.assertEqual((len(out["pages"]), out["remaining_at_least"], out["complete"]), (10, True, False))


class DripServer(unittest.TestCase):  # 진짜 소켓과 진짜 시계
    def test_slow_drip_is_cut_at_the_deadline(self):
        for part in (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 100000\r\n\r\n", b"HTTP/1.1 200 OK\r\nX-Slow: "):
            server = socket.create_server(("127.0.0.1", 0))
            stop = threading.Event()

            def serve():
                c, _ = server.accept()
                with c, contextlib.suppress(OSError):
                    c.recv(4096)
                    c.sendall(part)
                    for _ in range(50):  # 2.5초 뒤에는 스스로 끊는다
                        if stop.wait(0.05):
                            break
                        c.sendall(b"a")
            t = threading.Thread(target=serve, daemon=True)
            t.start()
            began = time.monotonic()
            with mock.patch.object(netguard, "TEST_ALLOW_LOCALHOST", True), self.assertRaises(policy.TimeUp):
                transport.request(f"http://127.0.0.1:{server.getsockname()[1]}/", timeout=5, deadline=began + 0.5)
            self.assertLess(time.monotonic() - began, 2)
            stop.set()
            t.join(2)
            server.close()


class Pace(Base):
    def gaps(self):
        times = [t for t, _ in self.net.log]
        return [round(b - a, 1) for a, b in zip(times, times[1:])]

    def test_one_second_between_all_requests(self):
        self.site(**{"": html("Home", "/a", "/b"), "a": (302, b"", {"Location": "/c"}), "b": html("Bb"), "c": html("Cc")})
        self.go()
        self.assertEqual(len(self.net.log), 5)
        self.assertTrue(all(g >= 1.0 for g in self.gaps()), self.gaps())

    def test_http_to_https_robots_also_waits(self):
        self.net.site["http://site.example/"] = (301, b"", {"Location": S + "/"})
        self.site(**{"": html("Home")})
        self.go("http://site.example/")
        self.assertEqual([u for _, u in self.net.log], ["http://site.example/robots.txt", "http://site.example/", S + "/robots.txt", S + "/"])
        self.assertTrue(all(g >= 1.0 for g in self.gaps()), self.gaps())

    def test_longer_crawl_delay_is_followed(self):
        for text, delay in (("User-agent: *\nCrawl-delay: 7\n", 7), ("User-agent: *\nCrawl-delay: 9\nUser-agent: acollect\nCrawl-delay: 4\nDisallow: /z", 9),
                            ("User-agent: acollect\nDisallow: /z\nCrawl-delay: 4\n\nUser-agent: *\nCrawl-delay: 9\nDisallow: /z", 4),
                            ("User-agent: *\nCrawl-delay: 0.2", 1), ("User-agent: *\nCrawl-delay: soon", 1), ("User-agent: *\nCrawl-delay: -5", 1)):
            robots.clear_cache()
            self.net.log.clear()
            self.site(**{"robots.txt": text.encode(), "": html("Home", "/a", "/b"), "a": html("Aa"), "b": html("Bb")})
            self.go()
            self.assertEqual(len(self.gaps()), 3)
            self.assertTrue(all(delay <= g < delay + 0.8 for g in self.gaps()), (text, self.gaps()))

    def test_delay_longer_than_the_time_left_ends_at_once(self):
        self.site(**{"robots.txt": b"User-agent: *\nCrawl-delay: 500", "": html("Home", "/a")})
        out = self.go()
        self.assertEqual((out["ok"], out["stopped"], self.asked(), out["remaining"]), (False, "time_limit", [], 1))
        self.assertLess(out["seconds"], 5)

    def test_interval_setting_cannot_go_under_one_second(self):
        toml = self.root / "c.toml"
        toml.write_text("[limits]\ncrawl_min_interval_seconds = 0\n")
        mock.patch.stopall()
        import importlib
        self.assertEqual(importlib.import_module("acollect.config").load(toml).crawl_min_interval, 1.0)

    def test_one_at_a_time_across_processes(self):
        code = ("import sys,tempfile; sys.path.insert(0, sys.argv[1]); tempfile.gettempdir = lambda: sys.argv[2]\n"
                "from acollect import crawl\nwith crawl._alone('site.example'): print('held', flush=True); sys.stdin.read()")
        p = subprocess.Popen([sys.executable, "-B", "-c", code, str(ROOT / "src"), str(self.root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "held")
            self.site(**{"": html("Home")})
            out = self.go()
            self.assertEqual((out["ok"], out["error"], self.net.log), (False, "already_crawling", []))
            self.assertEqual(cli.run(["--no-store", "crawl", S + "/"])[0], 4)
        finally:
            p.communicate("")
        self.assertTrue(self.go()["ok"])


class NoSideEffects(Base):
    BAD = ("/logout", "/Log-Out.php", "/user/sign_out", "/accounts/signoff/", "/posts/5/delete", "/delete_account", "/item/3/remove", "/unsubscribe", "/cart/add-to-cart/5",
           "/x?action=logout", "/x?action=delete&id=3", "/x?delete=3", "/x?do=addItem", "/x?op=add_to_cart", "/?add-to-cart=12", "/x?_wpnonce=ab", "/w/index.php?title=A&action=edit",
           "/wiki/Special:UserLogout", "/x?cmd=empty-cart", "/%6cogout", "/x?%61ction=%64elete", "/votes/up/1?vote=1", "/checkout", "/a;logout")
    GOOD = ("/how-to-delete-files", "/news/logout-button-design", "/x?q=delete", "/x?action=view", "/x?mode=newest", "/deleted-scenes", "/cancellation-policy", "/resettlement", "/votes")

    def test_never_opened_from_a_link(self):
        self.site(**{"": html("Home", *self.BAD, *self.GOOD)}, **{g[1:]: html("Good " + g) for g in self.GOOD})
        out = self.go()
        self.assertEqual(self.paths(out), ["/", *self.GOOD])
        self.assertEqual((self.asked(), self.skipped(out)), ([S + p for p in ("/", *self.GOOD)], {"side_effect": len(self.BAD) - 1}))  # /logout과 /%6cogout은 같은 주소

    def test_never_opened_as_start_or_after_moving(self):
        for bad in self.BAD:
            self.net.log.clear()
            self.assertEqual(self.go(S + bad)["error"], "invalid_args", bad)
            self.assertEqual(self.net.log, [])
            self.site(**{"": (302, b"", {"Location": bad})})
            self.assertEqual(self.go()["error"], "moved_out_of_scope", bad)
            self.assertEqual(self.asked(), [S + "/"])

    def test_links_that_are_not_plain_reads(self):
        self.site(**{"": html("Home").replace(b"</body>", b'<a href="/a" data-method="delete">x</a><a href="/b" download>x</a><form action="/c"></form></body>')})
        self.assertEqual(self.go()["fetches"], 1)

    def test_get_only_without_cookies_between_pages_or_credentials(self):
        self.site(**{"": (200, html("Home", "/a"), {"Set-Cookie": "id=1; Path=/"}), "a": html("Aa")})
        self.go()
        self.assertEqual({m for m, _ in self.net.sent}, {"GET"})
        for _, headers in self.net.sent:
            self.assertFalse({"cookie", "authorization"} & {k.lower() for k in headers})
            self.assertEqual(headers["User-Agent"], robots.DEFAULT_USER_AGENT)


class Traps(Base):
    def endless(self, make, limit=200):
        """어느 주소를 열어도 새 링크가 나오는 사이트."""
        n = iter(range(10 ** 6))

        class Site(dict):
            def get(self, url, default=None):
                if url.endswith("robots.txt"):
                    return default
                i = next(n)
                return html(f"Endless {i}", *make(i))
        self.net.site = Site()
        return self.go(max_pages=limit, max_depth=10, max_seconds=900)

    def test_condition_combinations(self):
        out = self.endless(lambda i: (f"/list?color={i}&size={i % 7}", f"/list?size={i}"))
        self.assertEqual(len(out["pages"]), 1 + crawl.MAX_QUERIES)
        self.assertIn("too_many_queries", self.skipped(out))
        self.assertIn("too_many_conditions", self.skipped(self.endless(lambda i: (f"/l?a={i}&b=1&c=1&d=1&e=1&f=1",))))

    def test_calendars(self):
        for make in (lambda i: (f"/cal/{2000 + i // 12}/{i % 12 + 1:02d}",), lambda i: (f"/events/{2000 + i // 12}-{i % 12 + 1:02d}-01/",), lambda i: (f"/cal?month={i}",),
                     lambda i: (f"/cal/{2000 + i % 100}",)):
            with mock.patch.object(crawl, "MAX_QUERIES", 1000):
                out = self.endless(lambda i: [u for k in range(4) for u in make(4 * i + k)])
            self.assertEqual((len(out["pages"]), out["stopped"]), (1 + crawl.MAX_DATES, None))
            self.assertIn("too_many_dates", self.skipped(out))

    def test_repeating_and_long_paths(self):
        seen = []
        out = self.endless(lambda i: (seen.append(i) or "x/" * (i + 1), "/" + "/".join(f"s{k}" for k in range(i + 1)), "/q" + "z" * 300 * i))
        self.assertIsNone(out["stopped"])
        self.assertIn("endless_path", self.skipped(out))
        self.assertTrue(all(len(u) <= crawl.MAX_URL and urlsplit(u).path.count("/x") <= 2 for u in self.asked()))

    def test_same_address_in_other_clothes(self):
        self.site(**{"": html("Home", "/a?x=1&y=2", "/a?y=2&x=1", "/a?x=1&y=2&utm_source=k", "/a?x=1&y=2&PHPSESSID=9", "/a?x=1&y=2#top", "/a;jsessionid=AB12?x=1&y=2", "/%61?x=1&y=2",
                              "http://site.example/a?x=1&y=2"), "a?x=1&y=2": html("Aa")})
        out = self.go()
        self.assertEqual((self.asked(), out["complete"]), ([S + "/", S + "/a?x=1&y=2"], True))

    def test_dated_articles_are_not_a_calendar(self):
        self.site(**{"": html("Home", *(f"/2026/12/{chr(97 + i)}-story" for i in range(26)))}, **{f"2026/12/{chr(97 + i)}-story": html(f"Story {chr(97 + i)}") for i in range(26)})
        self.assertEqual(len(self.go(max_pages=60)["pages"]), 27)


class SameBody(Base):
    def test_counted_once_and_its_links_are_followed(self):
        self.site(**{"": html("Home", "index.html"), "index.html": html("HOME ", "only-here").replace(b"about its", b"about   its"), "only-here": html("Only")})
        out = self.go()
        self.assertEqual(self.paths(out), ["/", "/only-here"])
        self.assertEqual(out["duplicates"], [{"url": S + "/index.html", "same_as": S + "/", "reason": "same-body"}])

    def test_short_pages_are_marked_and_never_merged(self):
        short = b"<html><body><p>Small page with one line.</p></body></html>"
        self.site(**{"": html("Home", "/a", "/b"), "a": short, "b": short})
        out = self.go()
        self.assertEqual([(p["short"], p.get("note")) for p in out["pages"]], [(False, None), (True, "짧음"), (True, "짧음")])
        self.assertEqual((out["short_pages"], out["duplicates"]), (2, []))

    def test_fingerprint(self):
        f = crawl.content_fingerprint
        self.assertEqual(f("A  b " * 60), f("a B\n" * 60))
        self.assertNotEqual(f("a b " * 60), f("a b " * 59 + "a 7"))
        self.assertEqual((f("menu"), f(""), f("a " * 99)), (None, None, None))


class Stored(Base):
    def rows(self):
        with contextlib.closing(sqlite3.connect(self.cfg.store_root / "meta.sqlite")) as db:
            return db.execute("SELECT kind,source,status,title,meta_json FROM items").fetchall()

    def test_only_new_pages_are_kept(self):
        self.site(**{"": html("Home", "index.html", "/gone", "/a"), "index.html": html("Home"), "a": html("See https://x.example/path?q=1 now")})
        out = self.go(store=True)
        rows = self.rows()
        self.assertEqual([(k, u) for k, u, *_ in rows], [("crawl", S + "/"), ("crawl", S + "/a")])
        meta = json.loads(rows[1][4])
        self.assertEqual((meta["crawl_url"], meta["final_url"], rows[1][2]), (S + "/", S + "/a", out["pages"][1]["result_status"]))
        self.assertIn("https://x.example/path?q=1", Path(out["pages"][1]["stored"]).read_text())  # 본문은 read처럼 그대로
        self.assertEqual(len(mcp_server.call("store_search", {"query": "subject"}, self.cfg)["results"]), 2)

    def test_no_store_writes_nothing(self):
        self.site(**{"": html("Home")})
        rc, out = cli.run(["--no-store", "crawl", S + "/"])
        self.assertEqual((rc, out["pages"][0]["stored"], self.cfg.store_root.exists()), (0, None, False))


class Notice(unittest.TestCase):
    def test_readme_warns_about_private_input(self):
        self.assertIn("검색어와 입력은 바깥 원천에 그대로 전달된다.", (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
