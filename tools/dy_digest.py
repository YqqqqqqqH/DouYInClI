#!/usr/bin/env python3
"""dy_digest: turn your Douyin works / favorites into a local Markdown knowledge base.

Built on the official `douyin-open-cli` (public build >= 1.0.11, after the 2026-12-05 rollback):
  video list      -> my own works, AwemeList + StatisticsInfo   (cursor in ms)
  user favorites  -> my favorites, Items + ItemTimeMap          (cursor in µs)
  video text      -> high_quality_text — since 2026-12-05 ONLY for your own works

Standard library only. Calls are serial, spaced by --sleep, and transcripts are cached so
the same work is never requested twice.

Response schema (ItemInfo.BaseInfo / StatisticsInfo / ShareInfo, gateway wrapper data.data)
follows what huashu-douyin-kit (MIT) observed against the live API; extraction falls back to
a defensive key search if the shape changes. Use --raw-only to inspect the real JSON.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

KINDS = {
    # kind: (cli args, list key, time-map key, time-map unit per second, label)
    "mine": (["video", "list"], "AwemeList", None, 1, "我的作品"),
    "favorites": (["user", "favorites"], "Items", "ItemTimeMap", 1_000_000, "我的收藏"),
}

ID_KEYS = ("id", "item_id", "itemid", "aweme_id", "awemeid", "video_id", "videoid")
TITLE_KEYS = ("itemtitle", "item_title", "title")
DESC_KEYS = ("desc", "description", "caption")
TIME_KEYS = ("createtime", "create_time", "publishtime", "publish_time")
AUTHOR_KEYS = ("nickname", "author_name", "authorname")
TEXT_KEYS = ("high_quality_text", "highqualitytext")
STAT_KEYS = {  # name: candidate keys inside StatisticsInfo
    "digg": ("DiggCountI64", "DiggCount", "digg_count"),
    "comment": ("CommentCountI64", "CommentCount", "comment_count"),
    "share": ("ShareCountI64", "ShareCount", "share_count"),
    "collect": ("CollectCountI64", "CollectCount", "collect_count"),
}
OWN_ONLY_MARK = "只能查自己"  # 28001007 message for other people's works since 2026-12-05


class CliError(RuntimeError):
    def __init__(self, message: str, payload: Any = None):
        super().__init__(message)
        self.payload = payload

    def mentions(self, needle: str) -> bool:
        return needle in str(self) or needle in json.dumps(self.payload, ensure_ascii=False)


# ---------------------------------------------------------------- JSON helpers

def find_key(obj: Any, keys: Iterable[str]) -> Any:
    """Breadth-first search for the first non-empty value whose key matches `keys` (case-insensitive)."""
    wanted = {k.lower() for k in keys}
    queue = [obj]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in wanted and v not in (None, ""):
                    return v
            queue.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            queue.extend(v for v in cur if isinstance(v, (dict, list)))
    return None


def find_items(obj: Any) -> list[dict]:
    """Fallback: the first list of dicts that look like works (have an id-like key somewhere)."""
    queue = [obj]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, list) and cur and all(isinstance(x, dict) for x in cur):
            if any(find_key(x, ID_KEYS) is not None for x in cur):
                return cur
        if isinstance(cur, dict):
            queue.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            queue.extend(v for v in cur if isinstance(v, (dict, list)))
    return []


def unwrap(payload: Any) -> dict:
    """CLI envelope {"ok", "data"}; the gateway may wrap business fields again in data.data."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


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


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def normalize(it: dict, time_map: dict | None = None, unit: int = 1) -> dict:
    """Flatten one AwemeList / Items entry into the fields the notes need."""
    info = it.get("ItemInfo") if isinstance(it.get("ItemInfo"), dict) else it
    base = info.get("BaseInfo") if isinstance(info.get("BaseInfo"), dict) else info
    stats = info.get("StatisticsInfo") if isinstance(info.get("StatisticsInfo"), dict) else {}
    vid = base.get("Id")
    if vid is None:
        vid = find_key(it, ID_KEYS)
    vid = str(vid) if vid is not None else None

    # RelatedUserInfo can hold several users; the author is the one whose OpenId is BaseInfo.OpenUserId.
    author = None
    related = it.get("RelatedUserInfo")
    if isinstance(related, dict):
        users = [u.get("BaseInfo") or u for u in related.values() if isinstance(u, dict)]
        owner = base.get("OpenUserId")
        pick = next((u for u in users if owner and u.get("OpenId") == owner), users[0] if users else None)
        author = pick.get("Nickname") if pick else None
    author = author or find_key(it, AUTHOR_KEYS)

    saved = None
    if time_map and vid in time_map:
        saved = to_datetime((_int(time_map[vid]) or 0) // unit) if unit > 1 else to_datetime(time_map[vid])

    return {
        "id": vid,
        "title": find_key(base, TITLE_KEYS) or "",
        "desc": find_key(base, DESC_KEYS) or "",
        "created": to_datetime(find_key(base, TIME_KEYS)),
        "saved": saved,
        "author": author,
        "url": (info.get("ShareInfo") or {}).get("Url") if isinstance(info.get("ShareInfo"), dict) else None,
        "filtered": it.get("FilterReason") or info.get("FilterReason") or None,
        **{name: next((_int(stats[k]) for k in keys if k in stats), None) for name, keys in STAT_KEYS.items()},
    }


def headline(w: dict, width: int = 60) -> str:
    raw = w["title"] or (w["desc"] or "").split("#")[0]
    line = (str(raw).strip().splitlines() or [""])[0].strip()
    return line[:width] or f"作品 {w['id']}"


# ---------------------------------------------------------------- CLI wrapper

def default_cli() -> list[str]:
    env = os.environ.get("DOUYIN_OPEN_CLI")
    if env:
        return [env]
    found = shutil.which("douyin-open-cli")
    if found:
        return [found]
    for p in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "douyin-open-cli" / "bin" / "douyin-open-cli.exe",
        Path.home() / ".local" / "bin" / "douyin-open-cli",
    ):
        if p.is_file():
            return [str(p)]
    return ["douyin-open-cli"]


