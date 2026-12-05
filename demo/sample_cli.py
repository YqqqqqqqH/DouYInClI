#!/usr/bin/env python3
"""A fictional stand-in for douyin-open-cli, so the dy_mcp demo runs without a real account.

It speaks the same wire shapes as the real 1.0.12 API for the three live reads
(`video list`, `user favorites`, `video text`) and nothing else. The works, stats and
transcripts below are MADE UP for a demo creator — no real person's data.

    python tools/dy_mcp.py --cli python demo/sample_cli.py

Used by demo/capture.py to record a real JSON-RPC session for docs/mcp-demo.html.
"""
import json
import sys

VERSION = "1.0.12"

# (id, title, created_epoch_s, "#tags", (digg, comment, share, collect), transcript|None)
WORKS = [
    (7701000000000000001, "RAG 从入门到实战：我常用的三个库", 1_795_000_000, "#AI编程 #RAG #Claude",
     (12400, 536, 880, 3200),
     "这期把 RAG 讲清楚。RAG 就是让模型先去你的资料里查一遍，再带着查到的内容回答，"
     "所以它不会瞎编，也能用上你自己的私有知识。我最后推荐三个库：第一个 LlamaIndex，"
     "负责把文档切块、建索引；第二个 LangChain，负责把检索和模型调用编排成一条链；"
     "第三个 Chroma，一个能跑在本地的向量数据库，个人项目用它就够了。三个搭起来，"
     "一个最小可用的 RAG 今晚就能写完。"),
    (7701000000000000002, "信息论·惊奇之学", 1_793_200_000, "#知识科普 #信息论",
     (20100, 712, 1500, 5600),
     "信息的本质是惊奇。一件早就知道的事发生，你得到的信息是零；越意外的事发生，"
     "带来的信息越多。香农把它写成一个式子：一个概率为 p 的事件，信息量是 -log2(p)。"
     "天天下雨的地方说明天下雨，几乎没信息；沙漠里说明天下雨，信息量爆表。"
     "把所有可能事件的惊奇度按概率加权平均，就是熵——这段消息平均每个字能携带多少信息。"),
    (7701000000000000003, "Vibe 知识大赏：超常刺激", 1_791_700_000, "#Vibe知识大赏 #科普",
     (8800, 240, 410, 1900),
     "超常刺激，说的是一个比真实更夸张的信号，反而更能触发本能。有人用石膏做了一个比真蛋"
     "大一倍、斑点更艳的假蛋，结果鸟宁可去孵假蛋，把自己亲生的蛋晾在一边。薯片、短视频、"
     "滤镜脸，都是同一个套路：把某个本来有意义的信号放大到现实里不存在的程度。"),
    (7701000000000000004, "MCP 协议 10 分钟搞懂", 1_790_300_000, "#AI编程 #MCP #Agent",
     (15600, 603, 2100, 4800),
     "MCP 全称 Model Context Protocol，一句话：给 AI 助手插工具的统一插头。"
     "它跑在 stdio 上，消息是按行分隔的 JSON-RPC。助手启动时先问一句 tools/list，"
     "服务器回一张工具清单，每个工具带名字、说明和参数表；要用的时候发 tools/call，"
     "带上工具名和参数，服务器执行完把结果塞回 content 里。写过一个你就会发现，"
     "本质上就是把你已有的命令行能力，包成模型能看懂、能自己决定什么时候调的样子。"),
    (7701000000000000005, "我的 2026 建站工具箱", 1_788_900_000, "#工具分享",
     (4300, 150, 320, 980), None),  # a work with no generated transcript yet
]

FAVS = [
    (7688000000000000001, "Claude Code 高级用法合集", "程序员小章", (45000, 1800, 6200, 15000)),
    (7688000000000000002, "手搓一个会用工具的 Agent", "AI 日记", (33000, 1200, 4100, 9800)),
    (7688000000000000003, "向量数据库怎么选", "数据科学家老王", (21000, 540, 1500, 6300)),
]
FAV_TIME_US = {f[0]: (1_794_000_000 - i * 86400) * 1_000_000 for i, f in enumerate(FAVS)}


def ok(biz):
    return {"ok": True, "data": {"err_no": 0, "err_msg": "", "data": biz}}


def api_error(err_no, msg):
    return {"ok": False, "error": {"code": "API_ERROR", "message": "request failed"},
            "data": {"err_no": err_no, "err_msg": msg}}


def item(wid, title, created_s, tags, stats, author="知识up主·橙子", own=True):
    open_id = f"ou-{wid}"
    related = {f"{wid}.1": {"BaseInfo": {"OpenId": open_id, "Nickname": author}}}
    return {
        "ItemInfo": {
            "BaseInfo": {"Id": wid, "CreateTime": created_s, "GroupId": wid, "OpenUserId": open_id,
                         "Desc": f"{title} {tags}", "ItemTitle": title},
            "MarkerInfo": {"IsCollected": not own}, "StatusInfo": {"IsUserDigged": not own},
            "ShareInfo": {"Url": f"https://www.iesdouyin.com/share/video/{wid}/"},
            "StatisticsInfo": dict(zip(("DiggCountI64", "CommentCountI64", "ShareCountI64", "CollectCount"), stats)),
        },
        "RelatedUserInfo": related,
    }


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def page(rows, when, args, list_key):
    count = int(opt(args, "--count", 20))
    max_time = int(opt(args, "--max-time", 0)) or 1 << 62
    eligible = [r for r in rows if when(r) < max_time]
    batch = eligible[:count]
    return ok({
        "Cursor": when(batch[-1]) if batch else 0,
        "HasMore": len(eligible) > len(batch),
        "ItemIds": [r["ItemInfo"]["BaseInfo"]["Id"] for r in batch],
        list_key: batch,
        "FilterReason": {},
    })


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] in (["--version"], ["-v"]):
        print(f"douyin-open-cli version {VERSION}")
        return
    stdin = sys.stdin.read() if "-" in args else None
    path = []
    for a in args:  # the command path is the leading tokens before the first flag
        if a.startswith("-"):
            break
        path.append(a)
    cmd = " ".join(path)

    if cmd == "video list":
        mine = [item(*w[:5]) for w in WORKS]
        sys.stdout.write(json.dumps(page(mine, lambda r: r["ItemInfo"]["BaseInfo"]["CreateTime"] * 1000,
                                         args, "AwemeList"), ensure_ascii=False))
    elif cmd == "user favorites":
        favs = [item(wid, title, FAV_TIME_US[wid] // 1_000_000, "", stats, author=author, own=False)
                for wid, title, author, stats in FAVS]
        sys.stdout.write(json.dumps(page(favs, lambda r: FAV_TIME_US[r["ItemInfo"]["BaseInfo"]["Id"]],
                                         args, "Items"), ensure_ascii=False))
    elif cmd in ("video text", "video parse"):
        vid = int(json.loads(stdin)["item_id"]) if stdin else int(opt(args, "--video-id", 0))
        text = next((w[5] for w in WORKS if w[0] == vid), "__notmine__")
        if text == "__notmine__":
            sys.stdout.write(json.dumps(api_error(28001007, "只能查自己的视频"), ensure_ascii=False)); sys.exit(1)
        if text is None:
            sys.stdout.write(json.dumps(api_error(28001007, "item_id not available"), ensure_ascii=False)); sys.exit(1)
        sys.stdout.write(json.dumps(ok({"high_quality_text": text}), ensure_ascii=False))
    else:
        sys.stdout.write(json.dumps(ok({}), ensure_ascii=False))


if __name__ == "__main__":
    main()
