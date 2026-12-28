"""나가는 길 하나(transport)와 나오는 길 하나(sanitize_payload), 검색 JSON 모양 검증, 프록시 무시."""
from __future__ import annotations

import ast
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from acollect import adapters, cli, config, core, mcp_server, netguard, policy, transport, verdict
from acollect.adapters import RefusedStop, elsevier, oa, searchers
from acollect.providers import _http as prov_http
from acollect.store import Store

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "acollect"


class TestStaticSingleTransportGuard(unittest.TestCase):
    def test_no_direct_network_library_outside_transport(self):
        """transport.py 밖에서 curl_cffi·urllib.request·http.client·socket·requests·httpx를 직접 부르면 실패."""
        forbidden_modules = {"curl_cffi", "urllib.request", "http.client", "requests", "httpx"}
        violations = []
        for py in sorted(SRC_ROOT.rglob("*.py")):
            rel = py.relative_to(SRC_ROOT).as_posix()
            if rel == "transport.py":
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        name = alias.name
                        if name in forbidden_modules or (name == "socket" and rel != "netguard.py"):
                            violations.append(f"{rel}:{node.lineno} import {name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if mod in forbidden_modules or any(mod.startswith(f + ".") for f in forbidden_modules):
                        violations.append(f"{rel}:{node.lineno} from {mod} import ...")
                    if mod == "socket" and rel != "netguard.py":
                        violations.append(f"{rel}:{node.lineno} from socket import ...")
        self.assertEqual(violations, [], f"Direct network imports outside transport.py: {violations}")


class TestFakeProxyZeroHitsAllFourPaths(unittest.TestCase):
    """HTTP_PROXY/HTTPS_PROXY/ALL_PROXY(대소문자 포함)에 가짜 프록시를 두고 읽기·OA·Elsevier·검색·공급자 모두 접속 0건 검증."""

    def test_all_four_paths_zero_proxy_hits(self):
        proxy_hits: list[str] = []

        class FakeProxy(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                proxy_hits.append(f"GET {self.path}")
                self.send_response(200); self.end_headers(); self.wfile.write(b"PROXY_HIT")
            def do_CONNECT(self):
                proxy_hits.append(f"CONNECT {self.path}")
                self.send_response(200); self.end_headers()

        class FakeTarget(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path.startswith("/search"):
                    body = json.dumps({"results": [{"title": "T", "url": "https://example.org/x", "content": "S", "engines": ["b"]}], "unresponsive_engines": []}).encode()
                    ctype = "application/json"
                elif self.path.startswith("/pdf"):
                    body = b"%PDF-1.4 " + b"X" * 100
                    ctype = "application/pdf"
                elif self.path.startswith("/oa"):
                    body = json.dumps({"is_oa": True, "oa_locations": [{"host_type": "repository", "url_for_pdf": f"http://repo.example:{tport}/pdf"}]}).encode()
                    ctype = "application/json"
                else:
                    body = b"<html><body><article><p>" + b"Direct content ok. " * 20 + b"</p></article></body></html>"
                    ctype = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(body)

        psrv = ThreadingHTTPServer(("127.0.0.1", 0), FakeProxy)
        tsrv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTarget)
        pport, tport = psrv.server_address[1], tsrv.server_address[1]
        threading.Thread(target=psrv.serve_forever, daemon=True).start()
        threading.Thread(target=tsrv.serve_forever, daemon=True).start()

        proxy_env = {
            k: f"http://127.0.0.1:{pport}"
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
        }
        orig_allow = netguard.TEST_ALLOW_LOCALHOST
        try:
            netguard.TEST_ALLOW_LOCALHOST = True
            with mock.patch.dict(os.environ, proxy_env, clear=False):
                # 1) 읽기 (urllib + curl_cffi)
                r1 = adapters.get("fetch", "urllib")(f"http://127.0.0.1:{tport}/page", 5, 10000)
                self.assertEqual(r1.status, 200)
                r2 = adapters.get("fetch", "curl_cffi")(f"http://127.0.0.1:{tport}/page", 5, 10000)
                self.assertEqual(r2.status, 200)
                # 2) 검색 (SearXNG)
                s = searchers.search_searxng("q", base_url=f"http://127.0.0.1:{tport}", limit=5, timeout=5, min_interval=0.0)
                self.assertEqual(len(s["results"]), 1)
                # 3) OA (transport.request backend=curl_cffi 경유)
                with mock.patch.object(netguard, "check_and_pin_url",
                                       side_effect=lambda u, *a, **k: netguard.PinnedTarget(u, "http", "repo.example", tport, "127.0.0.1")):
                    r_oa = oa._get(f"http://repo.example:{tport}/pdf", 5, 10000)
                    self.assertTrue(r_oa.body.startswith(b"%PDF-"))
                # 4) Elsevier (transport.request backend=curl_cffi, require_https=False mock for local HTTP)
                with mock.patch.object(netguard, "check_and_pin_url",
                                       side_effect=lambda u, *a, **k: netguard.PinnedTarget(u, "http", "api.elsevier.com", tport, "127.0.0.1")):
                    r_el = transport.request(f"http://api.elsevier.com:{tport}/page", backend="curl_cffi", timeout=5, max_bytes=10000, allow_redirects=False)
                    self.assertEqual(r_el.status, 200)
                # 5) 학술 공급자 _http.get_bytes
                raw_p = prov_http.get_bytes(f"http://127.0.0.1:{tport}/page", min_interval=0, timeout=5, max_bytes=10000)
                self.assertIn(b"Direct content ok", raw_p)
            self.assertEqual(proxy_hits, [], f"Fake proxy was contacted! {proxy_hits}")
        finally:
            netguard.TEST_ALLOW_LOCALHOST = orig_allow
            psrv.shutdown()
            tsrv.shutdown()


class TestFourPathsDenyMaxBytesRefusalAndOutputSanitization(unittest.TestCase):
    def setUp(self):
        self._orig_resolve = netguard._resolve_ips
        netguard._resolve_ips = lambda h, p, resolver=None: ["93.184.216.34"]

    def tearDown(self):
        netguard._resolve_ips = self._orig_resolve

    def test_oa_max_bytes_16_propagates_truncated_true_and_deny_hosts_and_refusal_stops(self):
        """(1) 16바이트 한도 가짜 PDF -> len==16, truncated=True; (2) deny_hosts 적용; (3) 거절(403/402/429) 시 추가 호출 0건."""
        # (1) 16-byte PDF truncated=True
        def fake_req_pdf(url, **kw):
            if "openalex.org" in url:
                body = json.dumps({"open_access": {"is_oa": True}, "locations": [
                    {"is_oa": True, "pdf_url": "https://user:pw@repo.example/p.pdf?api_key=TOPSECRET#frag", "source": {"type": "repository"}}
                ]}).encode()
                return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)
            if "unpaywall.org" in url:
                return transport.TransportResponse(url, url, 404, b"{}", "application/json", {}, False)
            # PDF endpoint enforces caller max_bytes=16
            self.assertEqual(kw["max_bytes"], 16)
            return transport.TransportResponse(url, url, 200, b"%PDF-1.4 0123456", "application/pdf", {}, True)

        with mock.patch.object(transport, "request", side_effect=fake_req_pdf), \
             mock.patch.object(oa, "pdf_reader_available", return_value=True):
            res = oa.fetch_oa("https://doi.org/10.1016/j.test.2026.1", 5, 16, deny_hosts=("blocked.example",))
            self.assertEqual(len(res.body), 16)
            self.assertTrue(res.truncated)
            # oa_url 정제 확인 (user:pw, api_key, #frag 제거)
            self.assertNotIn("TOPSECRET", res.headers["oa_url"])
            self.assertNotIn("pw", res.headers["oa_url"])
            self.assertNotIn("#frag", res.headers["oa_url"])

        # (2) OA 후보 URL이 deny_hosts에 걸리면 policy.Denied로 즉시 차단
        def fake_req_deny(url, **kw):
            if "openalex.org" in url:
                body = json.dumps({"open_access": {"is_oa": True}, "locations": [
                    {"is_oa": True, "pdf_url": "https://comp.fnguide.com/secret.pdf", "source": {"type": "repository"}}
                ]}).encode()
                return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)
            if "unpaywall.org" in url:
                return transport.TransportResponse(url, url, 404, b"{}", "application/json", {}, False)
            netguard.check_and_pin_url(url, kw.get("deny_hosts", ()))
            raise AssertionError("should have been denied")

        with mock.patch.object(transport, "request", side_effect=fake_req_deny), \
             mock.patch.object(oa, "pdf_reader_available", return_value=True):
            with self.assertRaises(policy.Denied):
                oa.fetch_oa("https://doi.org/10.1016/j.test.2026.2", 5, 10000, deny_hosts=("fnguide.com",))

        # (3) OA 첫 PDF 후보가 403/402/429 거절이면 두 번째 후보·Europe PMC 호출 0건
        for code in (401, 402, 403, 429):
            seen = []
            def fake_req_refuse(url, **kw):
                seen.append(url)
                if "openalex.org" in url:
                    body = json.dumps({"open_access": {"is_oa": True}, "locations": [
                        {"is_oa": True, "pdf_url": "https://repo1.example/a.pdf", "source": {"type": "repository"}},
                        {"is_oa": True, "pdf_url": "https://repo2.example/b.pdf", "source": {"type": "repository"}},
                    ]}).encode()
                    return transport.TransportResponse(url, url, 200, body, "application/json", {}, False)
                if "unpaywall.org" in url:
                    return transport.TransportResponse(url, url, 404, b"{}", "application/json", {}, False)
                raise RefusedStop(f"oa_doi: HTTP {code}", verdict.STATUS_BLOCKED)

            with mock.patch.object(transport, "request", side_effect=fake_req_refuse), \
                 mock.patch.object(oa, "pdf_reader_available", return_value=True):
                with self.assertRaises(RefusedStop):
                    oa.fetch_oa("https://doi.org/10.1016/j.test.2026.3", 5, 10000)
            self.assertFalse(any("repo2.example" in u or "europepmc" in u for u in seen), f"code={code} continued: {seen}")

    def test_searxng_exact_origin_port_402_refusal_max_bytes_and_malformed_json_repros(self):
        """(1) 단일 포트 외 loopback 거부; (2) 402 거절 즉시 중단; (3) max_bytes 잘림→원천 오류; (4) 최상위 배열·숫자 항목·bool unresponsive→원천 오류."""
        # (1) 다른 loopback 포트 거부
        with self.assertRaises(policy.Denied):
            netguard.check_searxng_exact("http://127.0.0.1:9999/search?q=x", "http://127.0.0.1:8888")
        with self.assertRaises(policy.Denied):
            netguard.check_searxng_exact("http://localhost:8888/search?q=x", "http://127.0.0.1:8888")

        # (2) 402 거절 시 재시도·완화 0건 + 차단
        calls_402 = []
        def req_402(url, **kw):
            calls_402.append(url)
            raise RefusedStop("searxng: HTTP 402 접근 거절", verdict.STATUS_BLOCKED)

        cfg = config.load()
        cfg.search_min_interval = 0.0
        adapters.REGISTRY["search"]["_t_402"] = lambda q, **kw: searchers.search_searxng(q, requester=req_402, **kw)
        try:
            cfg.search_engines = ["_t_402"]
            with self.assertRaises(core.AllEnginesFailed) as ctx:
                core.find(cfg, '"quoted" site:example.org', limit=5)
            self.assertEqual(ctx.exception.result_status, verdict.STATUS_BLOCKED)
            self.assertEqual(len(calls_402), 1)
        finally:
            adapters.REGISTRY["search"].pop("_t_402", None)

        # (3) & (4) 깨진 JSON 모양 4종 + truncated JSON -> 예외 없이 모두 「원천 오류」, CLI rc=4, store status='원천 오류'
        malformed_cases = [
            ("top_array", b"[]", False),
            ("num_item", b'{"results": [123]}', False),
            ("bool_unresp_true", b'{"results": [], "unresponsive_engines": true}', False),
            ("bool_unresp_false", b'{"results": [], "unresponsive_engines": false}', False),
            ("truncated_json", b'{"results": [{"title": "x"}]}', True),
        ]
        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "store"
            st = Store(st_dir)
            try:
                for name, raw_b, trunc in malformed_cases:
                    def make_req(b=raw_b, tr=trunc):
                        return lambda u, **kw: transport.TransportResponse(u, u, 200, b, "application/json", {}, tr)
                    eng = f"_t_mal_{name}"
                    adapters.REGISTRY["search"][eng] = lambda q, _r=make_req(), **kw: searchers.search_searxng(q, requester=_r, **kw)
                    try:
                        cfg.search_engines = [eng]
                        cfg.store_root = st_dir
                        out = core.find(cfg, f"q-{name}", limit=5, store=st)
                        self.assertFalse(out["ok"], name)
                        self.assertEqual(out["result_status"], verdict.STATUS_ORIGIN_ERROR, name)
                        row = st.db.execute("SELECT status FROM items WHERE source=? ORDER BY id DESC LIMIT 1", (f"search:q-{name}",)).fetchone()
                        self.assertEqual(row[0], verdict.STATUS_ORIGIN_ERROR, name)
                        orig_load = config.load
                        config.load = lambda _p=None, _cfg=cfg: _cfg
                        try:
                            rc, cout = cli.run(["--no-store", "find", f"q-{name}"])
                            self.assertEqual(rc, 4, name)
                            self.assertEqual(cout["result_status"], verdict.STATUS_ORIGIN_ERROR, name)
                        finally:
                            config.load = orig_load
                    finally:
                        adapters.REGISTRY["search"].pop(eng, None)
            finally:
                st.close()

    def test_single_output_sanitizer_cleans_search_metadata_and_oa_provenance_in_both_response_and_store(self):
        """나오는 길 하나: 검색 제목·요약·공급원·OA provenance 모두 응답과 보관 양쪽에서 동일하게 정제."""
        dirty_search = {
            "results": [{
                "title": "Leak Authorization: Bearer SECRET_TITLE_TOK https://u:p@e.org/a?token=QTOK#f",
                "url": "https://u:p@example.org/doc?api_key=URLKEY#frag",
                "content": "Summary X-ELS-APIKey: ELS_SNIP_SECRET",
                "engines": ["eng_Authorization: Bearer ENG_TOK"],
            }],
            "unresponsive_engines": [["ddg", "err https://u:p@x.org/?key=UNRESP_KEY#h"]],
        }
        req_dirty = lambda u, **kw: transport.TransportResponse(u, u, 200, json.dumps(dirty_search).encode(), "application/json", {}, False)
        cfg = config.load()
        cfg.search_min_interval = 0.0
        adapters.REGISTRY["search"]["_t_dirty"] = lambda q, **kw: searchers.search_searxng(q, requester=req_dirty, **kw)
        try:
            with tempfile.TemporaryDirectory() as td:
                st = Store(Path(td) / "store")
                try:
                    cfg.search_engines = ["_t_dirty"]
                    out = core.find(cfg, "dirty-test", limit=5, store=st)
                    dump_out = json.dumps(out, ensure_ascii=False)
                    for secret in ("SECRET_TITLE_TOK", "QTOK", "#f", "URLKEY", "#frag", "ELS_SNIP_SECRET", "ENG_TOK", "UNRESP_KEY"):
                        self.assertNotIn(secret, dump_out, f"leaked in response: {secret}")
                    row = st.db.execute("SELECT meta_json, md_path FROM items ORDER BY id DESC LIMIT 1").fetchone()
                    stored_blob = row[0] + Path(row[1]).read_text(encoding="utf-8")
                    for secret in ("SECRET_TITLE_TOK", "QTOK", "URLKEY", "ELS_SNIP_SECRET", "ENG_TOK", "UNRESP_KEY"):
                        self.assertNotIn(secret, stored_blob, f"leaked in store: {secret}")
                finally:
                    st.close()
        finally:
            adapters.REGISTRY["search"].pop("_t_dirty", None)

    def test_provider_http_enforces_caller_max_bytes_at_transport(self):
        """providers/_http.py가 호출별 max_bytes를 transport.request에 바로 전달하고 초과 시 bad_response."""
        seen_max = []
        def fake_tr(url, **kw):
            seen_max.append(kw["max_bytes"])
            return transport.TransportResponse(url, url, 200, b"0123456789abcdef", "application/json", {}, True)
        with mock.patch.object(transport, "request", side_effect=fake_tr):
            with self.assertRaises(prov_http.ProviderHTTPError) as ctx:
                prov_http.get_bytes("https://api.openalex.org/works", min_interval=0, max_bytes=16, attempts=1)
        self.assertEqual(seen_max, [16])
        self.assertEqual(ctx.exception.kind, "bad_response")


if __name__ == "__main__":
    unittest.main(verbosity=2)
