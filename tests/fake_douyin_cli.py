#!/usr/bin/env python3
"""A stand-in for douyin-open-cli, for offline tests of tools/dy_digest.py, dy_probe.py and dy_mcp.py.

Business shapes follow what huashu-douyin-kit observed against the live API:
  {"ok": true, "data": {"err_no": 0, "data": {<business fields>}}}
  video list     -> ItemIds[], AwemeList[ItemInfo{BaseInfo, StatisticsInfo, ShareInfo}, RelatedUserInfo],
                    Cursor (ms), HasMore, FilterReason {}; ItemIds can list more works than come with details
  user favorites -> ItemIds[], Items[...], Cursor (µs), HasMore; a page may have ids but zero details
  video text     -> high_quality_text; in the default profile only for own works (28001007 只能查自己的视频)
Verified against the live 1.0.12 API on 2026-12-05 (structure only).

Profiles (FAKE_DY_PROFILE):
  rollback (default) — the public 1.0.12 command set after the 2026-12-05 rollback
  restored           — a hypothetical build where the 12-04 commands are back; some reads live,
                       avatar reads answer 28001056, `history search` wants a flag the probe doesn't know
Other env: FAKE_DY_LOG=<file> records calls; FAKE_DY_AUTH_REQUIRED=1 fails business calls with AUTH_REQUIRED.
"""
import json
import os
import sys

BASE_S = 1_764_000_000  # 2025-11-24
PROFILE = os.environ.get("FAKE_DY_PROFILE", "rollback")
LIST_FLAGS = ["--count", "--min-time", "--max-time", "--extra", "--data", "--dry-run", "--debug", "--yes"]
TEXT_FLAGS = ["--video-id", "--data", "--dry-run", "--debug", "--yes"]

TREE = {  # group -> {sub: flags | {sub: flags}}
    "auth": {"login": ["--begin", "--no-wait", "--complete", "--force", "--key-dir"], "status": [], "logout": []},
    "video": {"list": LIST_FLAGS + ["--type"], "text": TEXT_FLAGS, "parse": TEXT_FLAGS},
    "user": {"favorites": LIST_FLAGS},
    "self": {"update": ["--check"]},
}
REQUIRED = {}
if PROFILE == "restored":
    TREE["video"].update({"get": ["--video-id"], "upload": ["--file"], "publish": ["--upload-id", "--title", "--yes"],
                          "stats": ["--video-id"]})  # a command nobody has seen before
    TREE["user"].update({"likes": LIST_FLAGS, "following": LIST_FLAGS, "profile": []})
    TREE["search"] = {"video": ["--keyword", "--count", "--publish-time", "--sort-type"], "users": ["--keyword", "--count"]}
    TREE["comment"] = {"list": ["--video-id", "--count"], "create": ["--video-id", "--text", "--yes"],
                       "reply": ["--video-id", "--comment-id", "--text", "--yes"]}
    TREE["history"] = {"video": ["--count", "--max-time"], "search": ["--days"], "comment": ["--start-time", "--end-time"]}
    TREE["avatar"] = {"create": ["--yes"], "profile": {"get": [], "update": ["--data", "--yes"]},
                      "biz": {"list": [], "activate": ["--biz-id", "--yes"]}}
    TREE["high-code-avatar"] = {"get": []}
    REQUIRED = {"history search": ["--days"]}
OFFLINE = {"avatar profile get", "avatar biz list", "high-code-avatar get"}
WRITES = {"video upload", "video publish", "comment create", "comment reply", "avatar create",
          "avatar profile update", "avatar biz activate", "auth logout"}


def work(vid, title, created_s, stats, author="我"):
    """Shape observed from the live 1.0.12 API (values made up)."""
    open_id = f"ou-{vid}"
    return {
        "ItemInfo": {
            "BaseInfo": {"Id": vid, "CreateTime": created_s, "GroupId": vid, "OpenUserId": open_id,
                         "Desc": f"{title} #AI编程 #ClaudeCode", "Caption": f"{title} AI编程", "ItemTitle": title},
            "MarkerInfo": {"IsCollected": False}, "StatusInfo": {"IsUserDigged": False},
            "ShareInfo": {"Url": f"https://www.iesdouyin.com/share/video/{vid}/"},
            "StatisticsInfo": dict(zip(("DiggCountI64", "CommentCountI64", "ShareCountI64", "CollectCount"), stats)),
        },
        # several users per item; the author is the one whose OpenId == BaseInfo.OpenUserId
        "RelatedUserInfo": {
            f"{vid}.1": {"BaseInfo": {"OpenId": "ou-someone-else", "Nickname": "合拍的人"}},
            f"{vid}.2": {"BaseInfo": {"OpenId": open_id, "Nickname": author}},
        },
    }


MINE = [work(7500000000000000000 + i, f"我的作品 {i}", BASE_S - i * 86400, (1000 * i, 50 * i, 20 * i, 400 * i))
        for i in range(1, 6)]
UNAVAILABLE = {"7500000000000000003"}  # own work without a generated transcript
FAVS = [work(7400000000000000000 + i, f"收藏视频 {i}", BASE_S - 90 * 86400, (99, 9, 3, 30), author=f"作者{i}")
        for i in range(1, 8)]
FAV_TIME_US = {str(7400000000000000000 + i): (BASE_S + 3600 * (10 - i)) * 1_000_000 for i in range(1, 8)}
# Listed in ItemIds but no details returned (real API does this, FilterReason stays {}).
HIDDEN = {"7500000000000000005", "7400000000000000003", "7400000000000000004"}


