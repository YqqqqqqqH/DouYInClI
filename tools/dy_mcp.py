#!/usr/bin/env python3
"""dy_mcp: a Model Context Protocol server over the three live douyin-open-cli reads.

After the 2026-12-05 rollback the public CLI only reads data that is yours and read-only:
`video list`, `video text` (own works), `user favorites`. This server wraps exactly those
and nothing else, so an Agent (Claude Code, Codex, ...) can ask questions about your own
works and transcripts without you shelling out to the CLI by hand. It never calls a write
command and never touches other people's data — there is no such capability to reach.

It also answers from dy_brain's local cache of the videos I saved (收藏夹第二大脑): Douyin's
AI summary, timestamped chapters and smart doc for each one, collected by
`python tools/dy_brain.py sync`. Those three tools read files only — no network, no Chrome,
no CLI.

Tools:
  list_my_videos          my works with the four interaction counts
  list_favorites          works I saved (title, author, link, counts)
  get_my_transcript       high_quality_text for one of my own works
  search_my_transcripts   keyword search across my works' transcripts, titles and captions
  refresh_my_library      re-pull works + transcripts into the local cache
  search_saved_videos     search the saved-video cache (titles, tags, AI summaries, chapters)
  get_saved_video         one saved video's full note: summary, chapters with points, smart doc
  list_saved_videos       saved videos, most recently saved first, filterable by tag/author/level

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (the MCP stdio transport); stdout
carries protocol messages only, everything else goes to stderr. Standard library only;
the CLI wrapper, pagination and transcript cache are reused from dy_digest.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dy_brain  # noqa: E402
from dy_digest import (  # noqa: E402
    CliError, DouyinCli, OWN_ONLY_MARK, collect, default_cli, headline, ratio,
)

PROTOCOL = "2025-06-18"          # echoed back to whatever the client asks for
SERVER_NAME = "douyin-mine"
SERVER_VERSION = "0.1.0"
WORKS_TTL = 6 * 3600             # re-pull the works list after this many seconds
NOT_AVAILABLE = "item_id not available"  # 28001007: own work with no generated transcript
BRAIN_SYNC = "python tools/dy_brain.py sync"
BRAIN_NOTE = ("文字来自抖音 AI 生成的摘要、章节和智能文稿，不是逐字稿；「只有标题和简介」的条目没有视频内容。"
              f"只读本地缓存，内容截至 last_sync，之后的新收藏要先运行 `{BRAIN_SYNC}`。")
LEVEL_CODE = {**{k: k for k in dy_brain.LEVEL_LABEL}, **{v: k for k, v in dy_brain.LEVEL_LABEL.items()}}


class ToolError(RuntimeError):
    """A tool failed in a way worth showing the user (isError=true), not a protocol error."""


# ---------------------------------------------------------------- shaping

def public_work(w: dict, kind: str) -> dict:
    """A JSON-safe view of a normalized work for tool output and the cache."""
    created = w["created"].strftime("%Y-%m-%d %H:%M") if isinstance(w["created"], dt.datetime) else None
    out = {
        "id": w["id"],
        "title": headline(w, 200),
        "desc": (w["desc"] or "").strip(),
        "created": created,
        "url": w["url"],
        "digg": w["digg"], "comment": w["comment"], "share": w["share"], "collect": w["collect"],
        "collect_over_digg": ratio(w["collect"], w["digg"]),
    }
    if kind == "favorites":
        out["author"] = w["author"]
    return out


def snippet(text: str, terms: list[str], width: int = 150) -> str:
    low = text.lower()
    pos = min((low.find(t.lower()) for t in terms if low.find(t.lower()) >= 0), default=-1)
    if pos < 0:
        clip = text[:width]
        return " ".join(clip.split()) + ("…" if len(text) > width else "")
    start = max(0, pos - width // 3)
    clip = text[start:start + width]
    return ("…" if start else "") + " ".join(clip.split()) + ("…" if start + width < len(text) else "")


def gist(it: dict, width: int = 200) -> str:
    """The opening of a saved video's AI summary; its chapter titles or caption when there is none."""
    if it.get("summary"):
        text = it["summary"]
    elif it.get("chapters"):
        text = "章节：" + "；".join(c["title"] for c in it["chapters"] if c.get("title"))
    else:
        text = it.get("desc") or ""
    text = " ".join(text.split())
    return text[:width] + ("…" if len(text) > width else "")


