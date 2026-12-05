#!/usr/bin/env python3
"""dy_digest: turn your Douyin favorites / own works into a local Markdown knowledge base.

Built on the official `douyin-open-cli` (v1.0.12 public commands only):
  user favorites  -> my favorited works      (time cursor in MICROseconds)
  video list      -> my own published works  (time cursor in MILLIseconds)
  video text      -> high_quality_text of one work

Standard library only. Calls are serial, spaced by --sleep, and text results are
cached so the same work is never requested twice.

The response field names of the list endpoints are not documented in the bundled
Skill, so extraction below is defensive (it searches for common key spellings).
Run once with --raw-only and look at the JSON if anything comes out empty.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable

KINDS = {
    # kind: (cli args, time unit per second, label)
    "favorites": (["user", "favorites"], 1_000_000, "我的收藏"),
    "mine": (["video", "list"], 1_000, "我的作品"),
}

ID_KEYS = ("item_id", "itemid", "aweme_id", "awemeid", "video_id", "videoid", "id")
TITLE_KEYS = ("title", "desc", "description", "item_title", "caption")
TIME_KEYS = ("create_time", "createtime", "publish_time", "publishtime", "collect_time", "collecttime")
AUTHOR_KEYS = ("nickname", "author_name", "authorname", "author_nickname")
CURSOR_KEYS = ("cursor", "max_cursor", "maxcursor", "next_cursor", "nextcursor")
HAS_MORE_KEYS = ("has_more", "hasmore")
TEXT_KEYS = ("high_quality_text", "highqualitytext")


class CliError(RuntimeError):
    def __init__(self, message: str, payload: Any = None):
        super().__init__(message)
        self.payload = payload


# ---------------------------------------------------------------- JSON helpers

def _norm(key: str) -> str:
    return key.lower()


def find_key(obj: Any, keys: Iterable[str]) -> Any:
    """Depth-first search for the first value whose key matches one of `keys` (case-insensitive)."""
    wanted = {_norm(k) for k in keys}
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if _norm(k) in wanted and v not in (None, ""):
                    return v
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(v for v in cur if isinstance(v, (dict, list)))
    return None


def _has_id(d: dict) -> bool:
    return any(_norm(k) in ID_KEYS for k in d)


def find_items(obj: Any) -> list[dict]:
    """Return the first list of dicts that look like works (have an id-like key)."""
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, list) and cur and all(isinstance(x, dict) for x in cur):
            if any(_has_id(x) or find_key(x, ID_KEYS) is not None for x in cur):
                return cur
        if isinstance(cur, dict):
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(v for v in cur if isinstance(v, (dict, list)))
    return []


def item_id(item: dict) -> str | None:
    v = find_key(item, ID_KEYS)
    return str(v) if v is not None else None


def to_datetime(value: Any) -> dt.datetime | None:
    """Best-effort: accept s / ms / µs epoch numbers."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    for scale in (1, 1_000, 1_000_000):
        secs = n / scale
        if secs < 4_102_444_800:  # before 2100-01-01
            return dt.datetime.fromtimestamp(secs)
    return None


# ---------------------------------------------------------------- CLI wrapper

def default_cli() -> list[str]:
    env = os.environ.get("DOUYIN_OPEN_CLI")
    if env:
        return [env]
    found = shutil.which("douyin-open-cli")
    if found:
        return [found]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        p = Path(local) / "douyin-open-cli" / "bin" / "douyin-open-cli.exe"
        if p.exists():
            return [str(p)]
    return ["douyin-open-cli"]


