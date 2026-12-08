import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_brain as b  # noqa: E402


def aweme(vid, **kw):
    """A trimmed aweme_detail as www.douyin.com returns it."""
    a = {
        "aweme_id": vid, "aweme_type": 0, "desc": f"视频{vid} #测试", "item_title": "", "create_time": 1760180760,
        "duration": 125000,
        "statistics": {"digg_count": 10, "comment_count": 2, "collect_count": 3, "share_count": 1},
        "author": {"nickname": "作者A", "sec_uid": "S", "follower_count": 9},
        "text_extra": [{"hashtag_name": "测试"}, {"user_id": "1"}],
        "video_tag": [{"tag_name": "细", "level": 2}, {"tag_name": "粗", "level": 1}],
        "video": {"cover": {"url_list": [f"https://p.example/{vid}.jpg"]}},
    }
    a.update(kw)
    return a


def smartdoc_answer(markdown, score=7.5):
    rec = {"result": json.dumps({"data": markdown, "score": score}, ensure_ascii=False)}
    return {"status_code": 0, "highlight_content": {"record": json.dumps(rec, ensure_ascii=False)}}


class FakePage:
    """Stands in for dy_chrome.Www: list pages are slices of `ids` (cursor = offset), details from `awemes`."""

    def __init__(self, ids, awemes, page_size=2, smartdocs=None, comments=None, likes=None):
        self.ids, self.awemes, self.page_size = ids, awemes, page_size
        self.smartdocs, self.comments, self.likes = smartdocs or {}, comments or {}, likes or []
        self.requests, self.paths = 0, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _page(self, ids, cursor, key):
        nxt = cursor + self.page_size
        return {"status_code": 0, "has_more": nxt < len(ids), key: nxt, "sec_uid": "ME", "invalid": 1,
                "items": [{"id": v, "type": 0, "desc": ""} for v in ids[cursor:nxt]]}

    def post_form(self, path, form, pick=None):
        assert path == b.LIST_COLLECTION and pick == b.LIST_PICK
        self.requests += 1
        self.paths.append(("collection", form["cursor"]))
        return self._page(self.ids, int(form["cursor"]), "cursor")

    def get(self, path, pick=None):
        self.requests += 1
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        self.paths.append((urllib.parse.urlsplit(path).path, q.get("aweme_id") or q.get("item_id") or q.get("max_cursor")))
        if "/aweme/favorite/" in path:
            assert q["sec_user_id"] == "ME"
            return self._page(self.likes, int(q["max_cursor"]), "max_cursor")
        if "/aweme/detail/" in path:
            a = self.awemes.get(q["aweme_id"])
            return {"status_code": 0, "aweme_detail": a} if a else {"status_code": 0, "filter_detail": {"notice": "gone"}}
        if "/deepcontent/" in path:
            return self.smartdocs[q["item_id"]]
        if "/comment/list/" in path:
            return {"status_code": 0, "comments": self.comments.get(q["aweme_id"], [])}
        raise AssertionError(path)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NormalizeTest(unittest.TestCase):
    def test_own_chapters(self):
        it = b.normalize(aweme("1", chapter_abstract=" 讲了三件事 ", chapter_list=[
            {"desc": "开头", "detail": "", "timestamp": 0},
            {"desc": "第二段", "detail": "细节", "timestamp": 14000, "url": "x"}]))
        self.assertEqual(it["chapter_source"], "chapters")
        self.assertEqual(it["summary"], "讲了三件事")
        self.assertEqual([(c["t"], c["title"], c["detail"]) for c in it["chapters"]], [(0.0, "开头", ""), (14.0, "第二段", "细节")])
        self.assertEqual(it["title"], "视频1")
        self.assertEqual(it["hashtags"], ["测试"])
        self.assertEqual(it["tags"], ["粗", "细"])
        self.assertEqual((it["kind"], it["url"]), ("video", "https://www.douyin.com/video/1"))
        self.assertEqual(it["duration"], 125.0)
        self.assertEqual(it["stats"], {"digg": 10, "comment": 2, "collect": 3, "share": 1})
        self.assertEqual(it["cover_url"], "https://p.example/1.jpg")
        self.assertEqual(b.text_level(it), "chapters")

    def test_recommended_chapters_with_points(self):
        it = b.normalize(aweme("2", item_title="找实习的五个方法", recommend_chapter_info={
            "chapter_abstract": "五个方法",
            "recommend_chapter_list": [{"desc": "拉群", "detail": "", "timestamp": 14000, "points": [
                {"desc": "・联系学长学姐", "detail": "1.进群\n2.看公告", "type": 1}, {"desc": "", "detail": ""}]}]}))
        self.assertEqual(it["chapter_source"], "recommended")
        self.assertEqual(it["title"], "找实习的五个方法")
        self.assertEqual(it["summary"], "五个方法")
        self.assertEqual(it["chapters"][0]["points"], [{"title": "联系学长学姐", "detail": "1.进群\n2.看公告"}])

    def test_caption_only_note_and_smartdoc_flag(self):
        it = b.normalize(aweme("3", aweme_type=68, duration=0, video={},
                               images=[{"url_list": ["https://p.example/img.jpg"]}],
                               douyin_pc_video_extra_seo=json.dumps({"ai_smartdoc": 3})))
        self.assertEqual((it["kind"], it["url"]), ("note", "https://www.douyin.com/note/3"))
        self.assertEqual(it["cover_url"], "https://p.example/img.jpg")
        self.assertEqual((it["chapter_source"], it["chapters"], it["summary"]), ("", [], ""))
        self.assertEqual(it["smartdoc_version"], 3)
        self.assertEqual(b.text_level(it), "caption")

    def test_parse_smartdoc(self):
        self.assertEqual(b.parse_smartdoc(smartdoc_answer("## 标题\n正文")), ("## 标题\n正文", 7.5))
        self.assertEqual(b.parse_smartdoc({}), ("", None))
        self.assertEqual(b.parse_smartdoc({"highlight_content": {"record": "not json"}}), ("", None))


