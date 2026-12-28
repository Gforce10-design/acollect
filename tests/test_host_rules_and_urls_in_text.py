"""호스트 규칙, IPv6 리터럴 미지원, 문장 속 주소의 경계, 여러 모양의 정상 주소."""
from __future__ import annotations

import json
import unittest

from acollect import adapters, config, core, netguard, policy, transport, verdict
from acollect.adapters import searchers
from url_shapes import ORDINARY


class TestHostAndEmbeddedUrl(unittest.TestCase):
    def test_01_host_validation_rejects_space_control_hyphen_length_and_ipv6_literal(self):
        """호스트 규칙: 공백·제어문자·앞뒤 하이픈·63자/253자 초과·밑줄·IPv6 리터럴 모두 거부."""
        bad_urls = [
            "https://bad host.example/a",
            "https://bad\x07host.example/a",
            "https://bad\thost.example/a",
            "https://-leading.example/a",
            "https://trailing-.example/a",
            "https://under_score.example/a",
            f"https://{'a' * 64}.example/a",
            f"https://{'.'.join(['a' * 60] * 5)}.com/a",
            "http://[2001:db8::1]/path",
            "http://[::1]/",
        ]
        for u in bad_urls:
            self.assertIsNone(netguard.parse_http_url(u), f"must reject {u!r}")
            self.assertEqual(netguard.sanitize_url(u), netguard.INVALID_URL_PLACEHOLDER, f"must replace {u!r}")

        # 정상: IPv4, 영문 도메인, 한글 IDNA 도메인
        p_ipv4 = netguard.parse_http_url("http://93.184.216.34:8080/x")
        self.assertIsNotNone(p_ipv4)
        self.assertEqual((p_ipv4.host, p_ipv4.port), ("93.184.216.34", 8080))

        p_ko = netguard.parse_http_url("https://한글도메인.kr/news?p=1")
        self.assertIsNotNone(p_ko)
        self.assertTrue(p_ko.host.startswith("xn--") and p_ko.host.endswith(".kr"))

    def test_02_search_rejects_host_with_space_as_origin_error(self):
        """검색 결과에 공백이 든 호스트 1건만 오면 원천 오류."""
        bad_search = json.dumps({
            "results": [{"title": "SpaceHost", "url": "https://bad host.example/a", "content": "x", "engines": ["b"]}],
            "unresponsive_engines": [],
        }).encode()
        req = lambda u, **kw: transport.TransportResponse(u, u, 200, bad_search, "application/json", {}, False)
        cfg = config.load()
        cfg.search_min_interval = 0.0
        adapters.REGISTRY["search"]["_t_space"] = lambda q, **kw: searchers.search_searxng(q, requester=req, **kw)
        try:
            cfg.search_engines = ["_t_space"]
            out = core.find(cfg, "spacehost", limit=5)
            self.assertFalse(out["ok"])
            self.assertEqual(out["result_status"], verdict.STATUS_ORIGIN_ERROR)
        finally:
            adapters.REGISTRY["search"].pop("_t_space", None)

    def test_03_embedded_urls_in_text_no_leftover_fragments(self):
        """문장 속 주소 축약: IPv6 리터럴은 [링크], 유효 호스트는 [링크: 호스트]로 줄어 경로·쿼리·조각·비밀값이 남지 않는다."""
        # 1) 문장 속 IPv6 리터럴: 경로·쿼리·조각이 남지 않고 통째로 [링크]
        s_ipv6 = "연결 대상 http://[2001:db8::1]/secret/path?token=SECRET#frag 끝."
        c_ipv6 = netguard.sanitize_text(s_ipv6)
        self.assertEqual(c_ipv6, "연결 대상 [링크] 끝.")

        # 2) 마크다운 링크 [글](https://...)
        s_md = "참고: [공식 글](https://u:p@example.org/doc?api_key=TOPSECRET#sec)."
        c_md = netguard.sanitize_text(s_md)
        self.assertEqual(c_md, "참고: [공식 글]([링크: example.org]")
        self.assertNotIn("TOPSECRET", c_md)

        # 3) 위키피디아 괄호가 든 정상 주소
        s_wiki = "위키 참고(https://en.wikipedia.org/wiki/Python_(programming_language))."
        c_wiki = netguard.sanitize_text(s_wiki)
        self.assertEqual(c_wiki, "위키 참고([링크: en.wikipedia.org]")

        # 4) 쉼표로 붙은 두 주소 (쉼표 구분자 보존, 두 호스트 모두 남고 비밀값 미잔존)
        s_comma = "https://a.example/x?token=T1,https://b.example/y?key=T2#frag"
        c_comma = netguard.sanitize_text(s_comma)
        self.assertEqual(c_comma, "[링크: a.example],[링크: b.example]")
        self.assertNotIn("T1", c_comma)
        self.assertNotIn("T2", c_comma)

        # 5) 한글 문장 바로 뒤 주소
        s_ko = "공식발표https://example.org/ok?token=S1#frag"
        c_ko = netguard.sanitize_text(s_ko)
        self.assertEqual(c_ko, "공식발표[링크: example.org]")

    def test_04_ordinary_urls_of_every_shape_are_accepted(self):
        """실제 쪽 주소에서 흔한 모양들을 하나도 잘못 거절하지 않는다."""
        self.assertEqual([u for u in ORDINARY if netguard.parse_http_url(u) is None], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
