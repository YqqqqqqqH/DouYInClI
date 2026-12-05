import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_digest as d  # noqa: E402
import dy_mcp as m  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests" / "fake_douyin_cli.py")]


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

    def test_tools_list_exposes_five_tools_with_schemas(self):
        resp = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = resp["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"list_my_videos", "list_favorites", "get_my_transcript",
                          "search_my_transcripts", "refresh_my_library"})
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


if __name__ == "__main__":
    unittest.main()