def out(obj, code=0):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def fail_text(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def ok(biz):
    return {"ok": True, "data": {"err_no": 0, "err_msg": "", "data": biz}}


def api_error(err_no, err_msg):
    return {"ok": False, "error": {"code": "API_ERROR", "message": "request failed"},
            "data": {"err_no": err_no, "err_msg": err_msg}}


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def page(rows, when, args, list_key):
    count = int(opt(args, "--count", 20))
    max_time = int(opt(args, "--max-time", 0)) or 1 << 62
    eligible = [r for r in rows if when(r) < max_time]
    batch = eligible[:count]
    ids = [r["ItemInfo"]["BaseInfo"]["Id"] for r in batch]
    return ok({
        "Cursor": when(batch[-1]) if batch else 0,
        "HasMore": len(eligible) > len(batch),
        "ItemIds": ids,
        list_key: [r for r in batch if str(r["ItemInfo"]["BaseInfo"]["Id"]) not in HIDDEN],
        "FilterReason": {},
    })


def resolve(tokens):
    """Walk TREE; return (path list, node, remaining args)."""
    node, path = TREE, []
    for i, t in enumerate(tokens):
        if isinstance(node, dict) and t in node:
            node, path = node[t], path + [t]
        else:
            return path, node, tokens[i:]
    return path, node, []


def help_text(path, node):
    name = " ".join(["douyin-open-cli"] + path)
    lines = [f"{name} — fake help", "", "Usage:"]
    if isinstance(node, dict):
        w = max(len(k) for k in [*node, "help"]) + 3  # cobra pads names to the longest one
        lines += [f"  {name} [command]", "", "Available Commands:"]
        lines += [f"  {k:<{w}}{k} commands" for k in sorted(node)] + ([f"  {'help':<{w}}Help about any command"] if not path else [])
        lines += ["", "Flags:", "  -h, --help   help for this command"]
        if not path:
            lines += ["  -v, --version   version"]
    else:
        lines += [f"  {name} [flags]", "", "Flags:", "  -h, --help   help for this command"]
        lines += [f"      {f} string   {f[2:]}" for f in node]
    lines += ["", "Global Flags:", "      --output string   json"]
    return "\n".join(lines)


def main():
    # The real CLI (a Go binary) always writes UTF-8; match it so tests don't depend on the
    # console locale (Windows pipes default to cp936/GBK, which the UTF-8 reader would mangle).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    stdin = sys.stdin.read() if "-" in args else None
    log = os.environ.get("FAKE_DY_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"args": args, "stdin": stdin}, ensure_ascii=False) + "\n")

    if args in (["--version"], ["-v"]):
        print("douyin-open-cli version " + ("1.0.12" if PROFILE == "rollback" else "1.1.0"))
        sys.exit(0)
    path, node, rest = resolve([a for a in args if a not in ("--help", "-h")])
    if "--help" in args or "-h" in args or not args:
        if rest and not rest[0].startswith("-"):
            fail_text(f'Error: unknown command "{rest[0]}" for "{" ".join(["douyin-open-cli"] + path)}"')
        print(help_text(path, node))
        sys.exit(0)
    if isinstance(node, dict):
        if rest and not rest[0].startswith("-"):
            fail_text(f'Error: unknown command "{rest[0]}" for "{" ".join(["douyin-open-cli"] + path)}"')
        print(help_text(path, node))
        sys.exit(0)
    cmd = " ".join(path)
    for a in rest:
        if a.startswith("--") and a not in node:
            fail_text(f"Error: unknown flag: {a}")
    for req in REQUIRED.get(cmd, []):
        if req not in rest:
            fail_text(f'Error: required flag(s) "{req[2:]}" not set')

    sys.stderr.write("notice: a newer version is available\n")  # must be ignored by the tools
    if cmd in WRITES:
        out({"ok": False, "error": {"code": "TEST_GUARD", "message": f"write command called in a test: {cmd}"}}, 9)
    if os.environ.get("FAKE_DY_AUTH_REQUIRED") == "1":
        out({"ok": False, "error": {"code": "AUTH_REQUIRED", "message": "login required"}, "data": {}}, 1)
    if cmd in OFFLINE:
        out(api_error(28001056, "该能力API已下线"), 1)
    if cmd == "video list":
        out(page(MINE, lambda w: w["ItemInfo"]["BaseInfo"]["CreateTime"] * 1000, rest, "AwemeList"))
    if cmd == "user favorites":  # 1.0.12 returns no ItemTimeMap; only the cursor carries µs time
        out(page(FAVS, lambda w: FAV_TIME_US[str(w["ItemInfo"]["BaseInfo"]["Id"])], rest, "Items"))
    if cmd in ("video text", "video parse"):
        vid = json.loads(stdin)["item_id"] if stdin else str(opt(rest, "--video-id"))
        if not vid.startswith("75") and PROFILE == "rollback":
            out(api_error(28001007, "只能查自己的视频"), 1)
        if vid in UNAVAILABLE:
            out(api_error(28001007, "item_id not available"), 1)
        out(ok({"high_quality_text": f"这是作品 {vid} 的文稿。"}))
    out(ok({"List": [], "HasMore": False}))  # any other read in the restored profile


if __name__ == "__main__":
    main()