class DouyinCli:
    def __init__(self, cli: list[str], sleep: float = 1.0, timeout: float = 120.0):
        self.cli = cli
        self.sleep = sleep
        self.timeout = timeout
        self._last_call = 0.0

    def run(self, args: list[str], stdin: str | None = None) -> dict:
        wait = self.sleep - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()
        proc = subprocess.run(
            self.cli + args,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout,
        )
        # Business JSON is on stdout; update notices go to stderr and are ignored.
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            tail = (proc.stderr or proc.stdout).strip()[-500:]
            raise CliError(f"`{' '.join(args)}` exited {proc.returncode} without JSON: {tail}")
        if isinstance(payload, dict) and payload.get("ok") is False:
            err = payload.get("error") or {}
            code = err.get("code") if isinstance(err, dict) else None
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise CliError(f"{code or 'ERROR'}: {msg or 'request failed'}", payload)
        return payload

    def auth_status(self) -> dict:
        return self.run(["auth", "status"])

    def list_page(self, kind: str, count: int, max_time: int | None) -> dict:
        args = list(KINDS[kind][0]) + ["--count", str(count)]
        if max_time:
            args += ["--max-time", str(max_time)]
        return self.run(args)

    def video_text(self, vid: str) -> str | None:
        # --data - keeps the id as a string (no integer precision loss) and avoids shell quoting.
        payload = self.run(["video", "text", "--data", "-"], stdin=json.dumps({"item_id": vid}))
        text = find_key(payload, TEXT_KEYS)
        return str(text) if text else None


# ---------------------------------------------------------------- pipeline

