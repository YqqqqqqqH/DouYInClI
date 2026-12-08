import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_brain as b  # noqa: E402
import dy_digest as d  # noqa: E402
import dy_mcp as m  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests" / "fake_douyin_cli.py")]

INTERN, RESUME, TRIP = "7000000000000000001", "7000000000000000002", "7000000000000000003"


def aweme(aid, title, author, *, hashtags=(), tags=(), duration_ms=0, abstract="", chapters=(), images=None):
    """A minimal aweme_detail; dy_brain.normalize turns it into the cached record shape."""
    return {
        "aweme_id": aid, "item_title": title, "desc": title + " " + " ".join("#" + h for h in hashtags),
        "text_extra": [{"hashtag_name": h} for h in hashtags],
        "video_tag": [{"tag_name": t, "level": i} for i, t in enumerate(tags, 1)],
        "author": {"nickname": author, "sec_uid": "MS4w" + aid[-3:]}, "create_time": 1760000000,
        "duration": duration_ms, "images": images,
        "statistics": {"digg_count": 100, "comment_count": 5, "collect_count": 80, "share_count": 3},
        "chapter_abstract": abstract,
        "chapter_list": [{"timestamp": t * 1000, "desc": title_, "detail": detail,
                          "points": [{"desc": p, "detail": pd} for p, pd in points]}
                         for t, title_, detail, points in chapters],
    }


