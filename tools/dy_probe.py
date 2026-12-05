#!/usr/bin/env python3
"""dy_probe: daily capability probe for douyin-open-cli.

Command still listed != capability usable. This tool answers "what works today?":

1. Walks the local `--help` tree (no network) to record which commands and flags exist,
   so commands that come back after the 2026-12-05 rollback are noticed automatically.
2. Calls each known READ capability once with minimal arguments (count 1) and classifies
   the answer: live / own-only / offline (28001056) / needs new scope / bad args / missing.
3. Never calls WRITE commands (upload, publish, comment, avatar create/activate): it only
   checks whether they exist.
4. Saves a snapshot, diffs it with the last known state, appends CHANGELOG.md and writes
   latest.md. Exit code 3 means "something changed", for scheduled runs.

Snapshots hold statuses and error codes only, never your works, favorites or tokens.
Standard library only; reuses the CLI wrapper from dy_digest.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dy_digest import DouyinCli, RawResult, default_cli, find_items, normalize, unwrap  # noqa: E402

STATUS = {  # status: (icon, label)
    "LIVE": ("✅", "可用"),
    "LIVE_NO_DATA": ("✅", "可用（这条作品没有数据）"),
    "OWN_ONLY": ("🔒", "只能查自己"),
    "OFFLINE": ("⛔", "服务端已下线"),
    "SCOPE": ("🔑", "需要重新授权新权限"),
    "ARGS": ("❓", "命令存在，参数待确认"),
    "PRESENT": ("📝", "写命令存在（未调用）"),
    "MISSING": ("➖", "命令不存在"),
    "SKIPPED": ("⏭", "跳过"),
    "AUTH": ("🔑", "需要登录"),
    "ERROR": ("⚠️", "出错"),
}
# Statuses that say nothing about the capability itself; they never count as a change.
TRANSIENT = {"AUTH", "ERROR", "SKIPPED"}
RETRYABLE = re.compile(r"REQUEST_TIMEOUT|timeout|timed out|DID|IID|device identity|AUTH_DEVICE_UNAVAILABLE", re.I)


@dataclass
class Probe:
    id: str
    label: str
    path: str                      # command path, e.g. "video list"
    args: list[str] = field(default_factory=list)
    data: dict | None = None       # sent as `--data -`; "{own}" / "{other}" / "{any}" are filled in
    needs: str | None = None       # "own" | "other" | "any": which work id the probe needs
    write: bool = False            # write commands are never called


def catalog(now: int | None = None) -> list[Probe]:
    """Known capabilities: the 1.0.12 public set plus everything the 12-04 build (0.0.39) had."""
    now = int(now or time.time())
    since = str(now - 7 * 86400)
    return [
        Probe("works", "我的作品列表", "video list", ["--count", "1"]),
        Probe("favorites", "我的收藏列表", "user favorites", ["--count", "1"]),
        Probe("text_own", "自己作品的文稿", "video text", data={"item_id": "{own}"}, needs="own"),
        Probe("text_other", "他人作品的文稿", "video text", data={"item_id": "{other}"}, needs="other"),
        Probe("video_get", "作品详情", "video get", ["--video-id", "{any}"], needs="any"),
        Probe("search_video", "搜索视频", "search video", ["--keyword", "AI", "--count", "1"]),
        Probe("search_users", "搜索用户", "search users", ["--keyword", "抖音", "--count", "1"]),
        Probe("comment_list", "读评论", "comment list", ["--video-id", "{any}", "--count", "1"], needs="any"),
        Probe("history_video", "观看历史", "history video", ["--count", "1"]),
        Probe("history_search", "搜索历史", "history search", ["--start-time", since, "--end-time", str(now)]),
        Probe("history_comment", "评论历史", "history comment", ["--start-time", since, "--end-time", str(now)]),
        Probe("likes", "我的点赞", "user likes", ["--count", "1"]),
        Probe("following", "我的关注", "user following", ["--count", "1"]),
        Probe("profile", "我的资料", "user profile"),
        Probe("avatar_profile", "AI 分身人设", "avatar profile get"),
        Probe("avatar_biz", "AI 分身场景", "avatar biz list"),
        Probe("high_code_avatar", "高代码分身", "high-code-avatar get"),
        Probe("upload", "上传视频", "video upload", write=True),
        Probe("publish", "投稿", "video publish", write=True),
        Probe("comment_create", "发评论", "comment create", write=True),
        Probe("comment_reply", "回评论", "comment reply", write=True),
        Probe("avatar_create", "创建 AI 分身", "avatar create", write=True),
        Probe("avatar_profile_update", "修改分身人设", "avatar profile update", write=True),
        Probe("avatar_activate", "开通分身场景", "avatar biz activate", write=True),
    ]


# ---------------------------------------------------------------- help tree

SECTION = re.compile(r"^([A-Za-z][A-Za-z ]*):\s*$")
CMD_LINE = re.compile(r"^\s{2,}([a-z][\w-]*)(?:\s{2,}.*)?\s*$")
FLAG_LINE = re.compile(r"^\s+(?:-\w,\s+)?(--[\w-]+)")


def parse_help(text: str) -> tuple[list[str], list[str]]:
    """Parse cobra-style help: subcommands from any '... Commands:' section, local flags from 'Flags:'."""
    subs: list[str] = []
    flags: list[str] = []
    section = None
    for line in text.splitlines():
        m = SECTION.match(line)
        if m:
            section = m.group(1).strip().lower()
            continue
        if not line.strip() or section is None:
            continue
        if section.endswith("commands"):
            m = CMD_LINE.match(line)
            if m and m.group(1) not in ("help", "completion"):
                subs.append(m.group(1))
        elif section == "flags":
            m = FLAG_LINE.match(line)
            if m and m.group(1) != "--help":
                flags.append(m.group(1))
    return subs, flags


def discover(cli: DouyinCli, max_depth: int = 3) -> dict[str, list[str]] | None:
    """{command path: sorted local flags}; None when the help output can't be parsed."""
    root = cli.raw(["--help"], throttle=False)
    subs, _ = parse_help(root.stdout or root.stderr)
    if not subs:
        return None
    tree: dict[str, list[str]] = {}

    def walk(path: list[str], depth: int) -> None:
        r = cli.raw(path + ["--help"], throttle=False)
        children, flags = parse_help(r.stdout or r.stderr)
        tree[" ".join(path)] = sorted(set(flags))
        if depth < max_depth:
            for c in children:
                walk(path + [c], depth + 1)

    for s in subs:
        walk([s], 1)
    return tree


