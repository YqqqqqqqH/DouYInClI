#!/usr/bin/env python3
"""A tiny stand-in for douyin-open-cli, for offline tests of tools/dy_digest.py.

Response shapes are guesses (the real list payloads are undocumented). Favorites and
own works deliberately use different key spellings to exercise the defensive parser.
Set FAKE_DY_LOG to a file path to record each call; FAKE_DY_LOGGED_OUT=1 simulates no login.
"""
import json
import os
import sys

US = 1_000_000
FAVORITES = [  # collect time in microseconds, newest first
    {"aweme_id": f"74000000000000000{i:02d}", "desc": f"收藏视频 {i}\n第二行", "collect_time": (1_765_000_000 - i * 3600) * US,
     "author": {"nickname": f"作者{i}"}}
    for i in range(1, 6)
]
MINE = [  # create time in milliseconds
    {"ItemId": 7500000000000000000 + i, "Title": f"我的作品 {i}", "CreateTime": (1_764_000_000 - i * 86400) * 1000}
    for i in range(1, 4)
]
UNAVAILABLE = {"7400000000000000003"}


def out(obj, code=0):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def page(items, time_key, args):
    count = int(opt(args, "--count", 20))
    max_time = int(opt(args, "--max-time", 0)) or 1 << 62
    eligible = [x for x in items if x[time_key] < max_time]
    batch = eligible[:count]
    return {"ok": True, "data": {"status_code": 0, "data": {
        "List": batch,
        "Cursor": batch[-1][time_key] if batch else 0,
        "HasMore": len(eligible) > len(batch),
    }}}


def main():
    args = sys.argv[1:]
    log = os.environ.get("FAKE_DY_LOG")
    stdin = sys.stdin.read() if "-" in args else None
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"args": args, "stdin": stdin}, ensure_ascii=False) + "\n")
    sys.stderr.write("notice: a newer version is available\n")  # must be ignored by the tool

    if args[:2] == ["auth", "status"]:
        out({"ok": True, "data": {"logged_in": os.environ.get("FAKE_DY_LOGGED_OUT") != "1"}})
    if args[:2] == ["user", "favorites"]:
        out(page(FAVORITES, "collect_time", args))
    if args[:2] == ["video", "list"]:
        out(page(MINE, "CreateTime", args))
    if args[:2] == ["video", "text"]:
        vid = json.loads(stdin)["item_id"]
        if vid in UNAVAILABLE:
            out({"ok": False, "error": {"code": "API_ERROR", "message": "item_id not available"}, "data": {}}, 1)
        out({"ok": True, "data": {"data": {"high_quality_text": f"这是作品 {vid} 的文本。"}}})
    out({"ok": False, "error": {"code": "USAGE", "message": f"unknown command {args}"}}, 2)


if __name__ == "__main__":
    main()