def saved_tags(it: dict) -> list[str]:
    return list(dict.fromkeys((it.get("hashtags") or []) + (it.get("tags") or [])))


def video_id(raw: str) -> str | None:
    """A bare id, or the id in a www.douyin.com link (/video/<id>, /note/<id>, ?modal_id=<id>)."""
    s = raw.strip()
    if re.fullmatch(r"[0-9]+", s):
        return s
    m = re.search(r"(?:video/|note/|modal_id=)([0-9]+)", s) or re.search(r"([0-9]{15,})", s)
    return m.group(1) if m else None


# ---------------------------------------------------------------- server

class DyMcpServer:
    def __init__(self, cli: DouyinCli, state_dir: Path, brain_dir: Path | None = None):
        self.cli = cli
        self.state = state_dir
        self.lib = state_dir / "library.json"
        self.brain_dir = Path(brain_dir) if brain_dir else dy_brain.default_dir()

    # ---- library cache (works list + transcripts) -----------------------

    def _load(self) -> dict:
        if self.lib.exists():
            try:
                return json.loads(self.lib.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        return {}

    def _save(self, cache: dict) -> None:
        texts = {k: v for k, v in (cache.get("texts") or {}).items() if not v.get("transient")}
        cache = {**cache, "texts": texts}
        self.state.mkdir(parents=True, exist_ok=True)
        self.lib.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

    def _fetch_works(self, kind: str, limit: int) -> list[dict]:
        page = max(1, min(limit, 30))
        norm, _ = collect(self.cli, kind, limit, page, None)
        return [public_work(w, kind) for w in norm]

    def _fill_transcripts(self, works: list[dict], texts: dict, refetch_empty: bool = False) -> None:
        """Fetch missing transcripts for `works`, caching them; stop asking once blocked to own works.

        A real transcript, once cached, is never re-fetched. An empty one ("没有生成文稿") is only
        temporary — Douyin generates transcripts later — so `refetch_empty` (set by refresh_my_library)
        re-pulls those; a plain search leaves them cached so it never hammers the API.
        """
        blocked = None
        for w in works:
            wid = w["id"]
            cached = texts.get(wid)
            if cached and cached.get("text"):
                continue  # real transcript already cached
            if cached and not cached.get("transient") and not refetch_empty:
                continue  # cached "no transcript yet"; don't re-pull on a plain search
            if blocked:
                texts[wid] = {"text": None, "note": blocked, "transient": True}
                continue
            try:
                t = self.cli.video_text(wid)
                texts[wid] = {"text": t, "note": None if t else "接口未返回文稿（这条作品没有生成文稿）"}
            except CliError as e:
                if e.mentions(OWN_ONLY_MARK):
                    blocked = "video text 目前只能查自己的作品"
                    texts[wid] = {"text": None, "note": blocked, "transient": True}
                elif e.mentions(NOT_AVAILABLE):
                    texts[wid] = {"text": None, "note": "这条作品没有生成文稿"}
                elif e.mentions("AUTH_REQUIRED"):
                    raise
                else:
                    texts[wid] = {"text": None, "note": str(e), "transient": True}

    def ensure_library(self, limit: int, force: bool = False) -> tuple[list[dict], dict]:
        cache = self._load()
        works = cache.get("works") or []
        texts = cache.get("texts") or {}
        fetched = cache.get("fetched_at", 0)
        stale = force or len(works) < limit or (time.time() - fetched) > WORKS_TTL
        if stale:
            try:
                works = self._fetch_works("mine", limit)
                cache["fetched_at"] = time.time()
            except CliError:
                if not works:
                    raise  # nothing cached to fall back to
        self._fill_transcripts(works[:limit], texts, refetch_empty=force)
        cache["works"], cache["texts"] = works, texts
        self._save(cache)
        return works, texts

    # ---- tools ----------------------------------------------------------

    def tool_list_my_videos(self, args: dict) -> Any:
        limit = _limit(args, 20)
        works = self._fetch_works("mine", limit)
        return {"count": len(works), "videos": works}

    def tool_list_favorites(self, args: dict) -> Any:
        limit = _limit(args, 20)
        works = self._fetch_works("favorites", limit)
        return {"count": len(works), "favorites": works}

    def tool_get_my_transcript(self, args: dict) -> Any:
        vid = str(args.get("video_id") or "").strip()
        if not vid:
            raise ToolError("需要 video_id（作品 ID，来自 list_my_videos）")
        cache = self._load()
        texts = cache.get("texts") or {}
        cached = texts.get(vid)
        if cached and cached.get("text") and not cached.get("transient"):
            return {"video_id": vid, "transcript": cached["text"], "source": "cache"}
        try:
            text = self.cli.video_text(vid)
        except CliError as e:
            if e.mentions(OWN_ONLY_MARK):
                raise ToolError("video text 目前只能查自己的作品，别人的作品拿不到文稿。")
            if e.mentions(NOT_AVAILABLE):
                return {"video_id": vid, "transcript": None, "note": "这条作品没有生成文稿"}
            if e.mentions("AUTH_REQUIRED"):
                raise ToolError("需要登录：运行 `douyin-open-cli auth login` 用抖音 App 扫码。")
            raise ToolError(str(e))
        if text:
            texts[vid] = {"text": text, "note": None}
            cache["texts"] = texts
            self._save(cache)
        return {"video_id": vid, "transcript": text, "note": None if text else "这条作品没有生成文稿"}

    def tool_refresh_my_library(self, args: dict) -> Any:
        limit = _limit(args, 50, cap=300)
        works, texts = self.ensure_library(limit, force=True)
        with_text = sum(1 for w in works[:limit] if (texts.get(w["id"]) or {}).get("text"))
        return {"videos": len(works), "transcripts_cached": with_text,
                "note": f"已同步 {len(works)} 条作品，其中 {with_text} 条有文稿。search_my_transcripts 现在只读本地缓存。"}

    def tool_search_my_transcripts(self, args: dict) -> Any:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("需要 query（要搜的关键词）")
        limit = _limit(args, 20, cap=100)
        works, texts = self.ensure_library(max(limit, 30))
        terms = query.split()
        results = []
        for w in works:
            tx = (texts.get(w["id"]) or {}).get("text") or ""
            hay = " ".join(filter(None, [w["title"], w["desc"], tx]))
            low = hay.lower()
            score = sum(low.count(t.lower()) for t in terms)
            if query.lower() in low:
                score += 5
            if score == 0:
                continue
            results.append({
                "id": w["id"], "title": w["title"], "url": w["url"], "created": w["created"],
                "has_transcript": bool(tx), "score": score,
                "snippet": snippet(tx or w["desc"] or w["title"], terms or [query]),
            })
        results.sort(key=lambda r: -r["score"])
        return {"query": query, "matches": len(results), "results": results[:limit]}

    # ---- 收藏夹第二大脑: dy_brain's local cache, no network ----------------

    def _brain(self) -> tuple[dict, list[dict], dict]:
        """Read the store afresh on every call, so a sync made while the server runs shows up."""
        store = dy_brain.Store(self.brain_dir)
        try:
            items, st = store.items(), store.state()
        except (OSError, ValueError, KeyError) as e:
            raise ToolError(f"读不了收藏缓存（{self.brain_dir}）：{e}。如果 dy_brain sync 正在跑，等它结束再试。")
        cache = {"last_sync": st.get("last_sync"), "videos": len(items),
                 "levels": {label: sum(dy_brain.text_level(it) == k for it in items)
                            for k, label in dy_brain.LEVEL_LABEL.items()},
                 "note": BRAIN_NOTE}
        return cache, items, st

    def _brain_empty(self) -> dict:
        return {"count": 0, "note": f"收藏缓存是空的（{self.brain_dir}）。先在终端运行 `{BRAIN_SYNC}` 把抖音收藏同步到本地"
                                    "（需要 huashu-chrome 扩展，以及已登录抖音网页版的 Chrome），之后这几个工具就能离线回答。"}

    def tool_search_saved_videos(self, args: dict) -> Any:
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("需要 query（要找的内容，比如「找实习」）")
        limit = _limit(args, 8, cap=30)
        cache, items, _ = self._brain()
        if not items:
            return self._brain_empty()
        by_id = {it["id"]: it for it in items}
        hits = dy_brain.search(items, query, len(items))
        results = [{**h, "text_level_label": dy_brain.LEVEL_LABEL[h["text_level"]], "summary": gist(by_id[h["id"]])}
                   for h in hits[:limit]]
        out = {"query": query, "matches": len(hits), "results": results, "cache": cache}
        if not hits:
            out["hint"] = "没搜到。换个说法或更短的词再试；「只有标题和简介」的收藏只能按标题、话题、作者搜到，也可以用 list_saved_videos 翻。"
        return out

    def tool_get_saved_video(self, args: dict) -> Any:
        raw = str(args.get("id") or "").strip()
        if not raw:
            raise ToolError("需要 id（来自 search_saved_videos / list_saved_videos，或抖音视频链接）")
        vid = video_id(raw)
        if not vid:
            raise ToolError(f"认不出视频 ID：{raw}。给数字 ID 或 www.douyin.com/video/<id> 链接；"
                            "v.douyin.com 短链接离线解析不了，先用 search_saved_videos 按标题找。")
        cache, items, _ = self._brain()
        if not items:
            return self._brain_empty()
        it = next((x for x in items if x["id"] == vid), None)
        if not it:
            raise ToolError(f"收藏缓存里没有 {vid}：可能不是我收藏的视频，或是上次 sync（{cache['last_sync'] or '从未'}）之后才收藏的。"
                            f"用 search_saved_videos 按标题找，或先运行 `{BRAIN_SYNC}`。")
        level = dy_brain.text_level(it)
        out = {"id": vid, "title": it["title"], "author": it["author"]["nickname"], "url": it["url"],
               "text_level": level, "text_level_label": dy_brain.LEVEL_LABEL[level],
               "markdown": dy_brain.note_md(it), "last_sync": cache["last_sync"]}
        if level == "caption":
            out["warning"] = "这条只有标题和简介，抖音没给 AI 摘要和章节，缓存里没有视频内容；具体讲了什么只能打开原视频看。"
        return out

    def tool_list_saved_videos(self, args: dict) -> Any:
        limit = _limit(args, 20)
        tag = str(args.get("tag") or "").strip().lower()
        author = str(args.get("author") or "").strip().lower()
        level = str(args.get("level") or "").strip()
        if level:
            level = LEVEL_CODE.get(level.lower()) or LEVEL_CODE.get(level)
            if not level:
                raise ToolError("level 只能是 smartdoc（智能文稿）、chapters（AI 摘要和章节）或 caption（只有标题和简介）")
        cache, items, st = self._brain()
        if not items:
            return self._brain_empty()
        order = {vid: i for i, vid in enumerate(st.get("order") or [], 1)}
        rows = []
        for it in items:
            tags = saved_tags(it)
            lv = dy_brain.text_level(it)
            if tag and not any(tag in t.lower() for t in tags):
                continue
            if author and author not in ((it.get("author") or {}).get("nickname") or "").lower():
                continue
            if level and lv != level:
                continue
            rows.append({"id": it["id"], "title": it["title"], "author": it["author"]["nickname"],
                         "duration": dy_brain.clock(it["duration"]) if it.get("duration") else "图文",
                         "saved_order": order.get(it["id"]), "text_level": lv, "tags": tags})
        return {"matches": len(rows), "count": min(len(rows), limit), "videos": rows[:limit], "cache": cache}

    TOOLS = {
        "list_my_videos": (tool_list_my_videos, "列出我自己的抖音作品，含点赞/评论/分享/收藏四项互动数据（没有播放和完播，接口不提供）。",
                           {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200,
                            "default": 20, "description": "最多返回多少条"}}}),
        "list_favorites": (tool_list_favorites, "列出我收藏的作品（标题、作者、链接、互动数据）。拿不到别人作品的文稿。",
                           {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200,
                            "default": 20, "description": "最多返回多少条"}}}),
        "get_my_transcript": (tool_get_my_transcript, "获取我自己某条作品的口播文稿（high_quality_text）。只能查自己的作品。",
                              {"type": "object", "properties": {"video_id": {"type": "string",
                               "description": "作品 ID，来自 list_my_videos"}}, "required": ["video_id"]}),
        "search_my_transcripts": (tool_search_my_transcripts,
                                  "在我自己作品的文稿、标题、简介里做关键词搜索，回答「我哪期讲过 X」。首次调用会把文稿同步到本地缓存。",
                                  {"type": "object", "properties": {"query": {"type": "string", "description": "关键词，空格分隔多个词"},
                                   "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}},
                                   "required": ["query"]}),
        "refresh_my_library": (tool_refresh_my_library, "把我的作品列表和文稿重新拉取并写入本地缓存，供 search_my_transcripts 使用。",
                               {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 300,
                                "default": 50, "description": "同步最近多少条作品"}}}),
        "search_saved_videos": (tool_search_saved_videos,
                                "在我抖音收藏视频的本地缓存里搜，回答「我收藏的那个讲 X 的视频」。搜标题、话题标签、作者、抖音 AI 摘要、"
                                "章节和要点、智能文稿、简介；中文不加空格也能搜。返回候选、命中片段和摘要开头，要细节再用 get_saved_video 打开。"
                                "注意：文字是抖音 AI 生成的摘要和章节，不是逐字稿；约一半收藏只有标题和简介，搜不到视频里讲的内容。"
                                f"只读本地文件，不联网；数据截至上次 `{BRAIN_SYNC}`（结果里的 cache.last_sync）。",
                                {"type": "object", "properties": {
                                    "query": {"type": "string", "description": "要找的内容，中文可以不加空格；多个词用空格分开"},
                                    "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 8,
                                              "description": "最多返回多少条"}},
                                 "required": ["query"]}),
        "get_saved_video": (tool_get_saved_video,
                            "打开一条收藏视频的完整笔记（Markdown）：抖音 AI 摘要、带时间戳的章节和要点、智能文稿（少数视频才有）、"
                            "高赞评论（同步时取了才有）、原视频链接。用来回答「那个视频具体讲了哪几步」。内容是 AI 摘要不是逐字稿，"
                            "引用原话前提醒用户回原视频核对；只有标题和简介的条目没有内容可读。只读本地缓存，不联网。",
                            {"type": "object", "properties": {"id": {"type": "string",
                             "description": "视频 ID（search_saved_videos / list_saved_videos 返回的 id），也可以直接给抖音视频链接"}},
                             "required": ["id"]}),
        "list_saved_videos": (tool_list_saved_videos,
                              "按收藏时间倒序（最近收藏的在前）列出本地缓存里的收藏视频，每条一行：id、标题、作者、时长、收藏顺序"
                              "（1 = 最近收藏）、文字层级、标签；可按标签、作者、文字层级筛选。文字层级：smartdoc 有智能文稿，"
                              "chapters 有 AI 摘要和章节（都是抖音 AI 生成，不是逐字稿），caption 只有标题和简介（约一半）。"
                              f"只读本地缓存，不联网；数据截至上次 `{BRAIN_SYNC}`（结果里的 cache.last_sync）。",
                              {"type": "object", "properties": {
                                  "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20,
                                            "description": "最多返回多少条"},
                                  "tag": {"type": "string", "description": "只看话题标签或分类标签包含这个词的，比如「实习」"},
                                  "author": {"type": "string", "description": "只看作者昵称包含这个词的"},
                                  "level": {"type": "string", "enum": ["smartdoc", "chapters", "caption"],
                                            "description": "只看这一种文字层级"}}}),
    }

    def tool_specs(self) -> list[dict]:
        return [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in self.TOOLS.items()]

    def call_tool(self, name: str, args: dict) -> str:
        entry = self.TOOLS.get(name)
        if not entry:
            raise ToolError(f"未知工具：{name}")
        fn = entry[0]
        try:
            result = fn(self, args if isinstance(args, dict) else {})
        except ToolError:
            raise
        except FileNotFoundError:
            raise ToolError("找不到 douyin-open-cli，请先安装（见仓库 README），或用 --cli 指定路径。")
        except CliError as e:
            if e.mentions("AUTH_REQUIRED"):
                raise ToolError("需要登录：运行 `douyin-open-cli auth login` 用抖音 App 扫码。")
            raise ToolError(f"调用失败：{e}")
        return json.dumps(result, ensure_ascii=False, indent=2)

    # ---- JSON-RPC -------------------------------------------------------

    def handle(self, msg: Any) -> dict | None:
        if not isinstance(msg, dict):
            return _err(None, -32600, "invalid request")
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if not isinstance(method, str):
            return None  # a response or junk; nothing to do
        if method == "initialize":
            return _ok(mid, {
                "protocolVersion": params.get("protocolVersion") or PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            })
        if method == "ping":
            return _ok(mid, {})
        if method == "tools/list":
            return _ok(mid, {"tools": self.tool_specs()})
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                text = self.call_tool(name, args)
                return _ok(mid, {"content": [{"type": "text", "text": text}], "isError": False})
            except ToolError as e:
                return _ok(mid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        if mid is None:
            return None  # an unknown notification (notifications/initialized, .../cancelled, ...)
        return _err(mid, -32601, f"method not found: {method}")

    def serve(self, stdin, stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                _write(stdout, _err(None, -32700, "parse error"))
                continue
            batch = msg if isinstance(msg, list) else [msg]
            for one in batch:
                resp = self.handle(one)
                if resp is not None:
                    _write(stdout, resp)


# ---------------------------------------------------------------- helpers

def _limit(args: dict, default: int, cap: int = 200) -> int:
    try:
        n = int(args.get("limit", default))
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, cap))