def collect(cli: DouyinCli, kind: str, limit: int, page_size: int, raw_dir: Path | None) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    cursor: int | None = None
    page = 0
    while len(items) < limit:
        page += 1
        resp = cli.list_page(kind, min(page_size, limit - len(items)) if page_size > 0 else 20, cursor)
        if raw_dir is not None:
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / f"{kind}-page-{page:03d}.json").write_text(
                json.dumps(resp, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        batch = find_items(resp)
        new = 0
        for it in batch:
            vid = item_id(it)
            if vid and vid not in seen:
                seen.add(vid)
                items.append(it)
                new += 1
        has_more = find_key(resp, HAS_MORE_KEYS)
        next_cursor = find_key(resp, CURSOR_KEYS)
        try:
            next_cursor = int(next_cursor) if next_cursor is not None else None
        except (TypeError, ValueError):
            next_cursor = None
        if new == 0 or has_more in (False, 0, "false") or next_cursor is None:
            break
        if cursor is not None and next_cursor >= cursor:  # cursor must move backwards in time
            break
        cursor = next_cursor
    return items[:limit]


def _slug(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]", "_", s)[:64]


def _yaml_str(s: Any) -> str:
    return json.dumps("" if s is None else str(s), ensure_ascii=False)


def render_note(kind: str, it: dict, text: str | None, error: str | None) -> tuple[str, str]:
    vid = item_id(it) or "unknown"
    title = find_key(it, TITLE_KEYS)
    when = to_datetime(find_key(it, TIME_KEYS))
    author = find_key(it, AUTHOR_KEYS)
    date = when.strftime("%Y-%m-%d") if when else "undated"
    name = f"{date}-{_slug(vid)}.md"
    heading = (str(title).strip().splitlines() or [""])[0][:80] if title else f"作品 {vid}"
    lines = [
        "---",
        f"id: {_yaml_str(vid)}",
        f"source: {_yaml_str(KINDS[kind][2])}",
        f"title: {_yaml_str(title)}",
        f"author: {_yaml_str(author)}",
        f"time: {_yaml_str(when.isoformat(timespec='seconds') if when else '')}",
        f"fetched_at: {_yaml_str(dt.datetime.now().isoformat(timespec='seconds'))}",
        "tags: [douyin]",
        "---",
        "",
        f"# {heading}",
        "",
    ]
    if text:
        lines += ["## 文本", "", text.strip(), ""]
    else:
        lines += [f"> 未获取到文本{f'：{error}' if error else ''}", ""]
    lines += ["## 我的笔记", "", "- ", ""]
    return name, "\n".join(lines)


def build(cli: DouyinCli, kind: str, out: Path, limit: int, page_size: int,
          raw_only: bool, no_text: bool, log=print) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    raw_dir = out / "raw"
    items = collect(cli, kind, limit, page_size, raw_dir)
    log(f"{KINDS[kind][2]}：取到 {len(items)} 条")
    if raw_only:
        log(f"原始 JSON 已写入 {raw_dir}")
        return {"items": len(items), "notes": 0}

    cache_path = out / ".cache" / "texts.json"
    cache: dict[str, dict] = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    rows = []
    for i, it in enumerate(items, 1):
        vid = item_id(it) or ""
        text, error = None, None
        if not no_text and vid:
            if vid in cache:
                text, error = cache[vid].get("text"), cache[vid].get("error")
            else:
                try:
                    text = cli.video_text(vid)
                except CliError as e:
                    error = str(e)
                cache[vid] = {"text": text, "error": error}
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        name, body = render_note(kind, it, text, error)
        (out / name).write_text(body, encoding="utf-8")
        title = find_key(it, TITLE_KEYS)
        rows.append((name, (str(title).splitlines() or [""])[0][:60] if title else vid, bool(text)))
        log(f"  [{i}/{len(items)}] {name}{'' if text or no_text else '（无文本）'}")

    index = [f"# {KINDS[kind][2]}", "", f"生成于 {dt.datetime.now():%Y-%m-%d %H:%M}，共 {len(rows)} 条。", ""]
    index += [f"- [{t}]({n}){'' if ok else ' · 无文本'}" for n, t, ok in rows]
    (out / "index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    return {"items": len(items), "notes": len(rows), "with_text": sum(ok for *_, ok in rows)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抖音收藏 / 作品 → Markdown 知识库（基于 douyin-open-cli）")
    ap.add_argument("kind", choices=sorted(KINDS), help="favorites=我的收藏, mine=我的作品")
    ap.add_argument("--limit", type=int, default=30, help="最多处理多少条（默认 30）")
    ap.add_argument("--page-size", type=int, default=20, help="每页条数 1-30（默认 20）")
    ap.add_argument("--out", type=Path, default=None, help="输出目录（默认 out/<kind>）")
    ap.add_argument("--sleep", type=float, default=1.0, help="两次调用的最小间隔秒数（默认 1）")
    ap.add_argument("--raw-only", action="store_true", help="只保存列表原始 JSON，不取文本")
    ap.add_argument("--no-text", action="store_true", help="只生成列表笔记，不调用 video text")
    ap.add_argument("--skip-auth-check", action="store_true", help="跳过开头的 auth status 检查")
    ap.add_argument("--cli", nargs="+", default=None, help="CLI 命令（默认自动查找 douyin-open-cli）")
    a = ap.parse_args(argv)

    # Titles often contain emoji; don't crash on a GBK console.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if not 1 <= a.page_size <= 30:
        ap.error("--page-size 必须在 1-30 之间")
    if a.limit < 1:
        ap.error("--limit 必须 ≥ 1")
    cli = DouyinCli(a.cli or default_cli(), sleep=a.sleep)
    out = a.out or Path("out") / a.kind

    try:
        if not a.skip_auth_check:
            st = cli.auth_status()
            logged_in = find_key(st, ("logged_in",))
            if logged_in is False:
                print("未登录或票据缺失：请先运行 `douyin-open-cli auth login` 扫码。", file=sys.stderr)
                return 2
        stats = build(cli, a.kind, out, a.limit, a.page_size, a.raw_only, a.no_text)
    except FileNotFoundError:
        print("找不到 douyin-open-cli，请先安装，或用 --cli 指定路径。", file=sys.stderr)
        return 127
    except CliError as e:
        print(f"调用失败：{e}", file=sys.stderr)
        if "AUTH_REQUIRED" in str(e):
            print("登录已失效：运行 `douyin-open-cli auth login` 重新扫码。", file=sys.stderr)
        return 1
    print(json.dumps({"out": str(out), **stats}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
