import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_digest as d  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests" / "fake_douyin_cli.py")]


class FakeCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "calls.jsonl"
        os.environ["FAKE_DY_LOG"] = str(self.log)
        os.environ.pop("FAKE_DY_LOGGED_OUT", None)

    def tearDown(self):
        os.environ.pop("FAKE_DY_LOG", None)
        os.environ.pop("FAKE_DY_LOGGED_OUT", None)
        self.tmp.cleanup()

    def calls(self, *prefix):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r["args"][: len(prefix)] == list(prefix)]

    def run_main(self, *args):
        return d.main([*args, "--sleep", "0", "--cli", *FAKE])

    def test_favorites_paginates_and_writes_notes(self):
        out = self.dir / "fav"
        self.assertEqual(self.run_main("favorites", "--limit", "4", "--page-size", "2", "--out", str(out)), 0)
        notes = sorted(p.name for p in out.glob("*.md") if p.name != "index.md")
        self.assertEqual(len(notes), 4)
        self.assertTrue(all(n.endswith(".md") and n[:4] == "2025" for n in notes))
        # second page must pass the cursor (µs) of the first page's last item as --max-time
        pages = self.calls("user", "favorites")
        self.assertEqual(len(pages), 2)
        self.assertNotIn("--max-time", pages[0]["args"])
        self.assertEqual(pages[1]["args"][pages[1]["args"].index("--max-time") + 1],
                         str((1_765_000_000 - 2 * 3600) * 1_000_000))
        # item ids go through stdin JSON as strings (no precision loss)
        sent = [json.loads(c["stdin"])["item_id"] for c in self.calls("video", "text")]
        self.assertEqual(sent, [f"74000000000000000{i:02d}" for i in range(1, 5)])
        # unavailable text is recorded, not fatal
        index = (out / "index.md").read_text(encoding="utf-8")
        self.assertEqual(index.count("无文本"), 1)
        note = next(out.glob("*7400000000000000001.md")).read_text(encoding="utf-8")
        self.assertIn("# 收藏视频 1", note)
        self.assertIn('author: "作者1"', note)
        self.assertIn("这是作品 7400000000000000001 的文本。", note)
        self.assertEqual(len(list((out / "raw").glob("*.json"))), 2)

    def test_text_cache_prevents_repeat_requests(self):
        out = self.dir / "fav"
        self.run_main("favorites", "--limit", "3", "--out", str(out))
        first = len(self.calls("video", "text"))
        self.run_main("favorites", "--limit", "3", "--out", str(out))
        self.assertEqual(first, 3)
        self.assertEqual(len(self.calls("video", "text")), first)

    def test_mine_stops_when_no_more(self):
        out = self.dir / "mine"
        self.assertEqual(self.run_main("mine", "--out", str(out)), 0)
        self.assertEqual(len([p for p in out.glob("*.md") if p.name != "index.md"]), 3)
        self.assertEqual(len(self.calls("video", "list")), 1)
        self.assertTrue(any(out.glob("*-7500000000000000001.md")))

    def test_raw_only_skips_text(self):
        out = self.dir / "raw"
        self.assertEqual(self.run_main("favorites", "--raw-only", "--out", str(out)), 0)
        self.assertEqual(self.calls("video", "text"), [])
        self.assertFalse(list(out.glob("*.md")))
        self.assertTrue(list((out / "raw").glob("*.json")))

    def test_logged_out_exits_2(self):
        os.environ["FAKE_DY_LOGGED_OUT"] = "1"
        self.assertEqual(self.run_main("favorites", "--out", str(self.dir / "x")), 2)
        self.assertEqual(self.calls("user", "favorites"), [])


class HelperTest(unittest.TestCase):
    def test_find_items_handles_nesting_and_spellings(self):
        resp = {"ok": True, "data": {"meta": [{"x": 1}], "data": {"list": [{"AwemeId": 9, "Desc": "hi"}]}}}
        items = d.find_items(resp)
        self.assertEqual(d.item_id(items[0]), "9")
        self.assertEqual(d.find_key(items[0], d.TITLE_KEYS), "hi")

    def test_to_datetime_units(self):
        s = 1_765_000_000
        for v in (s, s * 1000, s * 1_000_000):
            self.assertEqual(d.to_datetime(v).year, 2025)
        self.assertIsNone(d.to_datetime(None))
        self.assertIsNone(d.to_datetime("abc"))


if __name__ == "__main__":
    unittest.main()