@dataclass
class RawResult:
    code: int
    stdout: str
    stderr: str
    payload: Any  # parsed stdout JSON, or None


class DouyinCli:
    def __init__(self, cli: list[str], sleep: float = 1.0, timeout: float = 120.0):
        self.cli = cli
        self.sleep = sleep
        self.timeout = timeout
        self._last_call = 0.0

    def raw(self, args: list[str], stdin: str | None = None, throttle: bool = True) -> RawResult:
        """Run the CLI once. Throttled calls are spaced by `sleep` (help/version need no throttle)."""
        if throttle:
            wait = self.sleep - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
        proc = subprocess.run(
            self.cli + args, input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=self.timeout,
        )
        try:
            payload = json.loads(proc.stdout) if proc.stdout.strip() else None
        except json.JSONDecodeError:
            payload = None
        return RawResult(proc.returncode, proc.stdout or "", proc.stderr or "", payload)

    def run(self, args: list[str], stdin: str | None = None) -> dict:
        r = self.raw(args, stdin)
        # Business JSON is on stdout; update notices go to stderr and are ignored.
        payload = r.payload
        if payload is None:
            tail = (r.stderr or r.stdout).strip()[-500:]
            raise CliError(f"`{' '.join(args)}` exited {r.code} without JSON: {tail}")
        if isinstance(payload, dict) and payload.get("ok") is False:
            err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            parts = [str(err.get("code") or "ERROR"), str(err.get("message") or "request failed")]
            if data.get("err_no"):
                parts.append(f"err_no={data['err_no']} {data.get('err_msg') or ''}".strip())
            raise CliError(": ".join(parts), payload)
        return payload

    def list_page(self, kind: str, count: int, max_time: int | None) -> dict:
        args = list(KINDS[kind][0]) + ["--count", str(count)]
        if max_time:
            args += ["--max-time", str(max_time)]
        return self.run(args)

    def video_text(self, vid: str) -> str | None:
        # --data - keeps the id a string (no integer precision loss) and avoids shell quoting.
        payload = self.run(["video", "text", "--data", "-"], stdin=json.dumps({"item_id": vid}))
        text = find_key(payload, TEXT_KEYS)
        return str(text) if text else None


# ---------------------------------------------------------------- pipeline

