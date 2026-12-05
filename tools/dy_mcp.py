#!/usr/bin/env python3
"""dy_mcp: a Model Context Protocol server over the three live douyin-open-cli reads.

After the 2026-12-05 rollback the public CLI only reads data that is yours and read-only:
`video list`, `video text` (own works), `user favorites`. This server wraps exactly those
and nothing else, so an Agent (Claude Code, Codex, ...) can ask questions about your own
works and transcripts without you shelling out to the CLI by hand. It never calls a write
command and never touches other people's data — there is no such capability to reach.

Tools:
  list_my_videos          my works with the four interaction counts
  list_favorites          works I saved (title, author, link, counts)
  get_my_transcript       high_quality_text for one of my own works
  search_my_transcripts   keyword search across my works' transcripts, titles and captions
  refresh_my_library      re-pull works + transcripts into the local cache

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (the MCP stdio transport); stdout
carries protocol messages only, everything else goes to stderr. Standard library only;
the CLI wrapper, pagination and transcript cache are reused from dy_digest.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dy_digest import (  # noqa: E402
    CliError, DouyinCli, OWN_ONLY_MARK, collect, default_cli, headline, ratio,
)

PROTOCOL = "2025-06-18"          # echoed back to whatever the client asks for
SERVER_NAME = "douyin-mine"
SERVER_VERSION = "0.1.0"
WORKS_TTL = 6 * 3600             # re-pull the works list after this many seconds
NOT_AVAILABLE = "item_id not available"  # 28001007: own work with no generated transcript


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


# ---------------------------------------------------------------- server

class DyMcpServer:
    def __init__(self, cli: DouyinCli, state_dir: Path):
        self.cli = cli
        self.state = state_dir
        self.lib = state_dir / "library.json"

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
    ap = argparse.ArgumentParser(description="抖音「我的数据」MCP server（基于 douyin-open-cli 的三个只读能力）")
    ap.add_argument("--cli", nargs="+", default=None, help="CLI 命令（默认自动查找 douyin-open-cli）")
    ap.add_argument("--state-dir", type=Path, default=None, help="缓存目录（默认 out/mcp）")
    ap.add_argument("--sleep", type=float, default=None, help="两次调用的最小间隔秒数（默认读 DY_MCP_SLEEP 或 0.5）")
    a = ap.parse_args(argv)

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sleep = a.sleep if a.sleep is not None else float(os.environ.get("DY_MCP_SLEEP", "0.5"))
    state = a.state_dir or (Path(os.environ.get("DY_MCP_STATE") or "out/mcp"))
    server = DyMcpServer(DouyinCli(a.cli or default_cli(), sleep=sleep), state)
    print(f"douyin-mine MCP server up ({len(server.TOOLS)} tools), state={state}", file=sys.stderr, flush=True)
    try:
        server.serve(sys.stdin, sys.stdout)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
