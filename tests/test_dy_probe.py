import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_probe as p  # noqa: E402
from dy_digest import RawResult  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests" / "fake_douyin_cli.py")]
ENV_KEYS = ("FAKE_DY_LOG", "FAKE_DY_PROFILE", "FAKE_DY_AUTH_REQUIRED")
WRITE_CMDS = [c.path for c in p.catalog() if c.write]


class ProbeRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state"
        self.log = self.dir / "calls.jsonl"
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["FAKE_DY_LOG"] = str(self.log)

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        self.tmp.cleanup()

    def probe(self, *extra, profile="rollback", auth_required=False):
        os.environ["FAKE_DY_PROFILE"] = profile
        os.environ["FAKE_DY_AUTH_REQUIRED"] = "1" if auth_required else "0"
        return p.main(["--state-dir", str(self.state), "--sleep", "0", *extra, "--cli", *FAKE])

    def latest(self):
        return json.loads((self.state / "latest.json").read_text(encoding="utf-8"))

    def status(self):
        return {k: v["status"] for k, v in self.latest()["capabilities"].items()}

    def business_calls(self):
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r["args"] for r in rows if "--help" not in r["args"] and r["args"] != ["--version"]]

    def assert_no_write_calls(self):
        for args in self.business_calls():
            self.assertFalse(any(" ".join(args).startswith(w) for w in WRITE_CMDS), args)

    def test_baseline_on_rolled_back_build(self):
        self.assertEqual(self.probe(), 0)
        s = self.status()
        self.assertEqual(s["works"], "LIVE")
        self.assertEqual(s["favorites"], "LIVE")
        self.assertEqual(s["text_own"], "LIVE")
        self.assertEqual(s["text_other"], "OWN_ONLY")
        for cid in ("search_video", "comment_list", "history_video", "avatar_profile", "upload", "publish"):
            self.assertEqual(s[cid], "MISSING", cid)
        snap = self.latest()
        self.assertEqual(snap["cli_version"], "1.0.12")
        self.assertIn("video list", snap["commands"])
        self.assertIn("--max-time", snap["commands"]["video list"])
        self.assertIn("首次记录", (self.state / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertIn("| 他人作品的文稿 | `video text` | 🔒 只能查自己 |", (self.state / "latest.md").read_text(encoding="utf-8"))
        # missing commands are never called; only 4 network calls on this build
        self.assertEqual(len(self.business_calls()), 4)
        # snapshots carry no personal data
        blob = (self.state / "latest.json").read_text(encoding="utf-8")
        self.assertNotIn("7500000000000000001", blob)
        self.assertNotIn("我的作品 1", blob)
        self.assertNotIn("收藏视频", blob)

    def test_detects_restored_capabilities(self):
        self.probe()
        self.assertEqual(self.probe(profile="restored"), 3)
        s = self.status()
        self.assertEqual(s["search_video"], "LIVE")
        self.assertEqual(s["comment_list"], "LIVE")
        self.assertEqual(s["text_other"], "LIVE")
        self.assertEqual(s["avatar_profile"], "OFFLINE")   # command back, capability still 28001056
        self.assertEqual(s["history_search"], "ARGS")      # flag set changed under us
        self.assertEqual(s["upload"], "PRESENT")
        self.assert_no_write_calls()
        log = (self.state / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("CLI 版本：1.0.12 → 1.1.0", log)
        self.assertIn("新增 21 条命令，其中不在已知清单里的：`video stats`\n", log)
        self.assertNotIn("`avatar biz`、", log)  # group nodes are not listed as commands
        self.assertIn("搜索视频（`search video`）：➖ 命令不存在 → ✅ 可用", log)
        self.assertIn("他人作品的文稿（`video text`）：🔒 只能查自己 → ✅ 可用", log)
        self.assertIn("AI 分身人设（`avatar profile get`）：➖ 命令不存在 → ⛔ 服务端已下线", log)
        self.assertEqual(len(list((self.state / "snapshots").glob("*.json"))), 2)

    def test_second_identical_run_reports_no_change(self):
        self.probe()
        self.assertEqual(self.probe(), 0)

    def test_rollback_after_restore_lists_removed_commands(self):
        self.probe(profile="restored")
        self.assertEqual(self.probe(), 3)
        log = (self.state / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("删除 21 条命令：", log)
        self.assertIn("搜索视频（`search video`）：✅ 可用 → ➖ 命令不存在", log)

    def test_auth_failure_is_not_a_change(self):
        self.probe()
        before = len(self.business_calls())
        self.assertEqual(self.probe(auth_required=True), 2)
        self.assertEqual(len(self.business_calls()) - before, 1)  # stops after the first AUTH_REQUIRED
        self.assertEqual(self.status()["works"], "AUTH")
        self.assertEqual(self.latest()["capabilities"]["works"]["last_known"], "LIVE")
        self.assertIn("上次已知", (self.state / "latest.md").read_text(encoding="utf-8"))
        self.assertEqual(self.probe(), 0)  # back to normal: still no change

    def test_offline_mode_sends_no_requests(self):
        self.assertEqual(self.probe("--offline", profile="restored"), 0)
        self.assertEqual(self.business_calls(), [])
        s = self.status()
        self.assertEqual(s["works"], "SKIPPED")
        self.assertEqual(s["publish"], "PRESENT")


class ProbeUnitTest(unittest.TestCase):
    def test_parse_help_grouped_sections(self):
        text = "\n".join([
            "Douyin CLI", "", "Usage:", "  douyin-open-cli [command]", "",
            "Core Commands:", "  video       作品", "  user        用户", "",
            "Additional Commands:", "  completion  Generate", "  help        Help", "",
            "Flags:", "  -h, --help      help", "      --count int   count", "",
            "Global Flags:", "      --output string   json",
        ])
        subs, flags = p.parse_help(text)
        self.assertEqual(subs, ["video", "user"])
        self.assertEqual(flags, ["--count"])

    def test_classify(self):
        def r(payload=None, stderr=""):
            return RawResult(0 if payload and payload.get("ok") else 1, json.dumps(payload) if payload else "", stderr, payload)
        api = lambda no, msg: {"ok": False, "error": {"code": "API_ERROR"}, "data": {"err_no": no, "err_msg": msg}}
        self.assertEqual(p.classify(r({"ok": True}))[0], "LIVE")
        self.assertEqual(p.classify(r(api(28001056, "该能力API已下线")))[0], "OFFLINE")
        self.assertEqual(p.classify(r(api(28001007, "只能查自己的视频")))[0], "OWN_ONLY")
        self.assertEqual(p.classify(r(api(28001007, "item_id not available")))[0], "LIVE_NO_DATA")
        self.assertEqual(p.classify(r({"ok": False, "error": {"code": "AUTH_REQUIRED"}}))[0], "AUTH")
        self.assertEqual(p.classify(r({"ok": False, "error": {"code": "SCOPE_INSUFFICIENT", "message": "missing scope"}}))[0], "SCOPE")
        self.assertEqual(p.classify(r(stderr='Error: unknown command "search" for "douyin-open-cli"'))[0], "MISSING")
        self.assertEqual(p.classify(r(stderr='Error: required flag(s) "days" not set'))[0], "ARGS")
        self.assertEqual(p.classify(r(stderr="panic: boom"))[0], "ERROR")

    def test_filter_flags(self):
        self.assertEqual(p.filter_flags(["--keyword", "AI", "--count", "1"], ["--keyword"]), ["--keyword", "AI"])
        self.assertEqual(p.filter_flags(["--start-time", "1", "--end-time", "2"], ["--days"]), [])


if __name__ == "__main__":
    unittest.main()
