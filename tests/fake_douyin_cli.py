#!/usr/bin/env python3
"""A stand-in for douyin-open-cli (public build after the 2026-12-05 rollback), for offline tests.

Shapes follow what huashu-douyin-kit observed against the live API:
  {"ok": true, "data": {"err_no": 0, "data": {<business fields>}}}
  video list     -> AwemeList[ItemInfo{BaseInfo, StatisticsInfo, ShareInfo}], Cursor (ms), HasMore
  user favorites -> Items[...], ItemTimeMap{id: µs}, Cursor (µs), HasMore, FilterReason on gone items
  video text     -> high_quality_text, own works only (others: err_no 28001007 只能查自己的视频)
Env: FAKE_DY_LOG=<file> records calls; FAKE_DY_AUTH_REQUIRED=1 simulates an expired login.
"""
import json
import os
import sys

BASE_S = 1_764_000_000  # 2025-11-24


def work(vid, title, created_s, stats, author=None, filtered=None):
    w = {"ItemInfo": {
        "BaseInfo": {"Id": vid, "ItemTitle": title, "Desc": f"{title} #AI编程 #ClaudeCode", "CreateTime": created_s},
        "StatisticsInfo": dict(zip(("DiggCountI64", "CommentCountI64", "ShareCountI64", "CollectCount"), stats)),
        "ShareInfo": {"Url": f"https://www.iesdouyin.com/share/video/{vid}/"},
    }}
    if author:
        w["RelatedUserInfo"] = {"7001": {"BaseInfo": {"Nickname": author, "OpenUserId": "ou_x"}}}
    if filtered:
        w["FilterReason"] = filtered
    return w


MINE = [work(7500000000000000000 + i, f"我的作品 {i}", BASE_S - i * 86400, (1000 * i, 50 * i, 20 * i, 400 * i))
        for i in range(1, 5)]
UNAVAILABLE = {"7500000000000000003"}  # own work without a generated transcript

FAVS = [work(7400000000000000000 + i, f"收藏视频 {i}", BASE_S - 90 * 86400, (99, 9, 3, 30), author=f"作者{i}",
             filtered="item deleted" if i == 4 else None) for i in range(1, 6)]
FAV_TIME_US = {str(7400000000000000000 + i): (BASE_S + 3600 * (10 - i)) * 1_000_000 for i in range(1, 6)}


def out(obj, code=0):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def ok(biz):
    return {"ok": True, "data": {"err_no": 0, "err_msg": "", "data": biz}}


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def page(rows, when, args):
    count = int(opt(args, "--count", 20))
    max_time = int(opt(args, "--max-time", 0)) or 1 << 62
    eligible = [r for r in rows if when(r) < max_time]
    batch = eligible[:count]
    return batch, (when(batch[-1]) if batch else 0), len(eligible) > len(batch)


def main():
    args = sys.argv[1:]
    stdin = sys.stdin.read() if "-" in args else None
    log = os.environ.get("FAKE_DY_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"args": args, "stdin": stdin}, ensure_ascii=False) + "\n")
    sys.stderr.write("notice: a newer version is available\n")  # must be ignored by the tool

    if os.environ.get("FAKE_DY_AUTH_REQUIRED") == "1":
        out({"ok": False, "error": {"code": "AUTH_REQUIRED", "message": "login required"}, "data": {}}, 1)
    if args[:2] == ["video", "list"]:
        batch, cur, more = page(MINE, lambda w: w["ItemInfo"]["BaseInfo"]["CreateTime"] * 1000, args)
        out(ok({"AwemeList": batch, "Cursor": cur, "HasMore": more}))
    if args[:2] == ["user", "favorites"]:
        batch, cur, more = page(FAVS, lambda w: FAV_TIME_US[str(w["ItemInfo"]["BaseInfo"]["Id"])], args)
        ids = {str(w["ItemInfo"]["BaseInfo"]["Id"]) for w in batch}
        out(ok({"Items": batch, "ItemTimeMap": {k: v for k, v in FAV_TIME_US.items() if k in ids},
                "Cursor": cur, "HasMore": more}))
    if args[:2] == ["video", "text"]:
        vid = json.loads(stdin)["item_id"]
        if not vid.startswith("75"):
            out({"ok": False, "error": {"code": "API_ERROR", "message": "request failed"},
                 "data": {"err_no": 28001007, "err_msg": "只能查自己的视频"}}, 1)
        if vid in UNAVAILABLE:
            out({"ok": False, "error": {"code": "API_ERROR", "message": "request failed"},
                 "data": {"err_no": 28001007, "err_msg": "item_id not available"}}, 1)
        out(ok({"high_quality_text": f"这是作品 {vid} 的文稿。"}))
    out({"ok": False, "error": {"code": "USAGE", "message": f"unknown command {args}"}}, 2)


if __name__ == "__main__":
    main()
