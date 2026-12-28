import itertools, random, re, time, unittest
from acollect.robots import matches, normalize
def hit(rule, path): return matches(normalize(rule, rule=True), normalize(path, rule=False))
class T(unittest.TestCase):
    def test_same_path_in_any_spelling(self):
        forms = ["/뉴스/기사", "/%EB%89%B4%EC%8A%A4/%EA%B8%B0%EC%82%AC", "/%eb%89%b4%ec%8a%a4/%ea%b8%b0%ec%82%ac", "/뉴스/%EA%B8%B0%EC%82%AC"]
        for a, b in itertools.product(forms, repeat=2): self.assertTrue(hit(a, b), (a, b))
    def test_rfc_table(self):
        for rule, path, want in (("/foo/bar?baz=quz", "/foo/bar?baz=quz", 1), ("/foo/bar?baz=http://foo.bar", "/foo/bar?baz=http://foo.bar", 1), ("/foo/bar/U+E38384", "/foo/bar/U+E38384", 1),
                                 ("/foo/bar/ツ", "/foo/bar/%E3%83%84", 1), ("/foo/bar/%E3%83%84", "/foo/bar/%E3%83%84", 1), ("/foo/bar/%62%61%7A", "/foo/bar/baz", 1),
                                 ("/path/file-with-a-%2A.html", "/path/file-with-a-*.html", 1), ("/path/foo-%24", "/path/foo-$", 1), ("/path/foo-%24", "/path/foo-%24", 1)):
            self.assertEqual(hit(rule, path), bool(want), (rule, path))
    def test_reserved_letters_are_not_decoded(self):
        self.assertFalse(hit("/a/b", "/a%2Fb")); self.assertTrue(hit("/a%2fb", "/a%2Fb")); self.assertFalse(hit("/a?b", "/a%3Fb"))
        self.assertTrue(hit("/a%", "/a%25")); self.assertTrue(hit("/a%zz", "/a%25zz")); self.assertTrue(hit("/a b", "/a%20b")); self.assertTrue(hit("/%2", "/%252"))
    def test_wildcards_and_end(self):
        for rule, path, want in (("/*.pdf$", "/x/y.pdf", 1), ("/*.pdf$", "/x/y.pdf?z", 0), ("/*.pdf", "/x/y.pdf?z", 1), ("/a*b*c$", "/abc", 1), ("/a*bc$", "/abbc", 1), ("/a*b$", "/ab/b", 1),
                                 ("/ab*b$", "/ab", 0), ("*", "/", 1), ("/$", "/", 1), ("/$", "/x", 0), ("/a$b", "/a$b", 1), ("/a$b$", "/a$b", 1), ("/a$b$", "/a$bc", 0), ("/x%24$", "/x$", 1)):
            self.assertEqual(hit(rule, path), bool(want), (rule, path))
    def test_against_a_plain_regex_on_random_input(self):
        r = random.Random(5)
        for _ in range(60000):
            p = "/" + "".join(r.choice("ab*/") for _ in range(r.randrange(7))) + r.choice(("", "$")); s = "/" + "".join(r.choice("ab/") for _ in range(r.randrange(9)))
            anchored = p.endswith("$"); want = re.match(".*".join(map(re.escape, (p[:-1] if anchored else p).split("*"))) + (r"\Z" if anchored else ""), s) is not None
            self.assertEqual(matches(p, s), want, (p, s))
    def test_many_stars_do_not_hang(self):
        t = time.monotonic(); self.assertFalse(hit("/" + "a*" * 5000 + "b$", "/" + "a" * 20000)); self.assertLess(time.monotonic() - t, 1)
if __name__ == "__main__": unittest.main()
