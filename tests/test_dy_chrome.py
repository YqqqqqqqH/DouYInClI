import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dy_chrome as c  # noqa: E402


class FakeEval:
    """Answers `tabs` and `eval` like the huashu-chrome CLI prints them; `answers` feed eval in order."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, cmd, params):
        self.calls.append((cmd, params))
        if cmd == "tabs" and params["action"] == "new":
            return "已在后台打开标签页 [7]「dy_tools」。\n"
        if cmd == "tabs":
            return "已关闭标签页 7\n"
        if cmd == "wait":
            return "已等到 selector\n"
        assert cmd == "eval" and params["tabId"] == 7
        return json.dumps(self.answers.pop(0), ensure_ascii=False, indent=2) + "\n"


class WwwTest(unittest.TestCase):
    def www(self, fake):
        return c.Www(c.Chrome(runner=fake), sleep=lambda s: None)

    def test_retries_while_signer_warms_up(self):
        fake = FakeEval([{"status": 200, "raw": ""}, {"status": 200, "json": {"status_code": 0, "x": 1}}])
        with self.www(fake) as w:
            self.assertEqual(w.get("/aweme/v1/web/x/?a=1"), {"status_code": 0, "x": 1})
            self.assertEqual(w.requests, 2)
        self.assertEqual(fake.calls[1][0], "wait")
        self.assertEqual(fake.calls[-1], ("tabs", {"action": "close", "tabId": 7}))

    def test_verify_wall_is_not_retried(self):
        fake = FakeEval([{"status": 200, "verify": True, "json": {}}, {}])
        with self.assertRaises(c.Blocked), self.www(fake) as w:
            w.get("/aweme/v1/web/search/item/?keyword=x")
        self.assertEqual(sum(cmd == "eval" for cmd, _ in fake.calls), 1)
        self.assertEqual(fake.calls[-1][1]["action"], "close")

    def test_gives_up_after_warmup(self):
        fake = FakeEval([{"status": 200, "raw": ""}] * 5)
        with self.assertRaisesRegex(c.Blocked, "空响应"), self.www(fake) as w:
            w.get("/x")

    def test_only_relative_paths_and_path_is_json_quoted(self):
        fake = FakeEval([{"status": 200, "json": {}}])
        with self.www(fake) as w:
            with self.assertRaises(ValueError):
                w.get("https://evil.example/x")
            w.get("/x?q=');alert(1);('")
        expr = next(p["expr"] for cmd, p in fake.calls if cmd == "eval")
        self.assertIn(json.dumps("/x?q=');alert(1);('"), expr)


class ChromeTest(unittest.TestCase):
    def test_eval_parses_json(self):
        fake = FakeEval([{"a": [1, 2]}])
        self.assertEqual(c.Chrome(runner=fake).eval("1", 7), {"a": [1, 2]})

    def test_eval_raises_limit_and_detects_truncation(self):
        seen = []
        chrome = c.Chrome(runner=lambda cmd, p: (seen.append(p), '{"a": "xxxx\n…（已截断）')[1])
        with self.assertRaisesRegex(c.BrowserError, "截断"):
            chrome.eval("1", 7)
        self.assertGreater(seen[0]["maxLength"], 1_000_000)

    def test_pick_is_inlined_as_code(self):
        fake = FakeEval([{"status": 200, "json": {"n": 1}}])
        with c.Www(c.Chrome(runner=fake), sleep=lambda s: None) as w:
            self.assertEqual(w.get("/x", pick="j => ({n: j.n})"), {"n": 1})
        expr = next(p["expr"] for cmd, p in fake.calls if cmd == "eval")
        self.assertIn("pick = (j => ({n: j.n}))", expr)
        self.assertIn("body = null", expr)

    def test_eval_rejects_non_json(self):
        chrome = c.Chrome(runner=lambda cmd, p: "not json")
        with self.assertRaises(c.BrowserError):
            chrome.eval("1", 7)


if __name__ == "__main__":
    unittest.main()
