import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_brain_page as page  # noqa: E402

EVIL = "</script><script>alert(1)</script>"


def record(vid, **over):
    """A synthetic dy_brain record (the shape dy_brain.normalize writes), caption-only by default."""
    it = {
        "schema": 1, "id": vid, "url": f"https://www.douyin.com/video/{vid}", "kind": "video",
        "title": f"标题 {vid}", "desc": f"标题 {vid} #话题", "hashtags": ["话题"], "tags": ["个人管理", "职场技能"],
        "author": {"nickname": "作者甲", "sec_uid": "MS4wLjABAAAA_secret_sec_uid", "followers": 12345},
        "created": "2025-10-11T19:06", "duration": 83.4,
        "stats": {"digg": 13000, "comment": 20, "collect": 900, "share": 5},
        "cover_url": "https://p3-pc-sign.douyinpic.com/expiring-cover.jpeg?x-signature=abc",
        "summary": "", "chapters": [], "chapter_source": "", "smartdoc_version": 0, "smartdoc": "",
        "smartdoc_score": None, "comments": [], "first_seen": "2026-12-08T08:40:47",
        "synced_at": "2026-12-08T08:40:47", "sources": ["collection"],
    }
    it.update(over)
    return it


def blob(doc):
    m = re.search(r'<script type="application/json" id="data">(.*?)</script>', doc, re.S)
    assert m, "no data blob"
    return m.group(1), json.loads(m.group(1))


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def render(self, items, state=None):
        return page.render(items, self.root, state or {})

    def test_document_shape(self):
        doc = self.render([record("1")], {"last_sync": "2026-12-08T08:50:33", "order": ["1"]})
        self.assertTrue(doc.startswith("<!DOCTYPE html>"))
        self.assertTrue(doc.rstrip().endswith("</html>"))
        self.assertIn('<html lang="zh-CN">', doc)
        self.assertIn("上次同步 2026-12-08 08:50", doc)
        self.assertNotRegex(doc, r'<(script|link)[^>]+src=')   # nothing loaded from outside
        self.assertNotIn("http://", doc.replace("https://www.douyin.com", ""))

    def test_script_injection_is_escaped_and_round_trips(self):
        nasty = EVIL + "   & <b>"
        it = record("7", title=EVIL, summary=nasty, desc=EVIL, author={"nickname": EVIL, "followers": 1},
                    hashtags=[EVIL], tags=[EVIL], comments=[{"text": EVIL, "digg": 3}],
                    chapters=[{"t": 1.0, "title": EVIL, "detail": EVIL, "points": [{"title": EVIL, "detail": EVIL}]}],
                    chapter_source="chapters", smartdoc="## " + EVIL)
        doc = self.render([it])
        self.assertNotIn(EVIL, doc)
        self.assertNotIn("<script>alert", doc)
        self.assertNotIn(" ", doc)
        self.assertNotIn(" ", doc)
        self.assertEqual(doc.count("</script>"), 2)        # the data blob and the page script, nothing else
        raw, data = blob(doc)
        self.assertNotIn("<", raw)
        got = data["items"][0]
        self.assertEqual(got["title"], EVIL)
        self.assertEqual(got["summary"], nasty)
        self.assertEqual(got["author"]["nickname"], EVIL)
        self.assertEqual(got["chapters"][0]["points"][0]["detail"], EVIL)
        self.assertEqual(got["comments"][0]["text"], EVIL)
        self.assertEqual(got["smartdoc"], "## " + EVIL)

    def test_cover_src_only_when_thumbnail_exists(self):
        (self.root / "covers").mkdir()
        (self.root / "covers" / "111.jpg").write_bytes(b"\xff\xd8" + b"0" * 2000)
        doc = self.render([record("111"), record("222")])
        self.assertIn("covers/111.jpg", doc)
        self.assertNotIn("covers/222.jpg", doc)
        _, data = blob(doc)
        covers = {x["id"]: x["cover"] for x in data["items"]}
        self.assertEqual(covers, {"111": "covers/111.jpg", "222": ""})

    def test_unsafe_id_never_becomes_a_cover_path(self):
        (self.root / "x.jpg").write_bytes(b"0" * 2000)
        (self.root / "covers").mkdir()
        _, data = blob(self.render([record("../x")]))
        self.assertEqual(data["items"][0]["cover"], "")

    def test_empty_library(self):
        doc = self.render([])
        self.assertTrue(doc.startswith("<!DOCTYPE html>"))
        self.assertIn("python tools/dy_brain.py sync", doc)
        self.assertIn("收藏夹还是空的", doc)
        self.assertEqual(blob(doc)[1]["items"], [])

    def test_smartdoc_and_recommended_chapters_survive(self):
        doc_item = record("10", summary="这是 AI 摘要", smartdoc="# 文稿\n\n- 第一点 **重点**\n1. 步骤", smartdoc_version=3,
                          chapters=[{"t": 14.0, "title": "拉群", "detail": "",
                                     "points": [{"title": "找学长", "detail": "1.进群；2.看表"}]}],
                          chapter_source="recommended")
        chap_item = record("11", summary="只有摘要")
        cap_item = record("12", kind="note", duration=0, url="https://www.douyin.com/note/12")
        _, data = blob(self.render([doc_item, chap_item, cap_item]))
        by = {x["id"]: x for x in data["items"]}
        self.assertEqual([x["id"] for x in data["items"]], ["10", "11", "12"])   # saving order kept
        self.assertEqual(by["10"]["smartdoc"], doc_item["smartdoc"])
        self.assertEqual(by["10"]["chapter_source"], "recommended")
        self.assertEqual(by["10"]["chapters"][0]["points"][0]["title"], "找学长")
        self.assertEqual(by["10"]["chapters"][0]["t"], 14.0)
        self.assertEqual([by[k]["level"] for k in ("10", "11", "12")], ["smartdoc", "chapters", "caption"])
        self.assertEqual(by["12"]["kind"], "note")
        self.assertEqual(data["levels"]["caption"], "只有标题和简介")

    def test_header_counts_levels_honestly(self):
        items = [record("1", smartdoc="文稿"), record("2", summary="摘要"), record("3"), record("4")]
        doc = self.render(items, {"missing": ["9"]})
        self.assertIn("4 条收藏", doc)
        self.assertRegex(doc, r"智能文稿 <b>1</b>")
        self.assertRegex(doc, r"AI 摘要和章节 <b>1</b>")
        self.assertRegex(doc, r"只有标题和简介 <b>2</b>")
        self.assertIn("1 条已失效", doc)
        self.assertIn("不是逐字稿", doc)

    def test_payload_drops_private_and_unused_fields(self):
        doc = self.render([record("5")])
        _, data = blob(doc)
        got = data["items"][0]
        for k in ("cover_url", "smartdoc_version", "smartdoc_score", "schema", "synced_at"):
            self.assertNotIn(k, got)
        self.assertNotIn("sec_uid", got["author"])
        self.assertNotIn("MS4wLjABAAAA_secret_sec_uid", doc)
        self.assertNotIn("douyinpic.com", doc)
        self.assertEqual(data["weights"][0], ["title", 6.0])

    def test_only_http_links(self):
        _, data = blob(self.render([record("6", url="javascript:alert(1)"), record("8", url="https://www.douyin.com/video/8")]))
        self.assertEqual([x["url"] for x in data["items"]], ["", "https://www.douyin.com/video/8"])

    def test_sparse_and_duplicate_records_do_not_break_the_page(self):
        sparse = {"id": 42, "title": None, "desc": "只有简介", "stats": None, "author": None,
                  "duration": float("nan"), "chapters": [{"t": None, "title": "章", "points": None}]}
        doc = self.render([sparse, record("42"), {"title": "no id"}])
        _, data = blob(doc)
        self.assertEqual(len(data["items"]), 1)
        got = data["items"][0]
        self.assertEqual((got["id"], got["title"], got["duration"]), ("42", "只有简介", 0))
        self.assertEqual(got["chapters"], [{"t": 0, "title": "章", "detail": "", "points": []}])
        self.assertEqual(got["stats"]["digg"], 0)


if __name__ == "__main__":
    unittest.main()
