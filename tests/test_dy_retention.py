import argparse
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_retention as r  # noqa: E402

ITEM = "7694589095540664539"


def clock_key(t: float) -> str:
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


def payload(ts, mine, similar=None, valleys=None):
    tr = {"current_item": [{"key": clock_key(t), "value": v} for t, v in zip(ts, mine)]}
    if similar is not None:
        tr["similar_author"] = [{"key": clock_key(t), "value": v} for t, v in zip(ts, similar)]
    return {"status_code": 0, "analysis_trend": tr, "valley_list": valleys or {}}


def steady(ts, keep):
    """A curve that keeps `keep` of its viewers every interval."""
    out, v = [], 1.0
    for i, _ in enumerate(ts):
        out.append(v)
        v *= keep
    return out


def with_extra_drop(ts, keep, at, extra):
    """Like steady(), but the interval starting at `at` loses `extra` more of those still watching."""
    out, v = [], 1.0
    for t in ts:
        out.append(v)
        v *= keep * (1 - extra) if t == at else keep
    return out


class ParseTest(unittest.TestCase):
    def test_clock_and_marks(self):
        self.assertEqual(r.parse_clock("01:02"), 62)
        self.assertEqual(r.parse_clock("1:00:00"), 3600)
        self.assertEqual(r.strip_marks("现在过一遍{!筛子}：{抛硬币}"), "现在过一遍筛子：抛硬币")
        self.assertEqual(r.clock(212.276), "3:32.3")
        self.assertEqual(r.clock(59.96), "1:00")
        self.assertEqual(r.clean_title("燃起来 #Claude#Fable5.2 #ai"), "燃起来")
        self.assertEqual(r.clean_title("本视频由#Claude Opus 制作 #vibecoding #社会学"), "本视频由Claude Opus 制作")
        self.assertEqual(r.clean_title("#只有标签"), "#只有标签")

    def test_srt_and_vtt(self):
        srt = "1\r\n00:00:01,000 --> 00:00:03,500\r\n<i>第一句</i>\r\n\r\n2\r\n00:00:04,000 --> 00:00:06,000\r\n第二{!句}\r\n下半句\r\n"
        self.assertEqual(r.parse_srt(srt), [{"a": 1.0, "b": 3.5, "text": "第一句"},
                                            {"a": 4.0, "b": 6.0, "text": "第二句 下半句"}])
        vtt = "WEBVTT\n\n00:01.5 --> 00:03.000 align:center\n你好\n"
        self.assertEqual(r.parse_srt(vtt), [{"a": 1.5, "b": 3.0, "text": "你好"}])

    def test_cues_json(self):
        tl = r.load_cues_json([{"start": 2, "end": 3, "zh": "{甲}"}, {"a": 0, "b": 1, "text": "乙"}, {"a": 5, "b": 6}])
        self.assertEqual([c["text"] for c in tl["cues"]], ["乙", "甲"])
        lemo = r.load_cues_json({"subs": [[0.4, 4.8, "只有 【8.75 毫米】厚。"], [5.2, 11.0, "像一栋楼。"]]})
        self.assertEqual(lemo["cues"][0], {"a": 0.4, "b": 4.8, "text": "只有 8.75 毫米厚。"})
        self.assertEqual(len(lemo["cues"]), 2)

    def test_curve_sorted_and_similar_optional(self):
        p = payload([0, 2, 4], [1, .5, .25], [1, .8, .6])
        p["analysis_trend"]["current_item"].reverse()
        c = r.load_curve(p)
        self.assertEqual(c.t, [0, 2, 4])
        self.assertEqual(c.similar, [1, .8, .6])
        self.assertAlmostEqual(c.r(1), .75)
        self.assertIsNone(r.load_curve(payload([0, 2], [1, .5])).similar)
        with self.assertRaises(ValueError):
            r.load_curve({"analysis_trend": {"current_item": []}})

    def test_valleys(self):
        p = payload([0, 2], [1, .5], valleys={"2": [{"start": "2", "end": "4"}, {"bad": 1}]})
        self.assertEqual(r.load_valleys(p), [{"a": 2.0, "b": 4.0}])


