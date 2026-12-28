"""원천이 물러나라고 한 답(429, 503, Retry-After가 온 것)은 저절로 다시 묻지 않는다. 상태와 받은 헤더 글자가 결과에 그대로 남는다.

연결 자리를 바꾸고 도구를 부르는 입구(mcp_server.call)부터 통째로 돈다. 세 길(논문 API, 나머지, 실패를 고쳐 적는 영상)이 같아야 한다."""
import http.client
import itertools
import json
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest import mock

from acollect import mcp_server, robots, transport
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
    def ask(self, way, answers):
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
            out = mcp_server.call("data_run", {"provider": provider, "options": options}, use_store=False)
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