def _ok(mid: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _write(stdout, obj: dict) -> None:
    stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抖音「我的数据」MCP server（douyin-open-cli 的三个只读能力 + dy_brain 收藏缓存）")
    ap.add_argument("--cli", nargs="+", default=None, help="CLI 命令（默认自动查找 douyin-open-cli）")
    ap.add_argument("--state-dir", type=Path, default=None, help="缓存目录（默认 out/mcp）")
    ap.add_argument("--sleep", type=float, default=None, help="两次调用的最小间隔秒数（默认读 DY_MCP_SLEEP 或 0.5）")
    ap.add_argument("--brain-dir", type=Path, default=None, help="dy_brain 收藏缓存目录（默认 out/brain，或 DY_BRAIN_DIR）")
    a = ap.parse_args(argv)

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sleep = a.sleep if a.sleep is not None else float(os.environ.get("DY_MCP_SLEEP", "0.5"))
    state = a.state_dir or (Path(os.environ.get("DY_MCP_STATE") or "out/mcp"))
    server = DyMcpServer(DouyinCli(a.cli or default_cli(), sleep=sleep), state, a.brain_dir)
    print(f"douyin-mine MCP server up ({len(server.TOOLS)} tools), state={state}, brain={server.brain_dir}",
          file=sys.stderr, flush=True)
    try:
        server.serve(sys.stdin, sys.stdout)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