def cli_version(cli: DouyinCli) -> str | None:
    r = cli.raw(["--version"], throttle=False)
    m = re.search(r"\d+\.\d+\.\d+[\w.+-]*", r.stdout + " " + r.stderr)
    return m.group(0) if m else None


# ---------------------------------------------------------------- classification

def classify(r: RawResult) -> tuple[str, str]:
    p = r.payload
    if isinstance(p, dict):
        if p.get("ok") is True:
            return "LIVE", ""
        err = p.get("error") if isinstance(p.get("error"), dict) else {}
        data = p.get("data") if isinstance(p.get("data"), dict) else {}
        code = str(err.get("code") or "")
        text = " ".join(str(x) for x in (code, err.get("message") or "", data.get("err_no") or "",
                                         data.get("err_msg") or "") if x).strip()
        detail = text[:160]
        if "AUTH_REQUIRED" in code:
            return "AUTH", detail
        if "28001056" in text or "已下线" in text:
            return "OFFLINE", detail
        if "只能查自己" in text:
            return "OWN_ONLY", detail
        if "item_id not available" in text:
            return "LIVE_NO_DATA", detail
        if "scope" in text.lower():
            return "SCOPE", detail
        if any(k in code.upper() for k in ("USAGE", "INVALID_ARG", "VALIDATION", "FLAG")):
            return "ARGS", detail
        return "ERROR", detail
    blob = (r.stderr.strip() or r.stdout.strip())
    low = blob.lower()
    if "unknown command" in low:
        return "MISSING", blob[-160:]
    if "flag" in low or "required" in low or "invalid argument" in low:
        return "ARGS", blob[-160:]
    return "ERROR", (blob[-160:] or f"exit {r.code}, no output")