def seed_brain(root: Path) -> b.Store:
    store = b.Store(root)
    intern = b.normalize(aweme(
        INTERN, "找实习，这几步别错过", "张同学", hashtags=("实习", "求职"), tags=("职场技能",), duration_ms=264500,
        abstract="5个找实习的方法：联系老师拉群、有效内推、参加校园招聘会、加入社团、用招聘网站。",
        chapters=[(0, "引言", "", []),
                  (14, "拉群", "联系学校老师或学长学姐", [("进群拿招聘表", "群公告里有免费的企业汇总表格和内推码")]),
                  (90, "内推", "简历直接递到HR手中", [("有效内推", "让学长学姐把简历交给小组长")])]))
    intern["smartdoc"] = "## 找实习的5个方法\n\n### 方法1：利用学校资源\n联系就业指导老师。"
    resume = b.normalize(aweme(
        RESUME, "HR一眼看中的写法", "简历君", hashtags=("简历",), duration_ms=95000,
        abstract="讲清楚简历怎么写才能拿到实习面试：量化成果、突出项目。",
        chapters=[(0, "项目经历", "每段经历都要有结果", [("用STAR描述项目", "情境、任务、行动、结果四步写清楚")])]))
    trip = b.normalize(aweme(TRIP, "周末去哪儿玩", "旅行家", hashtags=("旅行",),
                             images=[{"url_list": ["https://example.invalid/1.jpg"]}]))
    for it in (intern, resume, trip):
        it.update(first_seen="2026-12-08T09:00:00", sources=["collection"])
        store.put(it)
    store.save_state({"order": [RESUME, INTERN, TRIP], "last_sync": "2026-12-08T09:00:00"})
    return store


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "calls.jsonl"
        os.environ["FAKE_DY_LOG"] = str(self.log)
        os.environ.pop("FAKE_DY_AUTH_REQUIRED", None)
        self.server = m.DyMcpServer(d.DouyinCli(FAKE, sleep=0), self.dir / "state")

    def tearDown(self):
        os.environ.pop("FAKE_DY_LOG", None)
        os.environ.pop("FAKE_DY_AUTH_REQUIRED", None)
        self.tmp.cleanup()

    def calls(self, *prefix):
        if not self.log.exists():
            return []
        rows = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r["args"][: len(prefix)] == list(prefix)]

    def call(self, name, **args):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}})
        content = resp["result"]["content"][0]["text"]
        return resp["result"]["isError"], (json.loads(content) if not resp["result"]["isError"] else content)

    # ---- protocol -------------------------------------------------------

    def test_initialize_echoes_protocol_and_names_server(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                                   "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(resp["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "douyin-mine")
        self.assertIn("tools", resp["result"]["capabilities"])

    def test_initialized_notification_gets_no_reply(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_errors_but_unknown_notification_is_silent(self):
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 7, "method": "nope"})["error"]["code"], -32601)
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}))

    def test_tools_list_exposes_all_tools_with_schemas(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = resp["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"list_my_videos", "list_favorites", "get_my_transcript",
                          "search_my_transcripts", "refresh_my_library",
                          "search_saved_videos", "get_saved_video", "list_saved_videos"})
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")

    # ---- tools ----------------------------------------------------------

    def test_list_my_videos_returns_stats(self):
        err, data = self.call("list_my_videos", limit=10)
        self.assertFalse(err)
        self.assertEqual(data["count"], 4)  # one id is listed without details (hidden)
        first = data["videos"][0]
        self.assertEqual(first["digg"], 1000)
        self.assertEqual(first["collect_over_digg"], "40%")

    def test_list_favorites_includes_author(self):
        err, data = self.call("list_favorites", limit=10)
        self.assertFalse(err)
        self.assertTrue(data["favorites"])
        self.assertIn("author", data["favorites"][0])

    def test_get_my_transcript_own_work(self):
        err, data = self.call("get_my_transcript", video_id="7500000000000000001")
        self.assertFalse(err)
        self.assertIn("文稿", data["transcript"])

    def test_get_my_transcript_without_transcript_is_a_note_not_an_error(self):
        err, data = self.call("get_my_transcript", video_id="7500000000000000003")
        self.assertFalse(err)
        self.assertIsNone(data["transcript"])
        self.assertIn("没有生成文稿", data["note"])

    def test_get_other_peoples_transcript_is_refused(self):
        err, text = self.call("get_my_transcript", video_id="123")
        self.assertTrue(err)
        self.assertIn("只能查自己", text)

    def test_search_finds_works_and_caches(self):
        err, data = self.call("search_my_transcripts", query="ClaudeCode")
        self.assertFalse(err)
        self.assertEqual(data["matches"], 4)
        self.assertTrue(all(r["snippet"] for r in data["results"]))
        self.assertTrue((self.dir / "state" / "library.json").exists())
        fetched = len(self.calls("video", "text"))
        # a second search reads the cache; no new transcript calls
        self.call("search_my_transcripts", query="AI编程")
        self.assertEqual(len(self.calls("video", "text")), fetched)

    def test_refresh_reports_counts(self):
        err, data = self.call("refresh_my_library", limit=10)
        self.assertFalse(err)
        self.assertEqual(data["videos"], 4)
        self.assertEqual(data["transcripts_cached"], 3)  # one own work (…003) has no generated transcript

    def _seed_texts(self, mapping):
        self.server.state.mkdir(parents=True, exist_ok=True)
        self.server.lib.write_text(json.dumps({"works": [], "texts": mapping, "fetched_at": 0},
                                              ensure_ascii=False), encoding="utf-8")

    def test_refresh_repulls_a_previously_empty_transcript(self):
        wid = "7500000000000000001"  # has a transcript in the fake
        self._seed_texts({wid: {"text": None, "note": "这条作品没有生成文稿"}})
        self.call("refresh_my_library", limit=10)
        lib = json.loads(self.server.lib.read_text(encoding="utf-8"))
        self.assertIn("文稿", lib["texts"][wid]["text"])  # the newly-added transcript is picked up

    def test_plain_search_does_not_repull_a_cached_empty_transcript(self):
        wid = "7500000000000000001"
        self._seed_texts({wid: {"text": None, "note": "这条作品没有生成文稿"}})
        self.call("search_my_transcripts", query="作品")
        sent = [json.loads(c["stdin"])["item_id"] for c in self.calls("video", "text")]
        self.assertNotIn(wid, sent)  # a plain search must not hammer the API for it
        lib = json.loads(self.server.lib.read_text(encoding="utf-8"))
        self.assertIsNone(lib["texts"][wid]["text"])

    def test_auth_required_surfaces_as_login_prompt(self):
        os.environ["FAKE_DY_AUTH_REQUIRED"] = "1"
        err, text = self.call("list_my_videos")
        self.assertTrue(err)
        self.assertIn("auth login", text)

    def test_no_write_command_is_ever_called(self):
        for name in ("list_my_videos", "list_favorites", "refresh_my_library"):
            self.call(name)
        self.call("search_my_transcripts", query="AI")
        self.call("get_my_transcript", video_id="7500000000000000001")
        writes = {"upload", "publish", "create", "reply", "logout", "update", "activate"}
        for r in [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]:
            self.assertFalse(set(r["args"]) & writes, f"unexpected write-ish call: {r['args']}")