class TimelineTest(unittest.TestCase):
    def test_samples_to_cues_and_chapters(self):
        samples = [(0, "", None), (.5, "{甲}", "序"), (1.0, "甲", "序"), (1.5, "", "序"), (2.0, "乙", "骰"), (2.5, "", None)]
        tl = r.timeline_from_samples(samples, .5, 2.6)
        self.assertEqual(tl["cues"], [{"a": .25, "b": 1.25, "text": "甲"}, {"a": 1.75, "b": 2.25, "text": "乙"}])
        self.assertEqual(tl["chapters"], [{"t": .25, "name": "序"}, {"t": 1.75, "name": "骰"}])

    def test_segments_merge_short_pauses(self):
        cues = [{"a": 1, "b": 3, "text": "A"}, {"a": 3.5, "b": 6, "text": "B"}, {"a": 9, "b": 10, "text": "C"},
                {"a": 9.5, "b": 9.8, "text": "inside C"}]
        segs = r.build_segments(cues, 12)
        self.assertEqual([(s["a"], s["b"], s["text"] or s["kind"]) for s in segs],
                         [(0, 1, "gap"), (1, 3.5, "A"), (3.5, 6, "B"), (6, 9, "gap"), (9, 10, "C"), (10, 12, "gap")])


class AnalyzeTest(unittest.TestCase):
    TS = list(range(0, 41, 2))

    def test_finds_the_extra_drop(self):
        sim = steady(self.TS, .9)
        mine = with_extra_drop(self.TS, .9, 10, .3)
        an = r.analyze(r.Curve(self.TS, mine, sim), 1000, r.interval_segments(r.Curve(self.TS, mine, sim)))
        top = an["drops"][[d["rank"] for d in an["drops"]].index(1)]
        self.assertEqual((top["a"], top["b"]), (10, 12))
        self.assertAlmostEqual(top["hazard"], 1 - .9 * .7)
        self.assertAlmostEqual(top["excess"], top["at_risk"] * (.37 - .1), places=6)
        self.assertEqual(top["confidence"], "明显")
        self.assertAlmostEqual(an["opening"]["excess"], 0, places=9)  # same as similar authors up to 2 s
        self.assertEqual(len(an["drops"]), 1)  # nothing else loses more than similar authors

    def test_cue_segments_and_chapters(self):
        sim = steady(self.TS, .9)
        mine = with_extra_drop(self.TS, .9, 10, .3)
        cues = [{"a": 1, "b": 9, "text": "开场"}, {"a": 9, "b": 13, "text": "就是这句"}, {"a": 13, "b": 40, "text": "后面"}]
        segs = r.build_segments(cues, 40)
        an = r.analyze(r.Curve(self.TS, mine, sim), 1000, segs, [{"t": 0, "name": "序"}, {"t": 12, "name": "一"}])
        top = next(d for d in an["drops"] if d["rank"] == 1)
        self.assertEqual(top["text"], "就是这句")
        self.assertEqual(top["chapter"], "序")
        self.assertEqual(an["segments"][0]["a"], 2.0)  # the opening is judged on its own
        self.assertEqual([c["name"] for c in an["chapters"]], ["序", "一"])

    def test_min_viewers_and_no_similar(self):
        mine = with_extra_drop(self.TS, .7, 30, .5)
        an = r.analyze(r.Curve(self.TS, mine, None), 200, r.interval_segments(r.Curve(self.TS, mine, None)), min_viewers=20)
        self.assertIsNotNone(an["cutoff"])
        self.assertTrue(all(d["a"] < an["cutoff"] for d in an["drops"]))
        self.assertTrue(all(d["confidence"] is None for d in an["drops"]))
        starts = sorted(d["a"] for d in an["drops"])
        self.assertTrue(all(b - a >= 4 for a, b in zip(starts, starts[1:])))  # spread out without subtitles


class FakeChrome:
    """Answers huashu-chrome `call` commands like the real CLI prints them."""

    def __init__(self, works, retention, page_size=2, status=200):
        self.works, self.retention, self.page_size, self.status = works, retention, page_size, status
        self.calls = []

    def __call__(self, cmd, params):
        self.calls.append((cmd, params))
        if cmd == "tabs" and params["action"] == "new":
            return "已在后台打开标签页 [42]「dy_retention」。\n"
        if cmd == "tabs":
            return "已关闭标签页 42\n"
        assert cmd == "fetch" and params["tabId"] == 42
        url = params["url"]
        if "work_list" in url:
            cursor = int(re.search(r"max_cursor=(\d+)", url).group(1))
            page = self.works[cursor:cursor + self.page_size]
            body = {"status_code": 0, "aweme_list": page, "has_more": cursor + self.page_size < len(self.works),
                    "max_cursor": cursor + self.page_size}
        else:
            body = self.retention
        return f"{self.status}\n\n{json.dumps(body, ensure_ascii=False)}\n"