def filter_flags(args: list[str], allowed: list[str]) -> list[str]:
    """Drop `--flag value` pairs the installed command doesn't have."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        has_value = a.startswith("--") and i + 1 < len(args) and not args[i + 1].startswith("--")
        if a.startswith("--") and a not in allowed:
            i += 2 if has_value else 1
            continue
        out.append(a)
        i += 1
    return out


def first_id(payload) -> str | None:
    biz = unwrap(payload)
    items = biz.get("AwemeList") or biz.get("Items")
    if not isinstance(items, list):
        items = find_items(payload)
    for it in items or []:
        if isinstance(it, dict):
            vid = normalize(it)["id"]
            if vid:
                return vid
    return None


# ---------------------------------------------------------------- probe run

def run_probes(cli: DouyinCli, tree: dict | None, offline: bool, now: int | None = None, log=print) -> dict:
    caps: dict[str, dict] = {}
    ids: dict[str, str | None] = {"own": None, "other": None}
    auth_failed = False

    def rec(p: Probe, status: str, detail: str = "") -> None:
        caps[p.id] = {"label": p.label, "command": p.path, "write": p.write, "status": status, "detail": detail}

    for p in catalog(now):
        if tree is not None and p.path not in tree:
            rec(p, "MISSING")
            continue
        if p.write:
            rec(p, "PRESENT" if tree is not None else "SKIPPED", "" if tree is not None else "读不到帮助，无法确认")
            continue
        if offline:
            rec(p, "SKIPPED", "离线模式")
            continue
        if auth_failed:
            rec(p, "AUTH", "未登录，未调用")
            continue
        wanted = {"own": ids["own"], "other": ids["other"], "any": ids["own"] or ids["other"]}
        if p.needs and not wanted[p.needs]:
            rec(p, "SKIPPED", "没有可用的作品 ID")
            continue
        fill = lambda s: s.replace("{own}", wanted["own"] or "").replace("{other}", wanted["other"] or "").replace(
            "{any}", wanted["any"] or "")
        args = [fill(a) for a in p.args]
        if tree is not None:
            args = filter_flags(args, tree[p.path])
        stdin = None
        if p.data is not None:
            args += ["--data", "-"]
            stdin = json.dumps({k: fill(v) for k, v in p.data.items()})
        r = cli.raw(p.path.split() + args, stdin)
        status, detail = classify(r)
        if status == "ERROR" and RETRYABLE.search(detail):
            r = cli.raw(p.path.split() + args, stdin)
            status, detail = classify(r)
        if status == "AUTH":
            auth_failed = True
        rec(p, status, detail)
        if status == "LIVE" and p.id == "works":
            ids["own"] = first_id(r.payload)
        if status == "LIVE" and p.id == "favorites":
            vid = first_id(r.payload)
            ids["other"] = vid if vid != ids["own"] else None
        log(f"  {STATUS[status][0]} {p.label:<10} {p.path}")
    return caps


def merge_known(caps: dict, previous: dict | None) -> None:
    """Carry the last non-transient status forward so a bad run doesn't look like a change."""
    prev = (previous or {}).get("capabilities", {})
    for cid, c in caps.items():
        if c["status"] in TRANSIENT:
            c["last_known"] = (prev.get(cid) or {}).get("last_known")
        else:
            c["last_known"] = c["status"]


def fmt(status: str | None) -> str:
    return f"{STATUS[status][0]} {STATUS[status][1]}" if status else "（首次记录）"


def diff(old: dict | None, new: dict) -> list[str]:
    if not old:
        return []
    lines = []
    if old.get("cli_version") != new.get("cli_version"):
        lines.append(f"CLI 版本：{old.get('cli_version')} → {new.get('cli_version')}")
    if old.get("help_available") and new.get("help_available"):
        oc, nc = old["commands"], new["commands"]
        known = {pr.path for pr in catalog()}

        def leaves(paths: set[str], tree: dict) -> list[str]:
            return sorted(c for c in paths if not any(o.startswith(c + " ") for o in tree))

        def names(cmds: list[str]) -> str:
            return "、".join(f"`{c}`" for c in cmds)

        added, removed = leaves(set(nc) - set(oc), nc), leaves(set(oc) - set(nc), oc)
        if added:
            fresh = [c for c in added if c not in known]
            lines.append(f"新增 {len(added)} 条命令" + (f"，其中不在已知清单里的：{names(fresh)}" if fresh else ""))
        if removed:
            lines.append(f"删除 {len(removed)} 条命令：{names(removed)}")
        for c in sorted(set(oc) & set(nc)):
            add, rem = sorted(set(nc[c]) - set(oc[c])), sorted(set(oc[c]) - set(nc[c]))
            if add or rem:
                lines.append(f"`{c}` 参数变化：" + " ".join([f"+{f}" for f in add] + [f"-{f}" for f in rem]))
    for cid, c in new["capabilities"].items():
        before = (old["capabilities"].get(cid) or {}).get("last_known")
        if c["status"] in TRANSIENT or before == c["status"]:
            continue
        lines.append(f"{c['label']}（`{c['command']}`）：{fmt(before)} → {fmt(c['status'])}")
    return lines