class SavedVideosTest(unittest.TestCase):
    """The dy_brain tools: they read out/brain only, so the CLI here is one that does not exist."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = seed_brain(self.dir / "brain")
        self.server = m.DyMcpServer(d.DouyinCli([str(self.dir / "no-such-cli")], sleep=0), self.dir / "state",
                                    brain_dir=self.dir / "brain")

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, **args):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": args}})
        content = resp["result"]["content"][0]["text"]
        return resp["result"]["isError"], (json.loads(content) if not resp["result"]["isError"] else content)

    def test_tools_list_has_brain_tools_with_schemas_and_keeps_the_cli_ones(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in resp["result"]["tools"]}
        for old in ("list_my_videos", "list_favorites", "get_my_transcript", "search_my_transcripts", "refresh_my_library"):
            self.assertIn(old, tools)
        self.assertEqual(tools["search_saved_videos"]["inputSchema"]["required"], ["query"])
        self.assertEqual(tools["search_saved_videos"]["inputSchema"]["properties"]["limit"]["maximum"], 30)
        self.assertEqual(tools["get_saved_video"]["inputSchema"]["required"], ["id"])
        props = tools["list_saved_videos"]["inputSchema"]["properties"]
        self.assertEqual(set(props), {"limit", "tag", "author", "level"})
        self.assertEqual(props["level"]["enum"], ["smartdoc", "chapters", "caption"])
        for name in ("search_saved_videos", "get_saved_video", "list_saved_videos"):
            t = tools[name]
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIn("不是逐字稿", t["description"])  # the model must know what the texts are
            json.dumps(t)

    def test_search_finds_text_inside_a_chapter_point(self):
        err, data = self.call("search_saved_videos", query="四步写清楚")
        self.assertFalse(err)
        self.assertEqual([r["id"] for r in data["results"]], [RESUME])
        hit = data["results"][0]
        self.assertEqual(hit["matched"], ["chapters"])
        self.assertIn("四步写清楚", hit["snippet"])
        self.assertTrue(hit["summary"].startswith("讲清楚简历怎么写"))
        self.assertEqual(hit["text_level_label"], "AI 摘要和章节")
        self.assertEqual(data["cache"]["last_sync"], "2026-12-08T09:00:00")
        self.assertEqual(data["cache"]["levels"], {"智能文稿": 1, "AI 摘要和章节": 1, "只有标题和简介": 1})

    def test_search_chinese_question_without_spaces(self):
        err, data = self.call("search_saved_videos", query="实习简历怎么写")
        self.assertFalse(err)
        self.assertEqual(data["results"][0]["id"], RESUME)

    def test_search_limit_and_no_match(self):
        err, data = self.call("search_saved_videos", query="实习", limit=1)
        self.assertFalse(err)
        self.assertEqual(data["matches"], 2)
        self.assertEqual([r["id"] for r in data["results"]], [INTERN])  # title hit outranks a summary hit
        err, data = self.call("search_saved_videos", query="量子力学")
        self.assertFalse(err)
        self.assertEqual(data["matches"], 0)
        self.assertIn("hint", data)

    def test_search_needs_a_query(self):
        err, text = self.call("search_saved_videos", query="  ")
        self.assertTrue(err)
        self.assertIn("query", text)

    def test_get_by_id_returns_the_full_note(self):
        err, data = self.call("get_saved_video", id=INTERN)
        self.assertFalse(err)
        md = data["markdown"]
        for part in ("## 摘要", "## 章节", "**0:14** 拉群", "进群拿招聘表", "群公告里有免费的企业汇总表格",
                     "## 智能文稿", "方法1：利用学校资源", "https://www.douyin.com/video/" + INTERN):
            self.assertIn(part, md)
        self.assertEqual(data["text_level"], "smartdoc")
        self.assertEqual(data["last_sync"], "2026-12-08T09:00:00")
        self.assertNotIn("warning", data)

    def test_get_accepts_a_douyin_link(self):
        for url in ("https://www.douyin.com/video/%s?previous_page=app_code_link" % RESUME,
                    "https://www.douyin.com/user/self?modal_id=%s&showTab=favorite_collection" % RESUME):
            err, data = self.call("get_saved_video", id=url)
            self.assertFalse(err, data)
            self.assertEqual(data["id"], RESUME)

    def test_get_caption_only_item_warns_there_is_no_content(self):
        err, data = self.call("get_saved_video", id=TRIP)
        self.assertFalse(err)
        self.assertEqual(data["text_level"], "caption")
        self.assertIn("只有标题和简介", data["warning"])

    def test_get_unknown_id_is_an_error(self):
        err, text = self.call("get_saved_video", id="7999999999999999999")
        self.assertTrue(err)
        self.assertIn("没有 7999999999999999999", text)
        self.assertIn("dy_brain.py sync", text)
        err, text = self.call("get_saved_video", id="https://v.douyin.com/abcDEF/")
        self.assertTrue(err)
        self.assertIn("短链接", text)
        err, text = self.call("get_saved_video", id="../state")
        self.assertTrue(err)

    def test_list_is_in_saving_order_with_compact_rows(self):
        err, data = self.call("list_saved_videos")
        self.assertFalse(err)
        self.assertEqual([r["id"] for r in data["videos"]], [RESUME, INTERN, TRIP])
        self.assertEqual([r["saved_order"] for r in data["videos"]], [1, 2, 3])
        intern = data["videos"][1]
        self.assertEqual(set(intern), {"id", "title", "author", "duration", "saved_order", "text_level", "tags"})
        self.assertEqual(intern["duration"], "4:24")
        self.assertEqual(intern["tags"], ["实习", "求职", "职场技能"])
        self.assertEqual(data["videos"][2]["duration"], "图文")
        self.assertEqual(data["cache"]["videos"], 3)
        err, data = self.call("list_saved_videos", limit=1)
        self.assertEqual((data["matches"], data["count"], data["videos"][0]["id"]), (3, 1, RESUME))

    def test_list_filters(self):
        def ids(**f):
            err, data = self.call("list_saved_videos", **f)
            self.assertFalse(err, data)
            return [r["id"] for r in data["videos"]]
        self.assertEqual(ids(tag="求职"), [INTERN])
        self.assertEqual(ids(tag="职场"), [INTERN])          # category tags count, substring match
        self.assertEqual(ids(author="旅行"), [TRIP])
        self.assertEqual(ids(level="caption"), [TRIP])
        self.assertEqual(ids(level="chapters"), [RESUME])
        self.assertEqual(ids(level="智能文稿"), [INTERN])     # the Chinese label works too
        self.assertEqual(ids(tag="简历", author="张同学"), [])
        err, text = self.call("list_saved_videos", level="full")
        self.assertTrue(err)
        self.assertIn("smartdoc", text)

    def test_store_is_reread_on_every_call(self):
        self.assertEqual(self.call("search_saved_videos", query="咖啡")[1]["matches"], 0)
        it = b.normalize(aweme("7000000000000000004", "手冲咖啡入门", "咖啡师"))
        self.store.put(it)
        err, data = self.call("search_saved_videos", query="咖啡")
        self.assertEqual([r["id"] for r in data["results"]], ["7000000000000000004"])

    def test_empty_store_is_a_hint_not_an_error(self):
        server = m.DyMcpServer(d.DouyinCli([str(self.dir / "no-such-cli")], sleep=0), self.dir / "state",
                               brain_dir=self.dir / "missing")
        for name, args in (("search_saved_videos", {"query": "实习"}), ("list_saved_videos", {}),
                           ("get_saved_video", {"id": INTERN})):
            resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}})
            self.assertFalse(resp["result"]["isError"], name)
            data = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(data["count"], 0)
            self.assertIn("python tools/dy_brain.py sync", data["note"])
        self.assertFalse((self.dir / "missing").exists())  # reading never creates the store

    def test_default_brain_dir_follows_dy_brain(self):
        server = m.DyMcpServer(d.DouyinCli(FAKE, sleep=0), self.dir / "state")
        self.assertEqual(server.brain_dir, b.default_dir())


class StdioSmokeTest(unittest.TestCase):
    def test_end_to_end_over_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "FAKE_DY_LOG": str(Path(tmp) / "c.jsonl")}
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dy_mcp.py"),
                 "--cli", *FAKE, "--sleep", "0", "--state-dir", str(Path(tmp) / "state")],
                input="\n".join([
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                "params": {"name": "list_my_videos", "arguments": {"limit": 3}}}),
                ]) + "\n",
                capture_output=True, text=True, encoding="utf-8", timeout=60, env=env,
            )
            msgs = [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]
            by_id = {msg.get("id"): msg for msg in msgs}
            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "douyin-mine")
            payload = json.loads(by_id[2]["result"]["content"][0]["text"])
            self.assertGreaterEqual(payload["count"], 1)
            self.assertIn("digg", payload["videos"][0])

    def test_saved_video_search_over_stdio_needs_no_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed_brain(Path(tmp) / "brain")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "dy_mcp.py"), "--cli", str(Path(tmp) / "no-such-cli"),
                 "--state-dir", str(Path(tmp) / "state"), "--brain-dir", str(Path(tmp) / "brain")],
                input="\n".join([
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                "params": {"name": "search_saved_videos", "arguments": {"query": "找实习"}}}),
                ]) + "\n",
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            by_id = {msg.get("id"): msg for msg in (json.loads(l) for l in proc.stdout.splitlines() if l.strip())}
            self.assertFalse(by_id[2]["result"]["isError"])
            payload = json.loads(by_id[2]["result"]["content"][0]["text"])
            self.assertEqual(payload["results"][0]["id"], INTERN)


if __name__ == "__main__":
    unittest.main()
