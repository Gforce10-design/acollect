"""뼈대 격리 시험(표준 라이브러리만). 바깥 인터넷 없이 가짜 부품과 127.0.0.1 시험 서버만 쓴다."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from acollect import adapters, cli, config, core, data, netguard, policy, verdict  # noqa: E402
from acollect.adapters import Blocked, FetchResult, Unavailable  # noqa: E402
from acollect.store import Store  # noqa: E402

PAGES = {
    "/": b"<html><head><title>Home</title></head><body><nav>menu</nav><h1>Hello</h1><p>first page</p>"
         b"<a href='/a'>a</a><a href='/b#x'>b</a><a href='https://elsewhere.example/'>out</a>"
         b"<a href='https://www.fnguide.com/x'>deny</a></body></html>",
    "/a": b"<html><title>A</title><body><p>page a</p><a href='/'>home</a></body></html>",
    "/b": b"<html><title>B</title><body><p>page b</p><script>evil()</script></body></html>",
    "/blocked": b"<html><title>Just a moment...</title><body>cf-chl</body></html>",
    "/search": None,
    # 같은 본문 거르기 시험용(/d/ 와 /d/index.html은 같은 글, 공백만 다름). 본문은 지문 최소 길이(200자) 이상
    "/d/": b"<html><title>D</title><body><p>" + b"dup body text " * 20 + b"</p><a href='/d/index.html'>i</a><a href='/d/x'>x</a></body></html>",
    "/d/index.html": b"<html><title>D</title><body><p>" + b"dup  body text " * 20 + b"</p><a href='/d/'>i</a><a href='/d/x'>x</a></body></html>",
    "/d/x": b"<html><title>X</title><body><p>" + b"other body text " * 20 + b"</p></body></html>",
    # 짧은 쪽 두 개(메뉴만): 같아도 거르지 않는다
    "/s/": b"<html><title>S</title><body><p>menu</p><a href='/s/a'>a</a></body></html>",
    "/s/a": b"<html><title>S</title><body><p>menu</p><a href='/s/'>a</a></body></html>",
    # 같은 본문이지만 링크가 다른 쪽: 중복이어도 그 쪽의 링크는 따라간다
    "/l/": b"<html><body><p>" + b"same body " * 30 + b"</p><a href='/l/copy'>c</a></body></html>",
    "/l/copy": b"<html><body><p>" + b"same body " * 30 + b"</p><a href='/l/only-here'>c</a></body></html>",
    "/l/only-here": b"<html><body><p>" + b"unique page " * 30 + b"</p></body></html>",
}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/search":
            body = json.dumps({"results": [
                {"title": "Ok", "url": "https://example.org/ok", "content": "snippet", "engines": ["x"]},
                {"title": "Deny", "url": "https://comp.fnguide.com/y", "content": "", "engines": ["x"]},
            ]}).encode()
            ctype, code = "application/json", 200
        elif path == "/blocked":
            body, ctype, code = PAGES[path], "text/html", 403
        elif path in PAGES:
            body, ctype, code = PAGES[path], "text/html; charset=utf-8", 200
        else:
            body, ctype, code = b"nf", "text/plain", 404
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self._orig_allow_local = netguard.TEST_ALLOW_LOCALHOST
        self._orig_resolve = netguard._resolve_ips
        netguard.TEST_ALLOW_LOCALHOST = True
        def _fake_resolve(host: str, port: int, resolver=None) -> list[str]:
            if host in ("127.0.0.1", "localhost", "::1"):
                return self._orig_resolve(host, port, resolver=resolver)
            return ["93.184.216.34"]
        netguard._resolve_ips = _fake_resolve
        self.tmp = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        toml = self.tmp / "c.toml"
        toml.write_text(
            f'[store]\nroot = "{self.tmp / "store"}"\n'
            f'[engines]\nfetch = ["fake_blocker", "fake_missing", "urllib"]\nextract = ["html_text"]\n'
            f'[searxng]\nurl = "{self.base}"\nmin_interval_seconds = 0\n[limits]\ntimeout_seconds = 5\n')
        self.cfg = config.load(toml)
        self.toml = toml

    def tearDown(self):
        netguard.TEST_ALLOW_LOCALHOST = self._orig_allow_local
        netguard._resolve_ips = self._orig_resolve
        shutil.rmtree(self.tmp)


@adapters.register("fetch", "fake_blocker")
def _fake_blocker(url, timeout, max_bytes, deny_hosts=()):
    raise Blocked("fake 403")


@adapters.register("fetch", "fake_missing")
def _fake_missing(url, timeout, max_bytes, deny_hosts=()):
    raise Unavailable("fake not installed")


class TestPolicy(Base):
    def test_deny_hosts_and_subdomains(self):
        for u in ("https://fnguide.com/", "https://comp.fnguide.com/a", "https://www.interactivebrokers.com/"):
            with self.assertRaises(policy.Denied):
                policy.check_url(u, self.cfg.deny_hosts)
        self.assertEqual(policy.check_url("https://notfnguide.com/", self.cfg.deny_hosts), "notfnguide.com")

    def test_bad_scheme(self):
        for u in ("file:///etc/passwd", "ftp://x/", "javascript:alert(1)"):
            with self.assertRaises(policy.Denied):
                policy.check_url(u, self.cfg.deny_hosts)

    def test_read_denied_before_any_fetch(self):
        calls = []
        adapters.register("fetch", "spy")(lambda *a: calls.append(a))
        self.cfg.fetch_engines = ["spy"]
        with self.assertRaises(policy.Denied):
            core.read(self.cfg, "https://fnguide.com/x")
        self.assertEqual(calls, [])


class TestReadLadderStore(Base):
    def test_ladder_skips_blocked_and_missing_then_stores(self):
        st = Store(self.cfg.store_root)
        out = core.read(self.cfg, self.base + "/", st)
        self.assertEqual(out["engine"], "urllib")
        self.assertEqual([a[0] for a in out["attempts"]], ["fake_blocker", "fake_missing"])
        self.assertIn("# Hello", out["markdown"])
        self.assertNotIn("menu", out["markdown"])
        self.assertEqual(out["title"], "Home")
        row = st.db.execute("SELECT source,fetched_at,engine,status,md_path FROM items").fetchone()
        st.close()
        self.assertEqual(row[0], self.base + "/")
        self.assertRegex(row[1], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual(row[2], "urllib+html_text")
        self.assertEqual(row[3], verdict.STATUS_PARTIAL)
        self.assertTrue(Path(row[4]).is_file())
        self.assertFalse((self.cfg.store_root / "raw").exists())

    def test_all_blocked_recorded(self):
        st = Store(self.cfg.store_root)
        with self.assertRaises(core.AllEnginesFailed) as cm:
            core.read(self.cfg, self.base + "/blocked", st)
        self.assertEqual(cm.exception.attempts[-1][0], "urllib")
        self.assertIn("403", cm.exception.attempts[-1][1])
        status = st.db.execute("SELECT status FROM items").fetchone()[0]
        st.close()
        self.assertEqual(status, verdict.STATUS_BLOCKED)

    def test_store_fts_search(self):
        st = Store(self.cfg.store_root)
        core.read(self.cfg, self.base + "/a", st)
        hits = st.search("page")
        st.close()
        self.assertEqual(hits[0]["source"], self.base + "/a")

    def test_engine_order_from_config_only(self):
        self.cfg.fetch_engines = ["urllib"]
        out = core.read(self.cfg, self.base + "/b")
        self.assertEqual(out["attempts"], [])
        self.assertNotIn("evil", out["markdown"])


class TestFind(Base):
    def test_searxng_json_and_deny_filter(self):
        out = core.find(self.cfg, "q", 10)
        self.assertEqual([r["url"] for r in out["results"]], ["https://example.org/ok"])

    def test_searxng_down_unavailable(self):
        self.cfg.searxng_url = "http://127.0.0.1:9"
        with self.assertRaises(Unavailable):
            core.find(self.cfg, "q")


class TestData(Base):
    def test_contracts_valid(self):
        ids = {p["id"] for p in data.discover("")}
        self.assertFalse([pid for pid in ids if pid.startswith("local.")])
        for pid in ids:
            spec = data.inspect(pid)
            for k in data.REQUIRED:
                self.assertIn(k, spec)

    def test_run_input_checks(self):
        with self.assertRaises(data.ProviderError):
            data.run("news.hn.search", {})
        with self.assertRaises(data.ProviderError):
            data.run("news.hn.search", {"query": "x", "bogus": 1})
        with self.assertRaises(data.ProviderError):
            data.inspect("nope.nope")

    def test_paid_provider_refused(self):
        entry = data._Entry({"id": "t.paid", "category": "t", "title": "t", "description": "t",
                             "inputs": {}, "outputs": "", "source": "x", "cost": "paid"}, lambda o: 1)
        orig = data._load
        data._load = lambda: {"t.paid": entry}
        try:
            with self.assertRaises(data.ProviderError) as cm:
                data.run("t.paid", {})
            self.assertIn("paid 공급자는 실행하지 않습니다", str(cm.exception))
        finally:
            data._load = orig


class TestCLIandMCP(Base):
    def test_cli_codes(self):
        rc, out = cli.run(["--config", str(self.toml), "read", self.base + "/a"])
        self.assertEqual(rc, 0)
        rc, out = cli.run(["--config", str(self.toml), "read", "https://fnguide.com/"])
        self.assertEqual((rc, out["error"]), (3, "denied"))
        rc, out = cli.run(["--config", str(self.toml), "--no-store", "read", self.base + "/blocked"])
        self.assertEqual((rc, out["result_status"]), (4, verdict.STATUS_BLOCKED))
        rc, out = cli.run(["--config", str(self.toml), "data", "discover", "gleif 상세"])
        self.assertEqual(rc, 0)
        self.assertEqual([p["id"] for p in out["providers"]], ["companies.gleif.record"])

    def test_five_bundles_in_cli_and_mcp(self):
        p = cli.build_parser()
        cmds = set(p._subparsers._group_actions[0].choices)
        self.assertEqual(cmds, {"read", "find", "data", "feed", "store", "crawl"})
        from acollect import mcp_server
        self.assertEqual(set(mcp_server.TOOLS), {"read_page", "find_web", "data_discover", "data_inspect", "data_run", "feed_watch", "store_search", "crawl_site"})
        out = mcp_server.call("read_page", {"url": self.base + "/a"}, self.cfg)
        self.assertEqual(out["title"], "A")

    def test_no_network_listener_in_mcp(self):
        src = (ROOT / "src/acollect/mcp_server.py").read_text()
        self.assertNotIn("sse", src.lower().replace("stdio", ""))
        self.assertNotIn("0.0.0.0", src)



# ── 엔진 차례와 변환 부품 ─────────────────────────────────────
@adapters.register("fetch", "fake_short")
def _fake_short(url, timeout, max_bytes, deny_hosts=()):
    return FetchResult(url, url, 200, b"<html><body><p>short summary text only</p></body></html>", "text/html", "fake_short")


@adapters.register("fetch", "fake_long")
def _fake_long(url, timeout, max_bytes, deny_hosts=()):
    body = b"<html><title>L</title><body><article><p>" + b"long text " * 60 + b"</p></article></body></html>"
    return FetchResult(url, url, 200, body, "text/html", "fake_long")


TLS_SEEN = []


@adapters.register("fetch", "fake_tls")
def _fake_tls(url, timeout, max_bytes, deny_hosts=()):
    TLS_SEEN.append(False)
    if True:
        raise RuntimeError("CertificateVerifyError")
    return _fake_long(url, timeout, max_bytes)


@adapters.register("extract", "fake_tiny")
def _fake_tiny(body, url, ctype):
    return {"title": "T", "markdown": "x" * 10}


@adapters.register("extract", "fake_table")
def _fake_table(body, url, ctype):
    return {"title": "", "markdown": "| a | b |\n" * 40}


class TestStep3(Base):
    def test_short_body_escalates_to_next_engine(self):
        self.cfg.fetch_engines = ["fake_short", "fake_long"]
        out = core.read(self.cfg, "https://x.example/")
        self.assertEqual(out["engine"], "fake_long")
        self.assertEqual(out["attempts"][0][0], "fake_short")
        self.assertIn("short_body", out["attempts"][0][1])

    def test_all_short_returns_longest_not_error(self):
        self.cfg.fetch_engines = ["fake_short"]
        out = core.read(self.cfg, "https://x.example/")
        self.assertEqual(out["engine"], "fake_short")
        self.assertEqual(out["attempts"], [])

    def test_min_chars_from_config(self):
        self.toml.write_text(self.toml.read_text() + "[quality]\nmin_chars = 5\n")
        cfg = config.load(self.toml)
        self.assertEqual(cfg.min_chars, 5)
        self.assertEqual(config.load().min_chars, 200)

    def test_extractor_fallback_picks_table_path(self):
        self.cfg.fetch_engines = ["fake_long"]
        self.cfg.extract_engines = ["fake_tiny", "fake_table"]
        out = core.read(self.cfg, "https://x.example/")
        self.assertEqual(out["extractor"], "fake_table")
        self.assertEqual(out["title"], "T")

    def test_tls_verify_always_on_and_opt_out_removed(self):
        self.cfg.fetch_engines = ["fake_tls"]
        TLS_SEEN.clear()
        with self.assertRaises(core.AllEnginesFailed):
            core.read(self.cfg, "https://bad-cert.example/")
        self.assertEqual(TLS_SEEN, [False])
        with self.assertRaises(TypeError):
            core.read(self.cfg, "https://bad-cert.example/", skip_tls_verify=True)  # type: ignore[call-arg]

    def test_cli_skip_tls_flag_removed(self):
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["read", "https://x/", "--skip-tls-verify"])

    def test_find_relaxes_site_query_and_keeps_host(self):
        calls = []

        def fake(query, **kw):
            calls.append(query)
            if "site:" in query or '"' in query:
                return []
            return [{"title": "r", "url": "https://www.reddit.com/r/x/comments/1/a/"},
                    {"title": "o", "url": "https://other.example/"}]
        adapters.register("search", "fake_s")(fake)
        self.cfg.search_engines = ["fake_s"]
        out = core.find(self.cfg, 'lantern "not a price cut" site:reddit.com', 5)
        self.assertEqual([r["url"] for r in out["results"]], ["https://www.reddit.com/r/x/comments/1/a/"])
        self.assertIn("reddit", out["relaxed"]["query"])
        self.assertEqual(len(calls), 3)

    def test_find_no_relax_when_results(self):
        out = core.find(self.cfg, "q", 10)
        self.assertNotIn("relaxed", out)


class TestHardBlock(unittest.TestCase):
    def test_hard_marker_blocks_even_big_page(self):
        body = b"<html>" + b"x" * 800000 + b"There was a problem providing the content you requested</html>"
        self.assertTrue(adapters.looks_blocked(200, body))
        self.assertFalse(adapters.looks_blocked(200, b"<html>" + b"x" * 120000 + b"</html>"))


class TestElsevier(Base):
    def test_target_parsing(self):
        from acollect.adapters import elsevier
        self.assertEqual(elsevier.target("https://doi.org/10.1016/j.example.2024.104000"), ("doi", "10.1016/j.example.2024.104000"))
        self.assertEqual(elsevier.target("https://www.sciencedirect.com/science/article/pii/S000000002400000X?via%3Dihub"), ("pii", "S000000002400000X"))
        self.assertIsNone(elsevier.target("https://doi.org/10.1038/x"))

    def test_not_applicable_is_silent_and_no_key_is_recorded(self):
        os.environ.pop("ELSEVIER_API_KEY", None)
        os.environ.pop("ELSEVIER_API_KEY_FILE", None)
        self.cfg.fetch_engines = ["elsevier_api", "fake_long"]
        out = core.read(self.cfg, "https://x.example/")
        self.assertEqual(out["attempts"], [])
        out = core.read(self.cfg, "https://doi.org/10.1016/j.x.2024.1")
        self.assertEqual(out["attempts"][0][0], "elsevier_api")
        self.assertIn("키 없음", out["attempts"][0][1])

    def test_plain_text_passthrough(self):
        res = FetchResult("u", "u", 200, b"Title\\n\\nBody text " * 30, "text/plain; charset=utf-8", "elsevier_api")
        doc, name = core._extract(self.cfg, res)
        self.assertEqual(name, "plain")


class TestResearchProviders(Base):
    def test_listed_free_and_contracts_valid(self):
        ids = {p["id"] for p in data.discover("", category="research")}
        self.assertEqual(ids, {"research.openalex.work", "research.openalex.search", "research.unpaywall.doi",
                               "research.crossref.work", "research.europepmc.search"})
        for pid in ids:
            spec = data.inspect(pid)
            self.assertEqual(spec["cost"], "free")
            self.assertTrue(spec["source"].startswith("https://"))

    def test_a_provider_marked_local_comes_first(self):
        mine = data._Entry({"id": "zz.mine", "category": "t", "title": "t", "description": "t", "inputs": {}, "outputs": "",
                            "source": "x", "cost": "free", "local": True}, lambda o: 1)
        everything = data._load() | {"zz.mine": mine}
        with mock.patch.object(data, "_load", lambda: everything):
            listed = data.discover("")
        self.assertEqual((listed[0]["id"], [p["local"] for p in listed].count(True)), ("zz.mine", 1))

    def test_doi_normalize_and_reject(self):
        from acollect.providers.research import scholarly as s
        self.assertEqual(s._doi({"doi": "https://doi.org/10.1/x"}), "10.1/x")
        self.assertEqual(s._doi({"doi": "doi:10.1/x"}), "10.1/x")
        with self.assertRaises(ValueError):
            s._doi({"doi": "abc"})
        with self.assertRaises(data.ProviderError):
            data.run("research.openalex.work", {})

    def test_pickers_keep_license_and_version(self):
        from acollect.providers.research import scholarly as s
        w = s.pick_openalex({"title": "T", "open_access": {"is_oa": True, "oa_status": "hybrid"},
                             "locations": [{"source": {"display_name": "Zenodo"}, "is_oa": True,
                                            "license": "cc-by-nc-nd", "version": "submittedVersion"}]})
        self.assertEqual((w["is_oa"], w["locations"][0]["license"], w["locations"][0]["version"]),
                         (True, "cc-by-nc-nd", "submittedVersion"))
        u = s.pick_unpaywall({"is_oa": True, "oa_locations": [{"host_type": "repository", "url_for_pdf": None,
                                                               "url_for_landing_page": "L", "license": None}]})
        self.assertEqual(u["locations"][0]["landing"], "L")
        c = s.pick_crossref({"message": {"title": ["T"], "issued": {"date-parts": [[2024, 5]]},
                                         "author": [{"given": "A", "family": "B"}], "license": [{"URL": "u"}]}})
        self.assertEqual((c["title"], c["issued"], c["authors"], c["license"]), ("T", [2024, 5], ["A B"], ["u"]))
        e = s.pick_europepmc({"hitCount": 1, "resultList": {"result": [{"pmid": "1", "isOpenAccess": "N"}]}})
        self.assertEqual((e["count"], e["results"][0]["is_open_access"]), (1, False))


class TestProviderHTTP(unittest.TestCase):
    """공통 HTTP 층: 가짜 opener·시계로 재시도·분류·간격을 본다(네트워크 없음)."""
    def setUp(self):
        from acollect.providers import _http
        self.h = _http
        _http._last.clear()
        self.slept = []
        self.clock = [0.0]

    def sleep(self, s):
        self.slept.append(round(s, 2))
        self.clock[0] += s

    def now(self):
        return self.clock[0]

    def opener_seq(self, seq):
        import io
        import urllib.error
        calls = []

        def op(req, timeout=None):
            item = seq[len(calls)]
            calls.append(req.full_url)
            if isinstance(item, int):
                raise urllib.error.HTTPError(req.full_url, item, "x", {"Retry-After": "2"} if item == 429 else {}, None)
            if isinstance(item, Exception):
                raise item
            return io.BytesIO(item)
        return op, calls

    def call(self, seq, **kw):
        op, calls = self.opener_seq(seq)
        try:
            return self.h.get_json("https://api.example.org/x", opener=op, sleep=self.sleep, now=self.now,
                                   min_interval=0, **kw), calls
        except self.h.ProviderHTTPError as e:
            return e, calls

    def test_429_is_not_asked_again(self):
        e, calls = self.call([429, b'{"ok": 1}'])
        self.assertEqual((e.kind, e.status, e.retry_after, len(calls), self.slept), ("rate_limited", 429, ("2",), 1, []))

    def test_404_and_403_not_retried(self):
        for code, kind in ((404, "not_found"), (403, "auth"), (400, "bad_request")):
            e, calls = self.call([code, b"{}"])
            self.assertEqual((e.kind, e.status, len(calls)), (kind, code, 1))

    def test_5xx_retried_until_limit(self):
        e, calls = self.call([500, 502, 504])
        self.assertEqual((e.kind, len(calls)), ("server", 3))

    def test_network_error_retried(self):
        import urllib.error
        r, calls = self.call([urllib.error.URLError("down"), b'{"a": 2}'])
        self.assertEqual(r, {"a": 2})

    def test_bad_json_is_bad_response_not_retried(self):
        e, calls = self.call([b"<html>", b"{}"])
        self.assertEqual((e.kind, len(calls)), ("bad_response", 1))
        e, calls = self.call([b"[1,2]"])
        self.assertEqual(e.kind, "bad_response")

    def test_deadline_stops_retries(self):
        e, calls = self.call([500, 500, 500], deadline=0.5)
        self.assertEqual(len(calls), 1)

    def test_min_interval_paces_same_host(self):
        self.h._pace("h", 0.5, self.sleep, self.now)
        self.h._pace("h", 0.5, self.sleep, self.now)
        self.assertEqual(self.slept, [0.5])

    def test_data_run_reports_kind(self):
        from acollect.providers.research import scholarly as sch
        orig = sch.get_json

        def boom(*a, **k):
            raise self.h.ProviderHTTPError("rate_limited", "HTTP 429", 429, 3)
        sch.get_json = boom
        try:
            with self.assertRaises(data.ProviderError) as cm:
                data.run("research.crossref.work", {"doi": "10.1/x"})
        finally:
            sch.get_json = orig
        self.assertEqual(cm.exception.kind, "rate_limited")
        self.assertIn("시도 3회", str(cm.exception))

    def test_policy_on_every_research_provider(self):
        for p in data.discover("", category="research"):
            pol = data.inspect(p["id"])["policy"]
            for k in ("auth", "rate", "min_interval", "data_license", "fulltext", "source"):
                self.assertIn(k, pol)
            self.assertTrue(pol["source"].startswith("https://"))


class TestOA(Base):
    def test_doi_parsing(self):
        from acollect.adapters import oa
        self.assertEqual(oa.doi_of("https://doi.org/10.1016/j.example.2024.104000"), "10.1016/j.example.2024.104000")
        self.assertEqual(oa.doi_of("https://dx.doi.org/10.1234/example-20-2649"), "10.1234/example-20-2649")
        self.assertIsNone(oa.doi_of("https://example.org/10.1016/x"))

    def test_repository_pdf_before_publisher_and_dedupe(self):
        from acollect.adapters import oa
        up = {"oa_locations": [
            {"host_type": "publisher", "url_for_pdf": "https://pub.example/a.pdf"},
            {"host_type": "repository", "url_for_pdf": "https://repo.example/a.pdf"},
            {"host_type": "repository", "url_for_pdf": None, "url_for_landing_page": "https://zenodo.org/records/12345678"}]}
        ox = {"locations": [{"is_oa": True, "pdf_url": "https://pub.example/a.pdf", "source": {"type": "journal"}},
                            {"is_oa": False, "pdf_url": "https://closed.example/a.pdf"}]}
        self.assertEqual(oa.pdf_candidates(up, ox), ["https://repo.example/a.pdf", "https://pub.example/a.pdf"])
        self.assertEqual(oa.landing_repos(up, None), ["https://zenodo.org/records/12345678"])
        self.assertEqual(oa.zenodo_record_id("https://zenodo.org/records/12345678"), "12345678")
        self.assertIsNone(oa.zenodo_record_id("https://example.org/records/1"))

    def test_jats_text(self):
        from acollect.adapters import oa
        xml = (b"<article><front><article-meta><title-group><article-title>T <i>x</i></article-title>"
               b"</title-group><abstract><p>Abs.</p></abstract></article-meta></front>"
               b"<body><sec><title>Intro</title><p>Body  one.</p></sec></body></article>")
        self.assertEqual(oa.jats_text(xml), "# T x\n\nAbs.\n\n## Intro\n\nBody one.")

    def test_default_order_puts_oa_after_elsevier(self):
        d = config._parse(config.DEFAULT_TOML)
        self.assertEqual(d["engines"]["fetch"][:2], ["elsevier_api", "oa_doi"])

    def test_pdf_goes_only_to_pdf_reader(self):
        res = FetchResult("u", "u", 200, b"%PDF-1.4 not really", "application/pdf", "oa_doi")
        calls = []
        orig = adapters.REGISTRY["extract"].get("pdftotext")

        def fake(body, url, ct):
            calls.append(ct)
            return {"title": "", "markdown": "pdf text"}
        adapters.REGISTRY["extract"]["pdftotext"] = fake
        try:
            doc, name = core._extract(self.cfg, res)
        finally:
            adapters.REGISTRY["extract"]["pdftotext"] = orig
        self.assertEqual((name, doc["markdown"], calls), ("pdftotext", "pdf text", ["application/pdf"]))

    def test_pdftotext_fallback_reads_tiny_pdf(self):
        import shutil as sh
        if not (sh.which("pdftotext") or os.path.exists("/opt/homebrew/bin/pdftotext")):
            self.skipTest("pdftotext 없음")
        objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R "
                b"/Resources << /Font << /F1 5 0 R >> >> >>",
                None,
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
        stream = b"BT /F1 12 Tf 10 50 Td (Hello open access) Tj ET"
        objs[3] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        out, offs = b"%PDF-1.4\n", []
        for i, o in enumerate(objs, 1):
            offs.append(len(out))
            out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
        x = len(out)
        out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs)
        out += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x
        doc = adapters.get("extract", "pdftotext")(out, "u", "application/pdf")
        self.assertIn("Hello open access", doc["markdown"])
        with self.assertRaises(Unavailable):
            adapters.get("extract", "pdftotext")(b"<html>no</html>", "u", "application/pdf")

    def test_provenance_in_output_and_store(self):
        @adapters.register("fetch", "fake_oa")
        def _f(url, timeout, max_bytes, deny_hosts=()):
            return FetchResult(url, "https://zenodo.org/records/1", 200, ("Body text " * 80).encode(),
                               "text/plain; charset=utf-8", "fake_oa",
                               {"oa_source": "zenodo", "oa_url": "https://zenodo.org/f.pdf",
                                "oa_license": "cc-by-nc-nd-4.0", "oa_version": "submittedVersion", "x": "drop"})
        self.cfg.fetch_engines = ["fake_oa"]
        st = Store(self.tmp / "store")
        out = core.read(self.cfg, "https://doi.org/10.1/x", store=st)
        self.assertEqual(out["provenance"]["oa_license"], "cc-by-nc-nd-4.0")
        self.assertNotIn("x", out["provenance"])
        meta = json.loads(sqlite3.connect(self.tmp / "store" / "meta.sqlite").execute(
            "select meta_json from items order by rowid desc limit 1").fetchone()[0])
        self.assertEqual(meta["provenance"]["oa_url"], "https://zenodo.org/f.pdf")

    def test_location_info_license_and_version(self):
        from acollect.adapters import oa
        up = {"oa_locations": [{"host_type": "repository", "url_for_pdf": None, "license": None,
                                "version": "submittedVersion", "url_for_landing_page": "https://zenodo.org/records/1"}]}
        ox = {"locations": [{"is_oa": True, "landing_page_url": "https://zenodo.org/records/1", "license": "cc-by-nc-nd"}]}
        self.assertEqual(oa.location_info(up, ox)["https://zenodo.org/records/1"],
                         {"license": "cc-by-nc-nd", "version": "submittedVersion"})

    def test_non_doi_is_silent(self):
        self.cfg.fetch_engines = ["oa_doi", "fake_long"]
        out = core.read(self.cfg, "https://x.example/")
        self.assertEqual(out["attempts"], [])


BSKY = json.dumps({"feed": [
    {"post": {"uri": "at://did:plc:r/app.bsky.feed.post/aaa", "author": {"handle": "reuters.com"},
              "record": {"text": "Fed holds rates steady reut.rs/AAA", "createdAt": "2026-12-19T09:00:00Z",
                         "embed": {"external": {"uri": "https://reut.rs/AAA"}}}}},
    {"post": {"uri": "at://did:plc:r/app.bsky.feed.post/bbb", "author": {"handle": "reuters.com"},
              "record": {"text": "Oil climbs on supply worries reut.rs/BBB", "createdAt": "2026-12-19T09:30:00Z",
                         "facets": [{"features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://reut.rs/BBB"}]}]}}},
    {"post": {"uri": "at://did:plc:x/app.bsky.feed.post/ccc", "author": {"handle": "someone.bsky.social"},
              "record": {"text": "reposted thing", "createdAt": "2026-12-19T09:40:00Z"}},
     "reason": {"$type": "app.bsky.feed.defs#reasonRepost"}},
    {"post": {"uri": "at://did:plc:r/app.bsky.feed.post/old", "author": {"handle": "reuters.com"},
              "record": {"text": "Old story reut.rs/OLD", "createdAt": "2026-12-18T01:00:00Z"}}},
]}).encode()