def report(snap: dict, changes: list[str]) -> str:
    caps = snap["capabilities"]
    live = sum(1 for c in caps.values() if c["status"] in ("LIVE", "LIVE_NO_DATA"))
    out = [
        "# 抖音 CLI 能力探针", "",
        f"- 时间：{snap['probed_at']}",
        f"- CLI 版本：{snap.get('cli_version') or '未知'}",
        f"- 命令数（帮助树）：{len(snap['commands']) if snap['help_available'] else '读不到帮助'}",
        f"- 可用的读能力：{live} / {sum(1 for c in caps.values() if not c['write'])}", "",
    ]
    if changes:
        out += ["## 与上次相比的变化", ""] + [f"- {c}" for c in changes] + [""]
    out += ["## 能力", "", "| 能力 | 命令 | 状态 | 说明 |", "| --- | --- | --- | --- |"]
    for c in caps.values():
        icon, label = STATUS[c["status"]]
        detail = c["detail"].replace("|", "/").replace("\n", " ")
        if c["status"] in TRANSIENT and c.get("last_known"):
            detail = (detail + f"；上次已知：{fmt(c['last_known'])}").lstrip("；")
        out.append(f"| {c['label']} | `{c['command']}` | {icon} {label} | {detail} |")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抖音 CLI 能力探针：每天跑一次，记录哪些能力可用、何时变化")
    ap.add_argument("--state-dir", type=Path, default=Path("out") / "probe", help="快照与报告目录（默认 out/probe）")
    ap.add_argument("--offline", action="store_true", help="只读帮助树和版本，不发任何网络请求")
    ap.add_argument("--sleep", type=float, default=1.5, help="两次网络调用的最小间隔秒数（默认 1.5）")
    ap.add_argument("--cli", nargs="+", default=None, help="CLI 命令（默认自动查找 douyin-open-cli）")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    cli = DouyinCli(a.cli or default_cli(), sleep=a.sleep)
    state = a.state_dir
    (state / "snapshots").mkdir(parents=True, exist_ok=True)
    latest = state / "latest.json"
    previous = json.loads(latest.read_text(encoding="utf-8")) if latest.exists() else None

    try:
        version = cli_version(cli)
        tree = discover(cli)
        print(f"douyin-open-cli {version or '?'} · 帮助树 {len(tree) if tree is not None else '不可用'} 条命令")
        caps = run_probes(cli, tree, a.offline)
    except FileNotFoundError:
        print("找不到 douyin-open-cli，请先安装，或用 --cli 指定路径。", file=sys.stderr)
        return 127

    now = dt.datetime.now()
    snap = {
        "probed_at": now.isoformat(timespec="seconds"),
        "cli_version": version,
        "help_available": tree is not None,
        "commands": tree or (previous or {}).get("commands", {}),
        "capabilities": caps,
    }
    if tree is None:  # keep the old tree so a parse failure isn't reported as "everything removed"
        snap["help_available"] = False
    merge_known(caps, previous)
    changes = diff(previous, snap)

    text = report(snap, changes)
    (state / "snapshots" / f"{now:%Y%m%d-%H%M%S}.json").write_text(
        json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    latest.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    (state / "latest.md").write_text(text, encoding="utf-8")
    if previous is None or changes:
        title = f"## {now:%Y-%m-%d %H:%M} · CLI {version or '?'}"
        body = [f"- {c}" for c in changes] if changes else ["- 首次记录（基线）：" + "，".join(
            f"{c['label']} {STATUS[c['status']][0]}" for c in caps.values())]
        with (state / "CHANGELOG.md").open("a", encoding="utf-8") as f:
            f.write("\n".join([title, ""] + body + ["", ""]))

    if changes:
        print("\n与上次相比的变化：")
        for c in changes:
            print(f"  · {c}")
    elif previous is not None:
        print("\n与上次相比没有变化。")
    print(f"\n报告：{state / 'latest.md'}")

    auth = any(c["status"] == "AUTH" for c in caps.values())
    if auth:
        print("需要登录：运行 `douyin-open-cli auth login` 扫码后再探测。", file=sys.stderr)
    return 3 if changes else 2 if auth else 0


if __name__ == "__main__":
    sys.exit(main())