def aweme(i, plays=1000, duration=40_000, title=None):
    return {"aweme_id": str(i), "desc": title or f"作品 {i} #标签", "create_time": 1791536132, "duration": duration,
            "statistics": {"play_count": plays, "digg_count": 3}}


def run_args(out, **kw):
    base = dict(item=ITEM, out=str(out), offline=False, film=None, srt=None, cues=None, video=None,
                min_viewers=20, top=5, step=.2)
    base.update(kw)
    return argparse.Namespace(**base)


class RunTest(unittest.TestCase):
    TS = list(range(0, 41, 2))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        sim = steady(self.TS, .9)
        mine = with_extra_drop(self.TS, .9, 10, .3)
        self.retention = payload(self.TS, mine, sim, {"2": [{"start": "10", "end": "12"}]})
        evil = "坏标题 </script><script>alert(1)</script>"
        self.works = [aweme(1, duration=0), aweme(2), aweme(ITEM, title=evil)]
        self.srt = self.dir / "subs.srt"
        self.srt.write_text("1\n00:00:01,000 --> 00:00:09,000\n开场\n\n2\n00:00:09,000 --> 00:00:13,000\n就是这句\n",
                            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def chrome(self, fake):
        return lambda: r.Chrome(runner=fake)

    def test_run_fetches_pages_and_writes_report(self):
        fake = FakeChrome(self.works, self.retention)
        out = r.run(run_args(self.dir / "out", srt=str(self.srt)), self.chrome(fake))
        self.assertEqual(out, self.dir / "out" / ITEM)
        self.assertEqual(fake.calls[-1], ("tabs", {"action": "close", "tabId": 42}))
        self.assertEqual(sum("work_list" in p.get("url", "") for _, p in fake.calls), 2)  # paged to find it
        self.assertFalse(any(c == "fetch" and "url" in p and not p["url"].startswith(r.CREATOR) for c, p in fake.calls))

        page = (out / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)", page)
        self.assertEqual(page.count("</script>"), 2)
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S).group(1))
        self.assertEqual(data["drops"][0]["text"], "就是这句")
        self.assertEqual(data["valleys"], [{"a": 10.0, "b": 12.0}])
        self.assertEqual(data["timeline_source"], "字幕文件")
        md = (out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("「就是这句」", md)
        self.assertIn("## 开头 2 秒", md)
        saved = json.loads((out / "work.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["plays"], saved["duration"]), (1000, 40.0))

        # offline: same report from the saved data, no browser at all
        def no_browser():
            raise AssertionError("offline must not touch the browser")
        (out / "report.html").unlink()
        r.run(run_args(self.dir / "out", srt=str(self.srt), offline=True), no_browser)
        self.assertTrue((out / "report.html").exists())

    def test_latest_skips_image_posts(self):
        fake = FakeChrome(self.works, self.retention)
        out = r.run(run_args(self.dir / "out", item="latest"), self.chrome(fake))
        self.assertEqual(out.name, "2")

    def test_not_logged_in_still_closes_tab(self):
        fake = FakeChrome(self.works, {"status_code": 8, "status_msg": "用户未登录"})
        fake.works = [aweme(ITEM)]
        with self.assertRaisesRegex(r.BrowserError, "status_code=8"):
            r.run(run_args(self.dir / "out"), self.chrome(fake))
        self.assertEqual(fake.calls[-1][0], "tabs")
        self.assertEqual(fake.calls[-1][1]["action"], "close")

    def test_http_error_is_retried_then_raised(self):
        fake = FakeChrome(self.works, self.retention, status=403)
        cr = r.Creator(r.Chrome(runner=fake), sleep=lambda s: None)
        with cr, self.assertRaisesRegex(r.BrowserError, "HTTP 403"):
            cr.retention(ITEM)
        self.assertEqual(sum(c == "fetch" for c, _ in fake.calls), 2)

    def test_item_id_from_link(self):
        self.assertEqual(r.item_id_from(f"https://www.douyin.com/video/{ITEM}?x=1"), ITEM)
        self.assertEqual(r.item_id_from("latest"), "latest")
        with self.assertRaises(SystemExit):
            r.item_id_from("abc")


if __name__ == "__main__":
    unittest.main()