def record(vid, title, **kw):
    it = b.normalize(aweme(vid, item_title=title))
    it.update(kw)
    return it


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.items = [
            record("1", "早睡的好处", summary="讲睡眠和作息"),
            record("2", "作息时间表", summary="一张表"),
            record("3", "找实习", chapters=[{"t": 14.0, "title": "拉群", "detail": "", "points": [
                {"title": "联系学长学姐", "detail": "群公告里有招聘企业汇总表"}]}]),
            record("4", "手机设置", desc="调整作息时间的方法"),
        ]

    def test_title_outranks_summary(self):
        hits = b.search(self.items, "作息")
        self.assertEqual([h["id"] for h in hits[:2]], ["2", "1"])
        self.assertIn("作息", hits[1]["snippet"])
        self.assertEqual(hits[0]["matched"][0], "title")

    def test_chapter_point_text_is_searchable(self):
        hits = b.search(self.items, "招聘企业")
        self.assertEqual([h["id"] for h in hits], ["3"])
        self.assertEqual(hits[0]["matched"], ["chapters"])
        self.assertIn("招聘企业", hits[0]["snippet"])

    def test_bigram_fallback_for_unspaced_chinese(self):
        hits = b.search(self.items, "作息时间调整")
        self.assertIn("4", [h["id"] for h in hits])
        self.assertEqual(b.search(self.items, "量子力学"), [])
        self.assertEqual(b.search(self.items, "   "), [])

    def test_several_terms(self):
        self.assertEqual(b.search(self.items, "实习 学长")[0]["id"], "3")