def collect(cli: DouyinCli, kind: str, limit: int, page_size: int, raw_dir: Path | None,
            max_pages: int = 50) -> tuple[list[dict], int]:
    """Return (works, number of work ids the server listed).

    The server lists ids in ItemIds but returns details for only some of them (the rest are
    filtered, FilterReason often empty). A page can have ids and zero details while HasMore is
    true, so paging continues as long as the page listed ids and the cursor moves back in time.
    """
    _, list_key, map_key, unit, _ = KINDS[kind]
    works: list[dict] = []
    seen: set[str] = set()
    ids_listed = 0
    cursor: int | None = None
    page = 0
    while len(works) < limit and page < max_pages:
        page += 1
        resp = cli.list_page(kind, page_size, cursor)
        if raw_dir is not None:
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / f"{kind}-page-{page:03d}.json").write_text(
                json.dumps(resp, ensure_ascii=False, indent=2), encoding="utf-8")
        biz = unwrap(resp)
        batch = biz.get(list_key)
        if not isinstance(batch, list):
            batch = find_items(resp)
        time_map = biz.get(map_key) if map_key and isinstance(biz.get(map_key), dict) else None
        new = 0
        for it in batch:
            if not isinstance(it, dict):
                continue
            w = normalize(it, time_map, unit)
            if w["id"] and w["id"] not in seen:
                seen.add(w["id"])
                works.append(w)
                new += 1
        page_ids = biz.get("ItemIds") if isinstance(biz.get("ItemIds"), list) else []
        ids_listed += len(page_ids) or len(batch)
        has_more = biz.get("HasMore", find_key(biz, ("has_more", "hasmore")))
        next_cursor = _int(biz.get("Cursor", find_key(biz, ("cursor", "max_cursor", "next_cursor"))))
        if not (page_ids or new) or has_more in (False, 0, "false") or not next_cursor:
            break
        if cursor is not None and next_cursor >= cursor:  # cursor must move back in time
            break
        cursor = next_cursor
    return works[:limit], ids_listed


def _slug(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]", "_", s)[:64]


def _yaml(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, dt.datetime):
        v = v.isoformat(timespec="seconds")
    return json.dumps(str(v), ensure_ascii=False)


def ratio(a: int | None, b: int | None) -> str:
    return f"{a / b:.0%}" if a is not None and b else "-"


def render_note(kind: str, w: dict, text: str | None, note: str | None) -> tuple[str, str]:
    when = w["saved"] or w["created"]
    name = f"{when:%Y-%m-%d}-{_slug(w['id'])}.md" if when else f"undated-{_slug(w['id'])}.md"
    fm = {
        "id": w["id"], "source": KINDS[kind][4], "title": headline(w, 200), "author": w["author"],
        "created": w["created"], "saved": w["saved"], "url": w["url"],
        "digg": w["digg"], "comment": w["comment"], "share": w["share"], "collect": w["collect"],
        "fetched_at": dt.datetime.now(),
    }
    lines = ["---"] + [f"{k}: {_yaml(v)}" for k, v in fm.items() if v is not None] + ["tags: [douyin]", "---", ""]
    lines += [f"# {headline(w, 80)}", ""]
    if w["url"]:
        lines += [f"[在抖音打开]({w['url']})", ""]
    if w["digg"] is not None:
        lines += [f"赞 {w['digg']} · 评 {w['comment']} · 转 {w['share']} · 藏 {w['collect']}"
                  f"（收藏/点赞 {ratio(w['collect'], w['digg'])}）", ""]
    if w["desc"] and w["desc"].strip() != str(w["title"]).strip():
        lines += ["## 简介", "", w["desc"].strip(), ""]
    if w["filtered"]:
        lines += [f"> 作品已删除或不可见（{w['filtered']}）", ""]
    if text:
        lines += ["## 文稿", "", text.strip(), ""]
    elif note:
        lines += [f"> 没有文稿：{note}", ""]
    lines += ["## 我的笔记", "", "- ", ""]
    return name, "\n".join(lines)


