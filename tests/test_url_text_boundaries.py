"""netguard: 문장 속 주소와 조각, 문장부호의 경계."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from acollect import netguard

from url_shapes import ORDINARY


class TestNetguardFixes(unittest.TestCase):
    def test_01_secret_redaction_with_brackets_and_parens_completely_removed(self):
        """1) 인증값에 (, ), [, ]가 든 합성 값이 네 규칙 모두에서 남김없이 전부 가려진다."""
        secret = "SYNTH(a)[b]c(d)e[f]"
        samples = [
            f"Authorization: Bearer {secret}",
            f"Authorization: Basic {secret}",
            f"x-els-apikey: {secret}",
            f"x-api-key={secret}",
            f"api_key={secret}",
            f"access_token={secret}",
            f"token={secret}",
            f"secret:{secret}",
            f"password={secret}",
            f"passwd={secret}",
        ]
        for s in samples:
            cleaned = netguard.sanitize_text(s)
            self.assertIn("REDACTED", cleaned, f"must redact: {s!r} -> {cleaned!r}")
            for piece in ("SYNTH", "(a)", "[b]", "(d)", "[f]"):
                self.assertNotIn(piece, cleaned, f"leaked {piece!r} from {s!r} -> {cleaned!r}")

    def test_02_trailing_dot_single_allowed_and_stripped_multi_rejected(self):
        """2) 호스트 끝 점은 하나까지만 허용하고 정제 주소에서도 떼어 내며, 둘 이상은 실패한다."""
        # 끝 점 하나: 파싱 통과 + 정제 주소에서 끝 점 제거
        for raw, expected in [
            ("https://example.com./path?q=1", "https://example.com/path?q=1"),
            ("https://example.com.:8443/path", "https://example.com:8443/path"),
            ("https://u:p@example.com./a?token=S1#frag", "https://example.com/a?token=REDACTED"),
        ]:
            parsed = netguard.parse_http_url(raw)
            self.assertIsNotNone(parsed, f"single trailing dot should pass: {raw}")
            self.assertEqual(parsed.host, "example.com")
            self.assertEqual(netguard.sanitize_url(raw), expected)

        # 끝 점 둘 이상 / 빈 구간: 실패
        for bad in [
            "https://example.com../path",
            "https://example.com.../path",
            "https://example.com..:8443/path",
            "https://a..b.com/path",
            "https://.example.com/path",
            "https://./path",
        ]:
            self.assertIsNone(netguard.parse_http_url(bad), f"must reject: {bad}")
            self.assertEqual(netguard.sanitize_url(bad), netguard.INVALID_URL_PLACEHOLDER)

    def test_03_fragment_and_markdown_boundaries_no_punct_leak(self):
        """문장 속 주소는 모두 [링크: 호스트]로 축약되어 조각·문장부호가 목적지 주소로 남지 않는다."""
        cases = [
            ("[글](https://example.org/doc#sec!)", "[글]([링크: example.org]"),
            ("[글](https://example.org/doc?a=1#sec!)", "[글]([링크: example.org]"),
            ("[위키](https://en.wikipedia.org/wiki/Foo_(bar)#sec(1)!)", "[위키]([링크: en.wikipedia.org]"),
            ("참고: [글](https://example.org/doc?token=S#sec!).", "참고: [글]([링크: example.org]"),
            ("참고 https://example.org/doc#조각!", "참고 [링크: example.org]"),
            ("참고 https://example.org/doc?a=1#조각.", "참고 [링크: example.org]"),
            ("참고 (https://example.org/doc#조각!)", "참고 ([링크: example.org]"),
            ("참고 [https://example.org/doc#조각!]", "참고 [[링크: example.org]"),
            ("참고 https://example.org/doc.", "참고 [링크: example.org]"),
        ]
        for raw, expected in cases:
            self.assertEqual(netguard.sanitize_text(raw), expected, f"failed on {raw!r}")

    def test_04_ordinary_urls_in_every_context_reduce_to_the_same_host_tag(self):
        """흔한 모양의 주소 × (단독, 문장 끝 마침표, 마크다운, #조각!) 모두 동일 호스트 태그([링크: 호스트])로 축약된다."""
        for u in ORDINARY:
            parsed = netguard.parse_http_url(u)
            self.assertIsNotNone(parsed, f"invalid sample: {u}")
            tag = f"[링크: {parsed.host}]"
            for text in (u, f"참고 {u}.", f"[글]({u})", f"참고 {u}#조각!", f"[글]({u}#조각!)"):
                out = netguard.sanitize_text(text)
                self.assertIn(tag, out, f"missing {tag} for {text!r} -> {out!r}")
                self.assertNotIn("http://", out)
                self.assertNotIn("https://", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
