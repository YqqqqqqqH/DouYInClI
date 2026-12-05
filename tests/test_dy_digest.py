import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_digest as d  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests" / "fake_douyin_cli.py")]
BASE_S = 1_764_000_000


class FakeCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "calls.jsonl"
        os.environ["FAKE_DY_LOG"] = str(self.log)
        os.environ.pop("FAKE_DY_AUTH_REQUIRED", None)

    def tearDown(self):
        os.environ.pop("FAKE_DY_LOG", None)
        os.environ.pop("FAKE_DY_AUTH_REQUIRED", None)
        self.tmp.cleanup()

    def calls(self, *prefix):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r["args"][: len(prefix)] == list(prefix)]

    def run_main(self, *args):
        return d.main([*args, "--sleep", "0", "--cli", *FAKE])

    def notes(self, out):
        return sorted(p for p in out.glob("*.md") if p.name != "index.md")

    def test_mine_paginates_with_ms_cursor_and_writes_stats(self):
        out = self.dir / "mine"
        self.assertEqual(self.run_main("mine", "--limit", "4", "--page-size", "2", "--out", str(out)), 0)
        self.assertEqual(len(self.notes(out)), 4)
        pages = self.calls("video", "list")
        self.assertEqual(len(pages), 2)
        self.assertNotIn("--max-time", pages[0]["args"])
        self.assertEqual(pages[1]["args"][pages[1]["args"].index("--max-time") + 1], str((BASE_S - 2 * 86400) * 1000))
        # ids travel as strings over stdin (no precision loss)
        sent = [json.loads(c["stdin"])["item_id"] for c in self.calls("video", "text")]
        self.assertEqual(sent, [str(7500000000000000000 + i) for i in range(1, 5)])
        note = next(out.glob("*-7500000000000000001.md")).read_text(encoding="utf-8")
        self.assertIn("# 我的作品 1", note)
        self.assertIn("digg: 1000", note)
        self.assertIn("收藏/点赞 40%", note)
        self.assertIn("这是作品 7500000000000000001 的文稿。", note)
        self.assertIn("https://www.iesdouyin.com/share/video/7500000000000000001/", note)
        index = (out / "index.md").read_text(encoding="utf-8")
        self.assertIn("| 藏/赞 |", index)
        self.assertEqual(index.count("✓"), 3)  # work 3 has no generated transcript
        self.assertIn("item_id not available", next(out.glob("*-7500000000000000003.md")).read_text(encoding="utf-8"))
        self.assertEqual(len(list((out / "raw").glob("*.json"))), 2)

    def test_text_cache_prevents_repeat_requests(self):
        out = self.dir / "mine"
        self.run_main("mine", "--out", str(out))
        self.assertEqual(len(self.calls("video", "text")), 4)
        self.run_main("mine", "--out", str(out))
        self.assertEqual(len(self.calls("video", "text")), 4)

    def test_favorites_page_past_filtered_pages_and_stop_text_after_own_only(self):
        out = self.dir / "fav"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.run_main("favorites", "--page-size", "2", "--out", str(out)), 0)
        # page 2 lists ids 3,4 with zero details but HasMore=true: paging must go on to 5,6,7
        self.assertEqual(len(self.calls("user", "favorites")), 4)
        ids = sorted(p.stem.split("-")[-1][-1] for p in self.notes(out))
        self.assertEqual(ids, ["1", "2", "5", "6", "7"])
        self.assertIn("接口列出 7 个作品 ID，其中 2 个没有返回详情", buf.getvalue())
        self.assertEqual(len(self.calls("video", "text")), 1)  # first rejection stops the rest
        # no ItemTimeMap in 1.0.12 -> file date falls back to the work's create time
        note = next(out.glob("*-7400000000000000001.md"))
        created = datetime.fromtimestamp(BASE_S - 90 * 86400).strftime("%Y-%m-%d")
        self.assertTrue(note.name.startswith(created), note.name)
        body = note.read_text(encoding="utf-8")
        self.assertIn('author: "作者1"', body)  # matched by OpenId, not the first related user
        self.assertNotIn("合拍的人", body)
        self.assertIn("只能查自己的作品", body)
        self.assertIn("· 作者2", (out / "index.md").read_text(encoding="utf-8"))
        # the policy error is not cached
        cache = json.loads((out / ".cache" / "texts.json").read_text(encoding="utf-8")) if (out / ".cache" / "texts.json").exists() else {}
        self.assertEqual(cache, {})

    def test_raw_only_skips_text(self):
        out = self.dir / "raw"
        self.assertEqual(self.run_main("favorites", "--raw-only", "--out", str(out)), 0)
        self.assertEqual(self.calls("video", "text"), [])
        self.assertFalse(self.notes(out))
        self.assertTrue(list((out / "raw").glob("*.json")))

    def test_auth_required_exits_2(self):
        os.environ["FAKE_DY_AUTH_REQUIRED"] = "1"
        self.assertEqual(self.run_main("mine", "--out", str(self.dir / "x")), 2)


class HelperTest(unittest.TestCase):
    def test_flat_shape_fallback(self):
        resp = {"ok": True, "data": {"meta": [{"x": 1}], "data": {"list": [{"aweme_id": 9, "desc": "hi", "digg_count": 3}]}}}
        items = d.find_items(resp)
        w = d.normalize(items[0])
        self.assertEqual(w["id"], "9")
        self.assertEqual(d.headline(w), "hi")

    def test_item_time_map_still_supported(self):
        it = {"ItemInfo": {"BaseInfo": {"Id": 42, "CreateTime": BASE_S}}}
        w = d.normalize(it, {"42": (BASE_S + 86400) * 1_000_000}, 1_000_000)
        self.assertEqual(w["saved"], datetime.fromtimestamp(BASE_S + 86400))

    def test_unwrap(self):
        self.assertEqual(d.unwrap({"ok": True, "data": {"err_no": 0, "data": {"A": 1}}}), {"A": 1})
        self.assertEqual(d.unwrap({"ok": True, "data": {"A": 1}}), {"A": 1})
        self.assertEqual(d.unwrap({"ok": True}), {})

    def test_to_datetime_units(self):
        for v in (BASE_S, BASE_S * 1000, BASE_S * 1_000_000):
            self.assertEqual(d.to_datetime(v).year, 2025)
        self.assertIsNone(d.to_datetime(None))
        self.assertIsNone(d.to_datetime("abc"))


if __name__ == "__main__":
    unittest.main()
