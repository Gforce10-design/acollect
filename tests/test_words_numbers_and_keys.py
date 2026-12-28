"""찾는 말을 버리지 않는다, JSON의 정상 값과 숫자를 바꾸지 않는다, 가릴 것은 가린다."""
from __future__ import annotations

import json
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from acollect import core, netguard, verdict  # noqa: E402

CT = "application/json; charset=utf-8"


def judge(text):
    return verdict.classify(markdown=netguard.sanitize_json_text(text), raw_body=text.encode(), http_status=200, url="https://a.example/x", content_type=CT)


class WordsNumbersAndKeys(unittest.TestCase):
    def test_1_no_search_word_is_ever_lost(self):
        for q, want in (
            ("HBM OR DRAM OR NAND 가격 전망 2026", "HBM DRAM NAND 가격 전망 2026"),
            ("CPI OR PPI 발표일", "CPI PPI 발표일"), ("rail OR tram OR metro policy", "rail tram metro policy"), ("Portland OR weather", "Portland OR weather"), ("OR", "OR"),
            ("Acme lantern Phase 3 first street lit OR Phase 2b US 2026", "Acme lantern Phase 3 first street lit Phase 2b US 2026"),
            ("푸른전자 실적", "푸른전자 실적"), ("OREGON or Ohio", "OREGON or Ohio"), ("", ""),
        ):
            self.assertEqual(core._normalize_search_query(q), want)
        for q in ("site:sec.gov OR site:hkexnews.hk 임상 공시", '"rate hike" OR "rate cut" Fed', "(HBM OR DRAM) 가격", "filetype:pdf OR 보고서 반도체", 'glossary "input OR output" examples', 'intitle:"input OR output"', "HBM OR DRAM -루머 가격"):
            self.assertEqual(core._normalize_search_query(q), q, "연산자가 있으면 그대로")
        rnd = random.Random(1)
        for _ in range(2000):
            words = [rnd.choice(["HBM", "OR", "가격", "site:a.com", '"b', 'c"', "2026", "or"]) for _ in range(rnd.randint(0, 9))]
            got = core._normalize_search_query(" ".join(words)).split()
            self.assertEqual([w for w in got if w != "OR"], [w for w in words if w != "OR"])

    def test_2_the_sent_query_is_shown(self):
        row = {"title": "HBM 가격", "url": "https://a.example/1", "snippet": "HBM"}
        with mock.patch.object(core, "_search_once", return_value=([row], [], 0, "searxng")) as sent:
            out = core.find(mock.Mock(deny_hosts=[]), "HBM OR DRAM 가격", limit=3)
        self.assertEqual((sent.call_args[0][1], out["query"], out["query_sent"]), ("HBM DRAM 가격", "HBM OR DRAM 가격", "HBM DRAM 가격"))

    def test_3_short_queries_may_want_the_home_page(self):
        rows = [{"title": "AcmeLab", "url": "https://acmelab.example/", "snippet": "AcmeLab"}, {"title": "AcmeLab 소식", "url": "https://n.example/1", "snippet": "AcmeLab"}]
        self.assertEqual(core._rerank_search_results("AcmeLab", rows)[0]["url"], "https://acmelab.example/")

    def test_4_ordinary_json_is_returned_byte_for_byte(self):
        for text in (
            '{"price":71200.10,"eps":1.50,"big":12345678901234567890.123,"n":1e400}',
            '{"code":"000001","key":"PER","sort_key":"date","session":"정규장","primaryKey":"id_1"}',
            '[ {"a" : 1 , "a":2}, null,\n "\\u003ctag\\u003e", "https:\\/\\/a.example\\/b" ]',
            "[]", "3.10",
        ):
            self.assertEqual(netguard.sanitize_json_text(text), text)
        text = '{"link":"https://n.example/a?id=3&page=2","body":"보기 https://n.example/b, 끝"}'
        self.assertEqual(netguard.sanitize_json_text(text), text, "주소는 자료다")

    def test_5_secrets_are_hidden_in_every_shape(self):
        s = "Zq9" + "x7K" * 8
        shapes = [  # 어떤 모양이든 값이 통째로 사라져야 한다
            '{"api_key":"%s"}', '{"apiKey" : "%s"}', '{"accessToken":"%s"}', '{"client_secret":"%s"}', '{"X-Api-Key":"%s"}',
            '{"\\u0074oken":"%s"}', '{"a":{"token":"%s"},"a":1}', '{"password":["%s"]}', '{"secret":{"value":"%s","n":1}}',
            '{"key":"%s"}', '{"session":"%s"}', '{"note":"Authorization: Bearer %s"}', '{"u":"https:\\/\\/a.example\\/p?token\\u003d%s"}',
            '{"refresh_token":\n\t"%s"}', '{"auth":"%s"}', '{"token":{"%s":1}}', '{"secret":[[{"a":["%s"]}],1]}',
        ]
        for shape in shapes:
            got = netguard.sanitize_json_text(shape % s)
            self.assertNotIn(s, got, shape)
            self.assertIn("REDACTED", got, shape)
        for text in ('{"token":123456789012}', '{"token":[123456789012,true]}', '{"password":{"a":123456789012}}'):
            self.assertNotIn("123456789012", netguard.sanitize_json_text(text))
        for text in ('{"token":"%s', '{"x":1,"password":"%s","y":', '{"note":"%s"', "not json %s", "[" * 100000 + '"%s"'):
            self.assertEqual(netguard.sanitize_json_text(text % s), "", "읽을 수 없으면 싣지 않는다")
        got = json.loads(netguard.sanitize_json_text('{"secret":{"v":"%s"},"after":"보임","list":[{"token":"%s"},{"p":1.10}]}' % (s, s)))
        self.assertEqual((got["after"], got["secret"], got["list"][1]["p"]), ("보임", "REDACTED", 1.1))

    def test_5b_url_values_are_judged_by_the_decoded_name(self):
        from urllib.parse import quote
        s = "Zq9" + "x7K" * 8
        inner = "https://b.example/cb?" + "to" + "ken=" + s
        shapes = ["https://a.example/p?%%74oken=%s", "https://a.example/p?x=1&api%%5Fkey=%s", "https://a.example/p?%%2574oken=%s&y=2", "/p?acc%%65ss_token=%s",
                  "https://a.example/#%%74oken=%s", "https://%s@a.example/p", "https://u:%s@a.example/p", "wss://a.example/s?sig%%6Eature=%s",
                  "https://a.example/p?a=1;to%%6ben=%s", "https://a.example/p?client_s%%65cret=%s"]
        texts = [x % s for x in shapes] + ["https://a.example/go?next=" + quote(inner, safe=""), "https://a.example/go?next=" + quote(quote(inner, safe=""), safe="")]
        for text in texts:
            got = json.loads(netguard.sanitize_json_text(json.dumps({"u": text, "t": "보기 " + text + " 끝"})))
            for v in got.values():
                self.assertNotIn(s, v, text)
                self.assertIn("REDACTED", v, text)
            self.assertTrue(got["t"].endswith(" 끝"))
        for text in ("https://a.example/p?q=%EC%82%BC%EC%84%B1&page=2#top", "https://a.example/s?u=https%3A%2F%2Fb.example%2Fx%3Fid%3D3", "https://a.example/a%20b?x=1+2&y=", "a=1&b=2?", "메일 kim@a.example 문의"):
            self.assertEqual(json.loads(netguard.sanitize_json_text(json.dumps(text))), text)

    def test_6_random_json_keeps_shape_and_hides_secrets(self):
        rnd = random.Random(7)
        secret = "sk9" + "Ab3" * 9

        def make(depth):
            pick = rnd.random()
            if depth and pick < 0.35:
                return {rnd.choice(["name", "token", "apiKey", "key", "가격", 'q"uote', "a\\b"]) + rnd.choice(["", str(rnd.randint(0, 9))]): make(depth - 1) for _ in range(rnd.randint(0, 4))}
            if depth and pick < 0.6:
                return [make(depth - 1) for _ in range(rnd.randint(0, 4))]
            return rnd.choice([1, 2.5, None, True, "글", 'a"b,:{[', "\\", "PER"])

        def plant(v):
            return {"wrap": v, "api_key": secret, "in": [{"accessToken": secret}]}
        for _ in range(1500):
            text = json.dumps(plant(make(4)), ensure_ascii=rnd.random() < 0.5, indent=rnd.choice([None, 1]))
            got = netguard.sanitize_json_text(text)
            self.assertNotIn(secret, got)
            self.assertEqual(json.loads(got)["api_key"], "REDACTED")
            self.assertNotIn(secret, netguard.sanitize_json_text(text[: rnd.randint(0, len(text))]))

    def test_7_json_status(self):
        for text, want in (('{"a":1}', verdict.STATUS_RECEIVED), ("[1]", verdict.STATUS_RECEIVED), ("{}", verdict.STATUS_UNVERIFIED), ("[]", verdict.STATUS_UNVERIFIED),
                           ("null", verdict.STATUS_UNVERIFIED), ('{"error":"no such code"}', verdict.STATUS_UNVERIFIED), ('{"success":false}', verdict.STATUS_UNVERIFIED), ('{"a":1', verdict.STATUS_ORIGIN_ERROR), ("temp 3.1", verdict.STATUS_ORIGIN_ERROR),
                           ('{"t":NaN}', verdict.STATUS_ORIGIN_ERROR), ('[Infinity]', verdict.STATUS_ORIGIN_ERROR), ('[-Infinity]', verdict.STATUS_ORIGIN_ERROR),
                           ('{"t":1e400,"u":0.1234567890123456789}', verdict.STATUS_RECEIVED),
                           ('{"error":null,"a":1}', verdict.STATUS_RECEIVED)):
            self.assertEqual(judge(text).status, want, text)

    def test_8_reference_heading_styles(self):
        prose = "This paper introduces a simple way to count birds on coastal wetlands. " * 12
        html = ("<html><body><article><h1>T</h1><p>%s</p><h2>References</h2><ol><li>R</li></ol></article></body></html>" % prose).encode()
        for head in ("## References", "## **References**", "5. References", "**Bibliography**", "### 참고 문헌"):
            v = verdict.classify(markdown="# T\n\n%s\n\n%s\n\n1. R" % (prose, head), raw_body=html, http_status=200, url="https://a.example/p", content_type="text/html")
            self.assertEqual(v.status, verdict.STATUS_RECEIVED, head)
        v = verdict.classify(markdown="# T\n\n%s\n\n## References\n" % prose, raw_body=html, http_status=200, url="https://a.example/p", content_type="text/html")
        self.assertEqual((v.status, v.reason), (verdict.STATUS_PARTIAL, "missing_references"), "제목만 남고 항목이 없다")
        for after in ("## Acknowledgements\n\nWe thank all.", "**Funding**\n\nNone.", "Acknowledgments\n\nWe thank all.", "### 감사의 말\n\n고맙습니다."):
            v = verdict.classify(markdown="# T\n\n%s\n\n## References\n\n%s\n" % (prose, after), raw_body=html, http_status=200, url="https://a.example/p", content_type="text/html")
            self.assertEqual(v.reason, "missing_references", after)


if __name__ == "__main__":
    unittest.main()