class ListTest(unittest.TestCase):
    def test_first_walk_goes_to_the_end_even_through_known_pages(self):
        page = FakePage([str(i) for i in range(5)], {})
        rows, info = b.list_saved(page, b.Budget(10), {"0", "1", "2", "3"}, "collection", False)
        self.assertEqual([r["id"] for r in rows], ["0", "1", "2", "3", "4"])
        self.assertEqual((info["pages"], info["complete"], info["tail"], info["invalid"], info["sec_uid"]),
                         (3, True, None, 1, "ME"))

    def test_later_walk_stops_at_a_known_page(self):
        page = FakePage(["new", "0", "1", "2", "3"], {})
        rows, info = b.list_saved(page, b.Budget(10), {"0", "1", "2", "3"}, "collection", False,
                                  resume={"complete": True, "tail": None})
        self.assertEqual([r["id"] for r in rows], ["new", "0", "1", "2"])
        self.assertEqual((info["pages"], info["complete"]), (2, True))

    def test_resumes_from_tail_when_an_earlier_walk_ran_out_of_budget(self):
        ids = [str(i) for i in range(8)]
        page = FakePage(ids, {})
        rows, info = b.list_saved(page, b.Budget(2), set(), "collection", False)
        self.assertEqual(([r["id"] for r in rows], info["complete"], info["tail"]), (ids[:4], False, 4))

        page = FakePage(ids, {})
        rows, info = b.list_saved(page, b.Budget(10), set(ids[:4]), "collection", False,
                                  resume={"complete": False, "tail": 4})
        self.assertEqual([c for _, c in page.paths], [0, 4, 6])  # top page, then straight to where it stopped
        self.assertEqual([r["id"] for r in rows], ["0", "1", "4", "5", "6", "7"])
        self.assertEqual((info["complete"], info["tail"]), (True, None))

    def test_full_walks_everything(self):
        page = FakePage(["0", "1", "2"], {})
        rows, info = b.list_saved(page, b.Budget(10), {"0", "1", "2"}, "collection", True,
                                  resume={"complete": True, "tail": None})
        self.assertEqual(len(rows), 3)

    def test_bad_status_is_an_error(self):
        class Bad(FakePage):
            def post_form(self, path, form, pick=None):
                return {"status_code": 8, "items": []}
        with self.assertRaises(b.BrowserError):
            b.list_saved(Bad([], {}), b.Budget(3), set(), "collection", False)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = b.Store(Path(self.tmp.name))
        self.ids = ["v1", "v2", "gone", "v4", "v5"]
        self.awemes = {
            "v1": aweme("v1", chapter_abstract="摘要一", douyin_pc_video_extra_seo=json.dumps({"ai_smartdoc": 2})),
            "v2": aweme("v2"),
            "v4": aweme("v4", statistics={"comment_count": 0}),
            "v5": aweme("v5"),
        }
        self.smartdocs = {"v1": smartdoc_answer("## 全文\n要点")}

    def tearDown(self):
        self.tmp.cleanup()

    def run_sync(self, page, **kw):
        kw.setdefault("covers", False)
        return b.sync(self.store, lambda: page, log=lambda s: None, **kw)

    def test_budget_then_resume(self):
        page = FakePage(self.ids, self.awemes, smartdocs=self.smartdocs)
        r = self.run_sync(page, max_requests=6)
        # 3 list pages + v1 detail + v1 smart doc + v2 detail; "gone" and later wait for the next run
        self.assertEqual((r["new"], r["pending"], r["requests"], r["lists_done"]), (2, 3, 6, True))
        self.assertEqual(self.store.get("v1")["smartdoc"], "## 全文\n要点")
        self.assertEqual(self.store.get("v1")["sources"], ["collection"])
        st = self.store.state()
        self.assertEqual(st["order"], self.ids)
        self.assertEqual(st["lists"]["collection"], {"complete": True, "tail": None})

        page = FakePage(self.ids, self.awemes)
        r = self.run_sync(page)
        self.assertEqual((r["new"], r["missing"], r["pending"]), (2, 1, 0))
        self.assertEqual([it["id"] for it in self.store.items()], ["v1", "v2", "v4", "v5"])
        self.assertEqual(self.store.state()["missing"], ["gone"])

        page = FakePage(self.ids, self.awemes)
        r = self.run_sync(page)
        self.assertEqual((r["new"], r["requests"]), (0, 1))  # one list page, nothing else

    def test_new_saves_go_first_and_comments_are_optional(self):
        self.run_sync(FakePage(self.ids, self.awemes, smartdocs=self.smartdocs))
        self.awemes["v0"] = aweme("v0")
        comments = {"v0": [{"text": "少", "digg_count": 1}, {"text": "多", "digg_count": 50}, {"text": ""}]}
        r = self.run_sync(FakePage(["v0"] + self.ids, self.awemes, comments=comments), comments=1)
        self.assertEqual(r["new"], 1)
        self.assertEqual(self.store.state()["order"][0], "v0")
        self.assertEqual(self.store.get("v0")["comments"], [{"text": "多", "digg": 50}])

    def test_likes_join_and_merge_sources(self):
        self.store.save_state({"sec_uid": "ME"})
        page = FakePage(["v1"], self.awemes, smartdocs=self.smartdocs, likes=["v1", "v2"])
        r = self.run_sync(page, sources=("collection", "likes"))
        self.assertEqual(r["new"], 2)
        self.assertEqual(self.store.get("v1")["sources"], ["collection", "likes"])
        self.assertEqual(self.store.get("v2")["sources"], ["likes"])

    def test_covers_are_saved_once_and_failures_ignored(self):
        calls = []

        def opener(req, timeout):
            calls.append(req.full_url)
            self.assertEqual(req.get_header("Referer"), "https://www.douyin.com/")
            if "v2" in req.full_url:
                raise OSError("cdn down")
            return FakeResponse(b"x" * 2000)

        self.run_sync(FakePage(["v1", "v2"], self.awemes, smartdocs=self.smartdocs), covers=True, opener=opener)
        self.assertTrue((self.store.covers_dir / "v1.jpg").exists())
        self.assertFalse((self.store.covers_dir / "v2.jpg").exists())
        b.save_cover(self.store, self.store.get("v1"), opener)
        self.assertEqual(len(calls), 2)