def render_index(kind: str, rows: list[tuple[str, dict, bool]]) -> str:
    out = [f"# {KINDS[kind][4]}", "", f"生成于 {dt.datetime.now():%Y-%m-%d %H:%M}，共 {len(rows)} 条。", ""]
    if kind == "mine":
        out += ["| 发布 | 标题 | 赞 | 评 | 转 | 藏 | 藏/赞 | 文稿 |", "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |"]
        for name, w, has_text in rows:
            date = f"{w['created']:%Y-%m-%d}" if w["created"] else ""
            title = headline(w, 40).replace("|", "/")
            out.append(f"| {date} | [{title}]({name}) | {w['digg'] if w['digg'] is not None else '-'} | "
                       f"{w['comment'] if w['comment'] is not None else '-'} | {w['share'] if w['share'] is not None else '-'} | "
                       f"{w['collect'] if w['collect'] is not None else '-'} | {ratio(w['collect'], w['digg'])} | "
                       f"{'✓' if has_text else ''} |")
    else:
        for name, w, has_text in rows:
            by = f" · {w['author']}" if w["author"] else ""
            out.append(f"- [{headline(w)}]({name}){by}{' · 有文稿' if has_text else ''}")
    return "\n".join(out) + "\n"


def build(cli: DouyinCli, kind: str, out: Path, limit: int, page_size: int,
          raw_only: bool, no_text: bool, log=print) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    works, ids_listed = collect(cli, kind, limit, page_size, out / "raw")
    hidden = ids_listed - len(works)
    log(f"{KINDS[kind][4]}：取到 {len(works)} 条" + (
        f"（接口列出 {ids_listed} 个作品 ID，其中 {hidden} 个没有返回详情，多为服务端过滤）"
        if hidden > 0 and len(works) < limit else ""))
    if raw_only:
        log(f"原始 JSON 已写入 {out / 'raw'}")
        return {"items": len(works), "notes": 0}

    cache_path = out / ".cache" / "texts.json"
    cache: dict[str, dict] = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    text_on, blocked = not no_text, None
    rows = []
    for i, w in enumerate(works, 1):
        text, note = None, None
        if w["id"] in cache:
            text, note = cache[w["id"]].get("text"), cache[w["id"]].get("note")
        elif blocked:
            note = blocked
        elif text_on and not w["filtered"]:
            try:
                text = cli.video_text(w["id"])
                note = None if text else "接口未返回文稿"
                cache[w["id"]] = {"text": text, "note": note}
            except CliError as e:
                note = str(e)
                if e.mentions(OWN_ONLY_MARK):
                    # Policy, not data: don't cache it, and stop asking for the rest of this run.
                    blocked = "video text 目前只能查自己的作品"
                    note = blocked
                    log(f"  ! {blocked}，后面的作品不再请求文稿")
                else:  # e.g. 28001007 item_id not available: stable, cache it
                    cache[w["id"]] = {"text": None, "note": note}
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        name, body = render_note(kind, w, text, note)
        (out / name).write_text(body, encoding="utf-8")
        rows.append((name, w, bool(text)))
        log(f"  [{i}/{len(works)}] {name}{'' if text else '（无文稿）'}")

    (out / "index.md").write_text(render_index(kind, rows), encoding="utf-8")
    return {"items": len(works), "notes": len(rows), "with_text": sum(1 for *_, t in rows if t)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抖音作品 / 收藏 → Markdown 知识库（基于 douyin-open-cli）")
    ap.add_argument("kind", choices=sorted(KINDS), help="mine=我的作品（含文稿、互动数据）, favorites=我的收藏")
    ap.add_argument("--limit", type=int, default=30, help="最多处理多少条（默认 30）")
    ap.add_argument("--page-size", type=int, default=20, help="每页条数 1-30（默认 20）")
    ap.add_argument("--out", type=Path, default=None, help="输出目录（默认 out/<kind>）")
    ap.add_argument("--sleep", type=float, default=1.0, help="两次调用的最小间隔秒数（默认 1）")
    ap.add_argument("--raw-only", action="store_true", help="只保存列表原始 JSON，不取文稿")
    ap.add_argument("--no-text", action="store_true", help="不调用 video text")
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

    # No `auth status` gate: an expired access token is refreshed by business commands
    # themselves, so only AUTH_REQUIRED from a real call means "scan again".
    try:
        stats = build(cli, a.kind, out, a.limit, a.page_size, a.raw_only, a.no_text)
    except FileNotFoundError:
        print("找不到 douyin-open-cli，请先安装，或用 --cli 指定路径。", file=sys.stderr)
        return 127
    except CliError as e:
        if e.mentions("AUTH_REQUIRED"):
            print("需要登录：运行 `douyin-open-cli auth login` 用抖音 App 扫码。", file=sys.stderr)
            return 2
        print(f"调用失败：{e}", file=sys.stderr)
        return 1
    print(json.dumps({"out": str(out), **stats}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
