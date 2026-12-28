"""문장 속 민감값은 。、가 들어 있어도 끝까지 가리고, 주소 뒤 문장은 남긴다. 값은 모두 가짜다."""
import random
import re
import time
import unittest

from acollect import netguard

CASES = (
    ("password=AB。CD 끝", "password=REDACTED 끝"),
    ("token: A、B", "token: REDACTED"),
    ("Authorization: Bearer AB。CD", "Authorization: Bearer REDACTED"),
    ("password=AB。https://b.example/p", "password=REDACTED"),
    ("token=https://ex.com/p", "token=REDACTED"),
    ("https://ex.com/한글?sig=A。다음 문장", "[링크: ex.com]。다음 문장"),
    ("https://a.example/x、https://b.example/y", "[링크: a.example]、[링크: b.example]"),
    ("https://ex.com/?sig=A。token=B。C 끝", "[링크: ex.com]。token=REDACTED 끝"),
    ("https://ex.com/?token= A", "[링크: ex.com] REDACTED"),
    ("https://ex.com/token: A", "[링크: ex.com] REDACTED"),
    ("https://ex.com/?token =A", "[링크: ex.com] =REDACTED"),
    ("https://ex.com/?authorization=bearer A", "[링크: ex.com] REDACTED"),
    ("키: 값, 열쇠말 key point", "키: 값, 열쇠말 key point"),
    ("https://u:p。q@ex.com/x", "[링크: ex.com]"),
    ("Z\x00session=A B", "Z\ufffdsession=REDACTED B"),
)
PARTS = ["https://ex.com/", "https://ex.com/p?", "https://u:", "@h.com", "。", "、", " ", "&", ",", ";", "?", "=", ":", "\n", "'",
         "가나", "password", "token", "sig", "key", "authorization", "bearer ", "x-api-key", "api_key=", "session=", "token=", "-", "\x00"]


class PlainSecretWithCjk(unittest.TestCase):
    def test_cases_and_second_pass(self):
        for text, want in CASES:
            with self.subTest(text):
                self.assertEqual(netguard.sanitize_text(text), want)
                self.assertEqual(netguard.sanitize_text(want), want)

    def test_random_plain_values_never_leave_a_tail(self):
        """주소가 없는 글에서 키 바로 뒤 값은 구분 글자 전까지 한 글자도 남지 않는다."""
        pick = random.Random(18)
        for _ in range(20000):
            value = "".join(pick.choice(["Q1Z", "Q2Z", "。", "、", "가"]) for _ in range(pick.randint(1, 6)))
            before = "".join(pick.choice([" ", "가나 ", "。", "https://ex.com/a。", "https://ex.com/a "]) for _ in range(2))
            out = netguard.sanitize_text(before + pick.choice(["password=", "token: ", "sig=", "api_key="]) + value + " 끝")
            self.assertIsNone(re.search(r"Q\dZ", out), (before, value, out))
            self.assertTrue(out.endswith("REDACTED 끝"), out)

    def test_random_text_is_stable_on_a_second_pass(self):
        pick = random.Random(81)
        for _ in range(20000):
            once = netguard.sanitize_text("".join(pick.choice(PARTS) for _ in range(pick.randint(2, 12))))
            self.assertEqual(netguard.sanitize_text(once), once)

    def test_long_text_is_quick(self):
        began = time.monotonic()
        for part in ("https://ex.com/?token= ", "https://", "token=", "https://ex.com/a。", "https://ex.com/" + " " * 50):
            netguard.sanitize_text(part * 20000)
        netguard.sanitize_text("https://ex.com/token" + " " * 500000)
        self.assertLess(time.monotonic() - began, 10)


if __name__ == "__main__":
    unittest.main()
