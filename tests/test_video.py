"""유튜브 영상 정보 공급자. 바깥은 연결 자리에서 바꿔 나간 요청을 모두 적는다."""
import json, sys, tempfile, unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from acollect import cli, config, data, mcp_server, netguard, robots, transport, verdict  # noqa: E402
from acollect.providers import _gate  # noqa: E402
from acollect.providers.video import public  # noqa: E402

V = "aB3_dE-6hIj"
YT = "https://www.youtube.com"
WATCH = f"{YT}/watch?v={V}"
YID = "video.youtube.info"
EVIL = ("https://www.youtube.com/api/timedtext?v=1", "https://r1.googlevideo.com/videoplayback?id=1", "https://cdn.example/video.mp4")
SCRIPT = f"<script>var ytInitialPlayerResponse = {json.dumps({'captionTracks': [{'baseUrl': EVIL[0]}], 'url': EVIL[1], 'lengthSeconds': '999', 'download': EVIL[2]})};</script>"


def yt_oembed(**more):
    return {"title": "A short sample clip", "author_name": "sampler", "author_url": f"{YT}/@sampler", "thumbnail_url": f"https://i.ytimg.com/vi/{V}/hqdefault.jpg",
            "thumbnail_width": 480, "thumbnail_height": 360, "html": f'<iframe src="{YT}/embed/{V}">'} | more


def yt_page(vid=V, duration="PT0H1M23S", date="2010-01-02T03:04:05-07:00", text="요약 &amp; 설명"):
    return (f'<html><head><title>A short sample clip - YouTube</title><meta name="description" content="짧은 요약"></head><body>{SCRIPT}'
            f'<div itemscope itemtype="http://schema.org/VideoObject"><link itemprop="url" href="{YT}/watch?v={vid}"><meta itemprop="description" content="{text}">'
            f'<meta itemprop="identifier" content="{vid}"><meta itemprop="duration" content="{duration}"><meta itemprop="uploadDate" content="{date}"></div></body></html>').encode()


