"""원천이 물러나라고 한 답(429, 503, Retry-After가 온 것)은 저절로 다시 묻지 않는다. 상태와 받은 헤더 글자가 결과에 그대로 남는다.

연결 자리를 바꾸고 도구를 부르는 입구(mcp_server.call)부터 통째로 돈다. 세 길(논문 API, 나머지, 실패를 고쳐 적는 영상)이 같아야 한다."""
import dataclasses
import http.client
import itertools
import json
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest import mock

from acollect import cli, mcp_server, robots, transport
from acollect.providers import _gate, _http

SOON, LATER = (format_datetime(datetime.now(timezone.utc) + timedelta(seconds=s), usegmt=True) for s in (5, 3600))
WAYS = {"논문": ("research.unpaywall.doi", {"doi": "10.1234/example"}), "나머지": ("companies.gleif.record", {"lei": "HWUPKR0MPOU8FGXBT394"}),
        "영상": ("video.youtube.info", {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"})}
HEADERS = {"없음": [], "초": ["7"], "긴 초": ["86400"], "가까운 날짜": [SOON], "먼 날짜": [LATER], "날짜와 초": [SOON, "120"], "초와 날짜": ["120", SOON], "날짜 둘": [SOON, LATER],
           "초 둘": ["1", "120"], "셋": ["1", SOON, "120"], "빈 값": [""], "빈칸": [" "], "읽을 수 없는 값": ["soon"], "한 줄에 둘": [SOON + ", 120"]}
BODIES = {"온전함": b"{}", "시간 초과": TimeoutError("x"), "도중에 끊김": http.client.IncompleteRead(b"{", 9), "연결 끊김": ConnectionResetError("x")}
RECORD = json.dumps({"data": {"id": "HWUPKR0MPOU8FGXBT394", "attributes": {"lei": "HWUPKR0MPOU8FGXBT394", "entity": {"legalName": {"name": "x"}}}}}).encode()
SIDE = {"검색": ("research.europepmc.search", {"query": "x"})}
NAMES = (("Retry-After",), ("retry-after", "RETRY-AFTER"))


class NoAutomaticRetry(unittest.TestCase):
    def ask(self, way, answers, call=None):
        """answers는 요청마다의 (상태, 헤더의 이름, 헤더의 값, 본문)이나 예외. 모자라면 마지막 것을 되풀이한다. (요청 수, 쉰 횟수, 결과)"""
        asked, slept = [], []

        class Answer:
            def __init__(self, status, names, values, body):
                self.status, self.body = status, body
                self.pairs = [("Content-Type", "application/json"), *zip(itertools.cycle(names), values)]

            def getheaders(self):
                return self.pairs

            def getheader(self, name):
                return None

            def read(self, limit):
                if isinstance(self.body, Exception):
                    raise self.body
                return self.body

        class Connection:
            sock = None

            def __init__(self, *a):
                pass

            def request(self, *a, **kw):
                asked.append(1)

            def getresponse(self):
                answer = answers[min(len(asked), len(answers)) - 1]
                if isinstance(answer, Exception):
                    raise answer
                return Answer(*answer)

            def close(self):
                pass

        real = _http.get_bytes
        pinned = SimpleNamespace(pinned_ip="192.0.2.1", host="api.example.org", port=443, scheme="https")
        _http._last.clear()
        robots.clear_cache()
        with mock.patch.object(transport, "_validate_hop", return_value=pinned), mock.patch.object(transport, "_PinnedHTTPSConnection", Connection), \
                mock.patch.object(transport, "ssl_context", return_value=None), mock.patch.object(robots, "check_allowed"), mock.patch.object(_gate, "_pace"), mock.patch.object(_http, "_pace"), \
                mock.patch.object(_gate.time, "sleep", slept.append), mock.patch.object(_http, "get_bytes", lambda *a, **kw: real(*a, **kw | {"sleep": slept.append})):
            provider, options = (WAYS | SIDE)[way]
            out = call(provider, options) if call else mcp_server.call("data_run", {"provider": provider, "options": options}, use_store=False)
        return len(asked), len(slept), out

    def test_every_mix(self):
        seen = 0
        for way, status, (name, values), (how, body), names in itertools.product(WAYS, (429, 503, 500, 502, 504), HEADERS.items(), BODIES.items(), NAMES):
            with self.subTest(way=way, status=status, header=name, body=how, names=names):
                asked, slept, out = self.ask(way, [(status, names, values, body)])
                once = status in (429, 503) or bool(values)
                self.assertEqual((asked, slept), (1, 0) if once else (3, 2))
                self.assertEqual((out["ok"], out["http_status"], out.get("retry_after")), (False, status, values or None))
                seen += 1
        self.assertEqual(seen, 3 * 5 * 14 * 4 * 2)

    def test_it_does_not_go_on_even_if_the_next_answer_would_be_good(self):
        good = (200, (), [], b"{}")
        for way, status in itertools.product(WAYS, (429, 503)):
            asked, _, out = self.ask(way, [(status, NAMES[0], [SOON, "120"], b""), good])
            self.assertEqual((asked, out["ok"], out["retry_after"]), (1, False, [SOON, "120"]))

    def test_it_stops_when_a_later_answer_says_so(self):
        """통신 실패 뒤에 다시 물어 429나 503을 받으면 거기서 끝난다."""
        for way, status in itertools.product(WAYS, (429, 503)):
            asked, slept, out = self.ask(way, [TimeoutError("x"), (status, NAMES[0], ["9"], TimeoutError("x")), (200, (), [], b"{}")])
            self.assertEqual((asked, slept, out["http_status"], out["retry_after"]), (2, 1, status, ["9"]))

    def test_other_failures_as_before(self):
        for way in WAYS:
            for answer in (TimeoutError("x"), ConnectionRefusedError("x"), *((200, (), [], b) for b in list(BODIES.values())[1:])):
                asked, slept, out = self.ask(way, [answer])
                self.assertEqual((asked, slept, out["ok"]), (3, 2, False))
                self.assertFalse({"http_status", "retry_after"} & set(out))
            for status in (400, 401, 402, 403, 404, 407, 410):
                asked, _, out = self.ask(way, [(status, NAMES[0], ["1"], b"")])
                self.assertEqual((asked, out["http_status"], out["retry_after"]), (1, status, ["1"]))

    def test_a_cut_success_answer_keeps_the_header_and_is_not_asked_again(self):
        """성공 상태의 본문이 끊겨도 이미 받은 Retry-After는 남고 다시 묻지 않는다."""
        for way, (how, body), names in itertools.product(WAYS, list(BODIES.items())[1:], NAMES):
            with self.subTest(way=way, body=how, names=names):
                asked, slept, out = self.ask(way, [(200, names, [SOON, "120"], body)])
                self.assertEqual((asked, slept, out["ok"], out.get("retry_after")), (1, 0, False, [SOON, "120"]))
                self.assertNotIn("http_status", out)

    def test_a_success_body_shorter_than_its_length_is_a_failure(self):
        """Content-Length보다 짧게 온 본문은 JSON으로 읽혀도 성공이 아니다."""
        for way in WAYS:
            with self.subTest(way=way, header="없음"):
                asked, slept, out = self.ask(way, [(200, ("Content-Length",), ["999"], RECORD)])
                self.assertEqual((asked, slept, out["ok"]), (3, 2, False))
            with self.subTest(way=way, header="Retry-After"):
                asked, slept, out = self.ask(way, [(200, ("Content-Length", "Retry-After"), ["999", "7"], RECORD)])
                self.assertEqual((asked, slept, out["ok"], out.get("retry_after")), (1, 0, False, ["7"]))

    def test_a_length_given_twice_is_checked_on_both_ways(self):
        """같은 길이가 두 번 오면 그 수로 견주고, 서로 다르거나 수가 아닌 것이 섞이면 본문과 상관없이 실패다."""
        size, huge = str(len(RECORD)), "1" * 6000
        short = [("Content-Length",), [f"999, 999"]], [("Content-Length", "content-length"), ["999", "999"]], [("Content-Length",), ["999,0999"]], \
            [("Content-Length",), [huge]], [("Content-Length",), [f"{huge}, {huge}"]]
        conflict = [("Content-Length",), [f"{size}, 999"]], [("Content-Length",), [f"{size}, x"]], [("Content-Length",), [f"{size},"]], \
            [("Content-Length", "content-length"), [size, "999"]], [("Content-Length", "content-length"), [size, "?"]], [("Content-Length",), [f"{huge}, {size}"]]
        whole = [("Content-Length",), [f"{size}, {size}"]], [("Content-Length", "CONTENT-LENGTH"), [size, "0" + size]]
        for way in WAYS:
            plain, _, bare = self.ask(way, [(200, (), [], RECORD)])      # 헤더 없는 답의 결과와 같아야 한다
            for names, values in (*short, *conflict):
                with self.subTest(way=way, values=[v[:20] for v in values], retry=False):
                    asked, slept, out = self.ask(way, [(200, names, values, RECORD)])
                    self.assertEqual((asked, slept, out["ok"]), (3, 2, False))
                with self.subTest(way=way, values=[v[:20] for v in values], retry=True):
                    each = [names[i % len(names)] for i in range(len(values))]
                    asked, slept, out = self.ask(way, [(200, (*each, "Retry-After"), [*values, "7"], RECORD)])
                    self.assertEqual((asked, slept, out["ok"], out.get("retry_after")), (1, 0, False, ["7"]))
            for names, values in whole:
                with self.subTest(way=way, values=values):
                    asked, slept, out = self.ask(way, [(200, names, values, RECORD)])
                    self.assertEqual((asked, slept, out.get("ok", True)), (plain, 0, bare.get("ok", True)))

    def test_the_command_line_says_the_same(self):
        """CLI의 data run도 실패로 내고 요청 횟수와 헤더 순서가 같다."""
        def run(provider, options):
            rc, out = cli.run(["data", "run", provider, "--options", json.dumps(options)])
            return dict(out, rc=rc)
        for way, (how, body) in itertools.product(WAYS, list(BODIES.items())[1:]):
            with self.subTest(way=way, body=how):
                asked, slept, out = self.ask(way, [(200, NAMES[1], [SOON, "120"], body)], call=run)
                self.assertEqual((asked, slept, out["ok"], out["rc"], out.get("retry_after")), (1, 0, False, 5, [SOON, "120"]))      # 5: 받지 못함
                self.assertNotIn("http_status", out)

    def test_a_cut_side_request_keeps_the_first_results_and_tells_the_header(self):
        first = b'{"hitCount": 0, "resultList": {"result": []}}'
        for how, body in list(BODIES.items())[1:]:
            with self.subTest(body=how):
                asked, slept, out = self.ask("검색", [(200, (), [], first), (200, NAMES[1], [SOON, "120"], body), (200, (), [], b"{}")])
                said = out["data"]["not_received"]
                self.assertEqual((asked, slept, out.get("ok", True), said["retry_after"]), (2, 0, True, [SOON, "120"]))
                self.assertNotIn("http_status", said)

    def test_a_body_over_the_size_limit_is_not_taken_for_a_cut_one(self):
        """크기 한도에 걸린 답은 길이가 달라도 통신 실패로 보지 않고 다시 묻지 않는다."""
        answer = transport.TransportResponse(url="u", final_url="u", status=200, body=b"x" * 5, content_type="", headers={"Content-Length": "100"}, truncated=True)
        source = {"hosts": ("api.example.org",), "min_interval": 0, "robots_checked": ()}
        for call in (lambda: _http.get_bytes("https://api.example.org/x", max_bytes=5), lambda: _gate.fetch(source, "https://api.example.org/x")):
            asked = []
            with mock.patch.object(transport, "request", lambda *a, **kw: asked.append(1) or answer), mock.patch.object(_gate, "_pace"), mock.patch.object(_http, "_pace"):
                with self.assertRaises(_http.ProviderHTTPError) as caught:
                    call()
            self.assertEqual((len(asked), caught.exception.kind), (1, "bad_response"))

    def test_a_whole_body_is_accepted_whatever_the_length_header_says_about_itself(self):
        for way in ("나머지",):
            for names, values in (((), []), (("Content-Length",), [str(len(RECORD))]), (("Content-Length",), ["?"]), (("Retry-After",), ["7"])):
                with self.subTest(header=values):
                    plain, _, _ = self.ask(way, [(200, (), [], RECORD)])      # 이 공급자가 원래 묻는 횟수
                    asked, slept, out = self.ask(way, [(200, names, values, RECORD)])
                    self.assertEqual((asked, slept, out.get("ok", True)), (plain, 0, True))
        answer = transport.TransportResponse(url="u", final_url="u", status=200, body=b"{}", content_type="", headers={"Content-Length": "2"})
        for headers in ({"Content-Length": "2"}, {}, {"Content-Length": "?"}):
            with mock.patch.object(transport, "request", return_value=dataclasses.replace(answer, headers=headers)), mock.patch.object(_http, "_pace"):
                self.assertEqual(_http.get_bytes("https://api.example.org/x"), b"{}")

    def test_a_side_request_that_fails_is_told(self):
        """둘째 요청만 실패하면 받은 것을 내고, 실패한 쪽의 상태와 헤더 글자를 not_received에 남긴다. 다시 묻지 않는다."""
        first = json.dumps({"title": "x", "thumbnail_url": "https://i.ytimg.com/vi/aaaaaaaaaaa/hq.jpg"}).encode()
        for status in (429, 503, 500):
            asked, slept, out = self.ask("영상", [(200, (), [], first), (status, NAMES[1], [SOON, "120"], TimeoutError("x")), (200, (), [], b"")])
            self.assertEqual((asked, slept, out["ok"] if "ok" in out else True, out["data"]["title"]), (2, 0, True, "x"))
            self.assertEqual(out["data"]["not_received"], {"what": "영상 쪽", "http_status": status, "retry_after": [SOON, "120"]})
            none = b'{"hitCount": 0, "resultList": {"result": []}}'
            asked, slept, out = self.ask("검색", [(200, (), [], none), (status, NAMES[1], [SOON, "120"], TimeoutError("x")), (200, (), [], b"{}")])
            said = out["data"]["not_received"]
            self.assertEqual((asked, slept, said["http_status"], said["retry_after"]), (2, 0, status, [SOON, "120"]))
        asked, _, out = self.ask("나머지", [(200, (), [], RECORD), (404, NAMES[0], ["9"], b"")])      # 없음(404)으로 넘기는 길에서도 버리지 않는다
        self.assertEqual((asked, out.get("http_status"), out.get("retry_after")), (2, 404, ["9"]))

    def test_nothing_reads_the_time_out_of_the_header(self):
        """헤더를 풀이하는 코드가 없다. 묻는 곳은 왔는지만 본다."""
        import inspect
        for module in (transport, _http, _gate, mcp_server):
            source = inspect.getsource(module)
            self.assertNotRegex(source, r"parsedate|float\(.*retry|int\(.*retry|_retry_after\(")


if __name__ == "__main__":
    unittest.main()