class NoteTest(unittest.TestCase):
    def test_note_has_sections_and_disclaimer(self):
        it = b.normalize(aweme("9", item_title="标题", chapter_abstract="摘要", recommend_chapter_info={
            "recommend_chapter_list": [{"desc": "开头", "timestamp": 75000, "points": [{"desc": "要点", "detail": "a\nb"}]}]}))
        it.update(smartdoc="## 文稿", comments=[{"text": "好", "digg": 1200}], chapter_source="recommended")
        md = b.note_md(it)
        self.assertTrue(md.startswith("---\nid: \"9\"\ntitle: \"标题\""))
        for part in ("## 摘要", "## 章节（AI 推荐）", "- **1:15** 开头", "  - 要点", "    a", "    b",
                     "## 智能文稿", "## 高赞评论", "（1,200 赞）好", "不是逐字稿", "[打开原视频](https://www.douyin.com/video/9)"):
            self.assertIn(part, md)

    def test_clock(self):
        self.assertEqual([b.clock(t) for t in (0, 75.4, 3725)], ["0:00", "1:15", "1:02:05"])

    def test_build_writes_one_note_per_item(self):
        with tempfile.TemporaryDirectory() as d:
            store = b.Store(Path(d))
            store.put(record("1", "a/b:c"))
            store.put(record("2", "第二条"))
            store.save_state({"order": ["2", "1"]})
            r = b.build(store, log=lambda s: None)
            self.assertEqual(r["items"], 2)
            self.assertEqual(sorted(p.name for p in (Path(d) / "notes").glob("*.md")), ["a-b-c-1.md", "第二条-2.md"])
            self.assertEqual([it["id"] for it in store.items()], ["2", "1"])


if __name__ == "__main__":
    unittest.main()