def ld(**more):
    return f'<script type="application/ld+json">{json.dumps({"@type": "VideoObject", "url": WATCH, "uploadDate": "2019-07-27", "duration": "PT10S", "description": "글"} | more)}</script>'


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.log, self.sent = [], []
        self.site = {f"{YT}/oembed": yt_oembed(), f"{YT}/watch": yt_page()}
        test = self

        class Conn:
            def __init__(self, ip, host, port, timeout, context=None):
                self.host = host

            def request(self, method, path, headers=None):
                url = f"https://{self.host}{path}"
                test.log.append(url)
                test.sent.append((method, dict(headers)))
                got = test.site.get(url.split("?")[0], (404, b"", {}))
                if isinstance(got, Exception):
                    raise got
                self.got = got if isinstance(got, tuple) else (200, got if isinstance(got, bytes) else json.dumps(got).encode(), {})

            def getresponse(self):
                status, body, headers = self.got
                r = mock.Mock(status=status)
                r.getheaders.return_value = list(headers.items())
                r.getheader.side_effect = lambda k, d=None: headers.get(k, d)
                r.read.side_effect = lambda n=-1: body if n < 0 else body[:n]
                return r

            def close(self):
                pass
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = replace(config.load(), store_root=Path(tmp.name) / "store")
        robots.clear_cache()
        for p in (mock.patch.object(transport, "_PinnedHTTPSConnection", Conn),
                  mock.patch.object(transport, "_PinnedHTTPConnection", mock.Mock(side_effect=AssertionError("http로 나감"))),
                  mock.patch.object(netguard, "_resolve_ips", lambda *a, **k: ["93.184.216.34"]),
                  mock.patch.object(_gate, "_pace", lambda *a: None), mock.patch.object(_gate.time, "sleep", lambda s: None),
                  mock.patch.object(config, "load", lambda *_: self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def run_(self, url=WATCH):
        self.log.clear()
        self.sent.clear()
        return mcp_server.call("data_run", {"provider": YID, "options": {"url": url}}, self.cfg, use_store=False)

    def ok(self, url=WATCH):
        out = self.run_(url)
        self.assertIn("data", out, out)
        return out["data"]

    def failed(self, out, status=verdict.STATUS_TOOL_ERROR, error="unavailable"):
        self.assertEqual((out.get("ok"), out.get("result_status"), out.get("error")), (False, status, error), out)
        return out["message"]

    def asked(self):
        return [urlsplit(u).path for u in self.log if not u.endswith("/robots.txt")]


    def page(self, text):
        self.site[f"{YT}/watch"] = text if isinstance(text, (bytes, tuple, Exception)) else text.encode()


class Listed(Base):
    def test_one_provider_with_one_input(self):
        self.assertEqual([p["id"] for p in data.discover("", "video")], [YID])
        spec = mcp_server.call("data_inspect", {"provider": YID}, self.cfg, use_store=False)
        self.assertEqual((list(spec["inputs"]), spec["cost"], spec["policy"]["hosts"]), (["url"], "free", ("www.youtube.com",)))
        self.assertNotIn("[링크", json.dumps(spec, ensure_ascii=False))

    def test_both_doors(self):
        rc, out = cli.run(["data", "run", YID, "--options", json.dumps({"url": WATCH})])
        self.assertEqual((rc, out), (0, self.run_()))
        self.assertFalse(self.cfg.store_root.exists())

    def test_only_youtube_is_supported(self):
        self.failed(mcp_server.call("data_run", {"provider": "video.tiktok.info", "options": {"url": "x"}}, self.cfg, use_store=False))
        root = Path(__file__).resolve().parents[1]
        for path in [*(root / "src").rglob("*.py"), root / "README.md"]:
            self.assertNotRegex(path.read_text().lower(), "tiktok|틱톡", path)


class Addresses(Base):
    def test_every_accepted_shape_becomes_one_address(self):
        for url in (V, WATCH, f"http://youtube.com/watch?t=3&v={V}&si=track&list=PL1", f"https://m.youtube.com/watch/?v={V}#t=1", f"https://youtu.be/{V}?si=track",
                    f"{YT}/shorts/{V}", f"{YT}/live/{V}?feature=share"):
            self.assertEqual(self.ok(url)["url"], WATCH, url)
            self.assertEqual([u for u in self.log if not u.endswith("robots.txt")],
                             [f"{YT}/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{V}&format=json", WATCH])

    def test_other_shapes_send_nothing(self):
        for url in ("", "short", V + "x", f"{YT}/watch", f"{YT}/watch?v={V}&v={V}", f"{YT}/watch?v={V}x", f"{YT}/embed/{V}", f"{YT}/@sampler", f"{YT}/playlist?list=PL1",
                    f"https://youtube.com.evil.example/watch?v={V}", f"https://evil.example/watch?v={V}", f"https://x@www.youtube.com/watch?v={V}", f"{YT}:8443/watch?v={V}",
                    f"https://youtu.be/{V}/x", f"https://youtu.be:444/{V}", f"{YT}/shorts/../{V}", f"ftp://youtu.be/{V}", f"{YT}/api/timedtext?v={V}",
                    "https://www.tiktok.com/@a/video/1000000000000000001"):
            self.failed(self.run_(url), error="invalid_args")
            self.assertEqual(self.log, [], url)


class Exit(Base):
    def test_only_the_named_host_and_paths_after_robots(self):
        self.ok()
        self.assertEqual([urlsplit(u)[1:3] for u in self.log], [("www.youtube.com", p) for p in ("/robots.txt", "/oembed", "/watch")])
        for method, headers in self.sent:
            self.assertEqual((method, headers["User-Agent"]), ("GET", robots.DEFAULT_USER_AGENT))
            self.assertFalse({"cookie", "authorization"} & {k.lower() for k in headers})

    def test_robots_blocks_each_path(self):
        self.site[f"{YT}/robots.txt"] = b"User-agent: *\nDisallow: /oembed"
        self.failed(self.run_(), verdict.STATUS_BLOCKED, "robots_disallow")
        self.assertEqual(self.asked(), [])
        robots.clear_cache()
        self.site[f"{YT}/robots.txt"] = b"User-agent: *\nDisallow: /watch"
        self.assertIn("robots.txt", self.ok()["missing"]["uploaded"])
        self.assertEqual(self.asked(), ["/oembed"])

    def test_moved_elsewhere_is_not_followed(self):
        self.page((302, b"", {"Location": "https://consent.youtube.com/m?continue=x"}))
        why = self.ok()["missing"]["uploaded"]
        self.assertIn("거절", why)
        self.assertIn("consent.youtube.com", why)
        self.site[f"{YT}/oembed"] = (302, b"", {"Location": "https://consent.youtube.com/m"})
        self.failed(self.run_(), verdict.STATUS_BLOCKED, "denied")
        self.assertEqual({urlsplit(u).hostname for u in self.log}, {"www.youtube.com"})


class Fields(Base):
    def test_all_fields(self):
        self.assertEqual(self.ok(V), {
            "id": V, "url": WATCH, "title": "A short sample clip", "channel": {"name": "sampler", "url": f"{YT}/@sampler"},
            "thumbnail": {"url": f"https://i.ytimg.com/vi/{V}/hqdefault.jpg", "width": 480, "height": 360}, "uploaded": "2010-01-02T03:04:05-07:00",
            "duration_seconds": 83, "description": "요약 & 설명", "description_note": "쪽의 요약 칸에 적힌 글이라 뒤가 잘렸을 수 있음", "missing": {}})

    def test_json_ld(self):
        graph = json.dumps({"@graph": [{"@type": ["VideoObject"], "@id": WATCH, "uploadDate": "2019-07-27", "duration": "PT10S", "description": "글"}]})
        for block in (ld(), ld(url="x", embedUrl=f"{YT}/embed/{V}"), f'<script type="application/ld+json">{graph}</script>'):
            self.page('<script type="application/ld+json">{broken</script>' + block)
            got = self.ok()
            self.assertEqual((got["uploaded"], got["duration_seconds"], got["description"], got["missing"]), ("2019-07-27", 10, "글", {}))

    def test_meta_tags(self):
        self.page(f'<link rel="canonical" href="{WATCH}"><meta property="video:release_date" content="2019-07-27"><meta property="og:video:duration" content="12">')
        self.assertEqual((self.ok()["uploaded"], self.ok()["duration_seconds"]), ("2019-07-27", 12))
        self.page(f'<meta property="og:url" content="{WATCH}"><meta property="video:duration" content="13">')
        self.assertEqual(self.ok()["duration_seconds"], 13)

    def test_other_scripts_are_not_read(self):
        for kind in ('type="application/json"', "", 'type="text/javascript"'):
            self.page(ld().replace('type="application/ld+json"', kind))
            got = self.ok()
            self.assertEqual((got["uploaded"], set(got["missing"])), (None, {"uploaded", "duration_seconds", "description"}))
            self.assertIn("구조화 자료가 없음", got["missing"]["uploaded"])

    def test_data_of_another_video_is_not_used(self):
        for vid in ("AAAAAAAAAAA", V + "x"):
            self.page(yt_page(vid=vid))
            got = self.ok()
            self.assertEqual((got["uploaded"], got["duration_seconds"], got["description"], len(got["missing"])), (None, None, None, 3))
        self.page(ld(url=WATCH + "x"))
        self.assertIsNone(self.ok()["uploaded"])
        self.site[f"{YT}/oembed"] = yt_oembed(html="", thumbnail_url="https://i.ytimg.com/x.jpg")
        self.assertIn("확인되지 않음", self.failed(self.run_()))

    def test_unreadable_values_are_blank_with_reasons(self):
        self.page(yt_page(duration="PT0S", date="yesterday", text=" "))
        got = self.ok()
        self.assertEqual((got["uploaded"], got["duration_seconds"], got["description"]), (None, None, None))
        self.assertIn("0(생방송", got["missing"]["duration_seconds"])
        self.page(yt_page())
        self.site[f"{YT}/oembed"] = yt_oembed(thumbnail_url=None, title=3, author_name="")
        got = self.ok()
        self.assertEqual((got["thumbnail"], got["title"], got["channel"], got["duration_seconds"]), (None, None, None, 83))
        self.assertEqual(got["missing"], dict.fromkeys(("title", "channel", "thumbnail"), "oembed 답에 없음"))

    def test_nothing_received_is_a_failure(self):
        self.site[f"{YT}/oembed"] = {"type": "video", "html": f'<iframe src="{YT}/embed/{V}">'}
        self.page("<html></html>")
        self.assertIn("하나도 주지 않음", self.failed(self.run_()))
        self.page(ld())
        self.assertEqual(self.ok()["uploaded"], "2019-07-27")

    def test_length(self):
        for text, want in (("PT1H2M3S", 3723), ("P1DT1S", 86401), ("PT79S", 79), ("PT0S", None), ("", None), ("79", None), (None, None)):
            self.assertEqual(public._seconds(text), want)

    def test_caption_and_file_addresses_never_come_out(self):
        self.site[f"{YT}/oembed"] = yt_oembed(captions=EVIL[0], video=EVIL[1])
        self.page(yt_page(text="see " + EVIL[0]).replace(b"</body>", f'<meta itemprop="contentUrl" content="{EVIL[1]}">{ld(contentUrl=EVIL[2])}'.encode()))
        blob = json.dumps(self.run_(), ensure_ascii=False)
        for word in ("timedtext", "videoplayback", ".mp4", "999"):
            self.assertNotIn(word, blob)
        self.assertEqual(len(self.asked()), 2)


class Refusals(Base):
    def test_oembed_refusal_ends_there(self):
        for code in (401, 402, 403, 407, 429):
            self.site[f"{YT}/oembed"] = (code, b"", {})
            self.assertIn(f"HTTP {code}", self.failed(self.run_(), verdict.STATUS_BLOCKED, "refused"))
            self.assertEqual(self.asked(), ["/oembed"])

    def test_gone_video_tells_what_the_source_said(self):
        for code, body, words in ((404, b"Not Found", ("not_found", "HTTP 404", "원천의 글: Not Found")), (400, b"Bad Request", ("HTTP 400", "Bad Request")), (404, b"", ("HTTP 404",))):
            self.site[f"{YT}/oembed"] = (code, body, {})
            said = self.failed(self.run_())
            for w in words:
                self.assertIn(w, said)
            self.assertEqual(self.asked(), ["/oembed"])

    def test_page_refusal_keeps_the_basic_fields(self):
        for bad, word in (((403, b"", {}), "HTTP 403"), ((429, b"", {}), "HTTP 429"), ((410, b"Gone away", {}), "Gone away"), ((503, b"", {}), "HTTP 503"), (ConnectionResetError("x"), "network")):
            self.page(bad)
            got = self.ok()
            self.assertEqual((got["title"], got["uploaded"]), ("A short sample clip", None))
            self.assertTrue(all(word in why for why in got["missing"].values()) and len(got["missing"]) == 3, got["missing"])
            if isinstance(bad, tuple) and bad[0] in (403, 429):
                self.assertEqual(self.asked(), ["/oembed", "/watch"])

    def test_walls_are_named_not_passed(self):
        for text, name in (("Before you continue to YouTube", "동의 화면"), ("Sign in to confirm you’re not a bot", "봇 확인 화면"), ("Please wait...", "봇 확인 화면"), ("Log in to YouTube", "로그인 화면")):
            wall = f"<html><title>x</title><body><p>{text}</p></body></html>".encode()
            self.site[f"{YT}/oembed"] = yt_oembed()
            self.page(wall)
            self.assertIn(name, self.ok()["missing"]["uploaded"])
            self.site[f"{YT}/oembed"] = wall
            self.assertIn(name, self.failed(self.run_(), verdict.STATUS_BLOCKED, "wall"))
            self.assertEqual(self.asked(), ["/oembed"])
        self.site[f"{YT}/oembed"] = yt_oembed()
        self.page("<html><title>Log in to YouTube</title><body><script>Before you continue to</script></body></html>")
        self.assertIn("로그인 화면", self.ok()["missing"]["uploaded"])

    def test_broken_answers_are_failures(self):
        for body in (b"", b"[]", b"{}", b"null", b"<html>oops</html>", b"[" * 5000):
            self.site[f"{YT}/oembed"] = body
            self.failed(self.run_())
        self.site[f"{YT}/oembed"] = yt_oembed()
        for text in (b"", b"\xff\xfe\x00", b"<" * 3000, b'<div itemtype="http://schema.org/VideoObject"><meta itemprop>', b'<script type="application/ld+json">' + b"[" * 5000):
            self.page(text)
            self.assertEqual(len(self.ok()["missing"]), 3)


if __name__ == "__main__":
    unittest.main()
