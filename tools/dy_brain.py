#!/usr/bin/env python3
"""dy_brain: 收藏夹第二大脑. Turn the videos I saved on Douyin into notes I can search.

What the official CLI took away on 2026-12-05 is the text of other people's videos: `video text`
now answers only for my own works. The web still ships, inside the ordinary video-detail
response, an AI summary plus timestamped chapters for about 70% of videos (nearly every one over
a minute), and an AI "smart doc" for about 10%. This tool collects that for everything I saved:

1. sync: reads my collection list (and optionally my likes) on www.douyin.com through
   huashu-chrome, then one detail request per NEW video (plus one smart-doc request where the
   video has one, and optionally a page of top comments). Everything is cached forever in
   out/brain/items/<id>.json; later syncs only fetch what is new. Each run is capped at
   --max-requests (default 100) and simply continues next time.
2. build: one Markdown note per video (out/brain/notes/, opens in Obsidian) and a single-file
   searchable library page (out/brain/library.html).
3. search / show: from the command line; dy_mcp exposes the same search to Claude Code.

Read-only: list and detail GETs (the collection list is a form POST that only reads), sent from
inside the page so the site's own signer is used. No search requests, no likes, no comments
posted. Videos are never downloaded; covers are saved as small thumbnails for the library page.
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dy_chrome import Blocked, BrowserError, Chrome, Www, clean_title  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASE = "device_platform=webapp&aid=6383&channel=channel_pc_web"
LIST_COLLECTION = f"/aweme/v1/web/aweme/listcollection/?{BASE}&publish_video_strategy_type=2"
LIST_LIKES = (f"/aweme/v1/web/aweme/favorite/?{BASE}&sec_user_id={{sec_uid}}&max_cursor={{cursor}}"
              "&min_cursor=0&count=18&publish_video_strategy_type=2")
DETAIL = f"/aweme/v1/web/aweme/detail/?{BASE}&aweme_id={{id}}"
SMARTDOC = (f"/aweme/v1/web/solution/anchor/deepcontent/?{BASE}&item_id={{id}}"
            "&highlight_scene_name=pc_video_smartdoc&use_highlight=1&highlight_version={v}")
COMMENTS = f"/aweme/v1/web/comment/list/?{BASE}&aweme_id={{id}}&cursor=0&count=20&item_type=0"
TAB_LABEL = "dy_brain"
MAX_REQUESTS = 100
SCHEMA = 1

# The list pages are ~1 MB each; only the ids and order are needed from them.
LIST_PICK = """j => ({status_code: j.status_code, has_more: j.has_more, cursor: j.cursor, max_cursor: j.max_cursor,
  sec_uid: j.sec_uid, invalid: j.invalid_item_count || 0,
  items: (j.aweme_list || []).map(a => ({id: a.aweme_id, type: a.aweme_type, desc: a.desc || ''}))})"""


def default_dir() -> Path:
    return Path(os.environ.get("DY_BRAIN_DIR") or ROOT / "out" / "brain")


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ----------------------------------------------------------------- normalizing --

def _json_field(v: Any) -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip().startswith("{"):
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return {}


def _chapters(rows: list[dict] | None) -> list[dict]:
    out = []
    for c in rows or []:
        points = [{"title": (p.get("desc") or "").lstrip("・· ").strip(), "detail": (p.get("detail") or "").strip()}
                  for p in c.get("points") or [] if p.get("desc") or p.get("detail")]
        out.append({"t": round((c.get("timestamp") or 0) / 1000, 1), "title": (c.get("desc") or "").strip(),
                    "detail": (c.get("detail") or "").strip(), "points": points})
    return out


def normalize(a: dict) -> dict:
    """One aweme_detail → the record the cache, notes, page and MCP tools all read."""
    stats = a.get("statistics") or {}
    author = a.get("author") or {}
    chapters, chapter_source = _chapters(a.get("chapter_list")), "chapters"
    summary = (a.get("chapter_abstract") or "").strip()
    rec = a.get("recommend_chapter_info") or {}
    if not chapters and rec.get("recommend_chapter_list"):
        chapters, chapter_source = _chapters(rec["recommend_chapter_list"]), "recommended"
    summary = summary or (rec.get("chapter_abstract") or "").strip()
    seo = _json_field(a.get("douyin_pc_video_extra_seo"))
    video = a.get("video") or {}
    cover = ((video.get("cover") or {}).get("url_list") or [None])[0] or \
        ((video.get("origin_cover") or {}).get("url_list") or [None])[0]
    images = a.get("images") or []
    if not cover and images:
        cover = ((images[0] or {}).get("url_list") or [None])[0]
    desc = (a.get("desc") or "").strip()
    ts = a.get("create_time")
    return {
        "schema": SCHEMA,
        "id": str(a.get("aweme_id")),
        "url": f"https://www.douyin.com/{'note' if images or a.get('aweme_type') == 68 else 'video'}/{a.get('aweme_id')}",
        "kind": "note" if images or a.get("aweme_type") == 68 else "video",
        "title": (a.get("item_title") or "").strip() or clean_title(desc) or desc[:40],
        "desc": desc,
        "hashtags": [t.get("hashtag_name") for t in a.get("text_extra") or [] if t.get("hashtag_name")],
        "tags": [t.get("tag_name") for t in sorted(a.get("video_tag") or [], key=lambda t: t.get("level") or 0)
                 if t.get("tag_name")],
        "author": {"nickname": author.get("nickname") or "", "sec_uid": author.get("sec_uid") or "",
                   "followers": author.get("follower_count")},
        "created": dt.datetime.fromtimestamp(int(ts)).isoformat(timespec="minutes") if ts else None,
        "duration": round((a.get("duration") or video.get("duration") or 0) / 1000, 1),
        "stats": {"digg": stats.get("digg_count") or 0, "comment": stats.get("comment_count") or 0,
                  "collect": stats.get("collect_count") or 0, "share": stats.get("share_count") or 0},
        "cover_url": cover,
        "summary": summary,
        "chapters": chapters,
        "chapter_source": chapter_source if chapters else "",
        "smartdoc_version": int(seo.get("ai_smartdoc") or 0),
        "smartdoc": "",
        "smartdoc_score": None,
        "comments": [],
    }


def parse_smartdoc(d: dict) -> tuple[str, float | None]:
    """deepcontent → (markdown, score). highlight_content.record and its .result are JSON strings."""
    rec = _json_field((d.get("highlight_content") or {}).get("record"))
    res = _json_field(rec.get("result"))
    return (res.get("data") or "").strip(), res.get("score")


def text_level(it: dict) -> str:
    """How much of the video's content the record actually carries."""
    if it.get("smartdoc"):
        return "smartdoc"
    if it.get("chapters") or it.get("summary"):
        return "chapters"
    return "caption"


LEVEL_LABEL = {"smartdoc": "智能文稿", "chapters": "AI 摘要和章节", "caption": "只有标题和简介"}


# ----------------------------------------------------------------------- store --

class Store:
    """out/brain/items/<id>.json, one file per video, plus state.json (list order, last sync)."""

    def __init__(self, root: Path):
        self.root = root
        self.items_dir = root / "items"
        self.covers_dir = root / "covers"

    def path(self, vid: str) -> Path:
        return self.items_dir / f"{vid}.json"

    def has(self, vid: str) -> bool:
        return self.path(vid).exists()

    def get(self, vid: str) -> dict | None:
        p = self.path(vid)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def put(self, it: dict) -> None:
        self.items_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path(it["id"]).with_suffix(".tmp")
        tmp.write_text(json.dumps(it, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path(it["id"]))

    def state(self) -> dict:
        p = self.root / "state.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def save_state(self, st: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")

    def items(self) -> list[dict]:
        """All cached records, in my saving order (newest saved first), unlisted ones last."""
        if not self.items_dir.exists():
            return []
        recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.items_dir.glob("*.json"))]
        order = {vid: i for i, vid in enumerate(self.state().get("order") or [])}
        return sorted(recs, key=lambda r: (order.get(r["id"], len(order)), r.get("first_seen") or ""))


# ------------------------------------------------------------------------ sync --

class Budget:
    def __init__(self, limit: int):
        self.limit, self.used = limit, 0

    def take(self, n: int = 1) -> bool:
        if self.used + n > self.limit:
            return False
        self.used += n
        return True


def list_saved(www: Www, budget: Budget, known: set[str], source: str, full: bool,
               sec_uid: str | None = None, resume: dict | None = None) -> tuple[list[dict], dict]:
    """Walk a list newest-first, collecting ids.

    The first walk of a list goes to the end (or until the budget runs out). Later walks stop at the
    first page where every id is already cached, unless an earlier walk ran out of budget before the
    end: then they jump to where it stopped (`resume["tail"]`) and carry on from there. The returned
    info["complete"] / info["tail"] are what the next run gets back as `resume`. --full walks it all.
    """
    resume = resume or {}
    fresh = not resume
    info = {"pages": 0, "invalid": 0, "complete": bool(resume.get("complete")), "tail": resume.get("tail"),
            "sec_uid": sec_uid}
    out, cursor, jumped = [], 0, False
    while budget.take():
        if source == "collection":
            d = www.post_form(LIST_COLLECTION, {"count": 20, "cursor": cursor}, pick=LIST_PICK)
        else:
            d = www.get(LIST_LIKES.format(sec_uid=info["sec_uid"], cursor=cursor), pick=LIST_PICK)
        if d.get("status_code") not in (0, None):
            raise BrowserError(f"{source} 列表返回 status_code={d.get('status_code')}，在 Chrome 里确认 www.douyin.com 已登录")
        info["pages"] += 1
        info["invalid"] = max(info["invalid"], d.get("invalid") or 0)
        info["sec_uid"] = info["sec_uid"] or d.get("sec_uid")
        page = [x for x in d.get("items") or [] if x.get("id")]
        out += page
        nxt = d.get("cursor") if source == "collection" else d.get("max_cursor")
        if not d.get("has_more") or not page or not nxt or nxt == cursor:
            info.update(complete=True, tail=None)
            break
        if fresh or jumped:  # walking ground no earlier run has covered: remember how far we got
            info["tail"] = nxt
        if not full and not fresh and all(x["id"] in known for x in page):
            if info["complete"] or jumped or not info["tail"]:
                break
            cursor, jumped = info["tail"], True
            continue
        cursor = nxt
    return out, info


def fetch_item(www: Www, budget: Budget, vid: str, comments: int) -> dict | None:
    if not budget.take():
        return None
    d = www.get(DETAIL.format(id=vid))
    a = d.get("aweme_detail")
    if not a:
        return {"id": vid, "missing": True, "filter": d.get("filter_detail"), "status_code": d.get("status_code")}
    it = normalize(a)
    if it["smartdoc_version"] and budget.take():
        it["smartdoc"], it["smartdoc_score"] = parse_smartdoc(
            www.get(SMARTDOC.format(id=vid, v=it["smartdoc_version"])))
    if comments and it["stats"]["comment"] and budget.take():
        c = www.get(COMMENTS.format(id=vid))
        it["comments"] = sorted(({"text": x.get("text") or "", "digg": x.get("digg_count") or 0}
                                 for x in c.get("comments") or [] if x.get("text")),
                                key=lambda x: -x["digg"])[:comments]
    return it


def save_cover(store: Store, it: dict, opener: Callable[..., Any] = urllib.request.urlopen) -> None:
    """Covers come from a signed CDN URL that expires; keep a small local copy for the page."""
    if not it.get("cover_url") or (store.covers_dir / f"{it['id']}.jpg").exists():
        return
    req = urllib.request.Request(it["cover_url"], headers={"Referer": "https://www.douyin.com/",
                                                           "User-Agent": "Mozilla/5.0"})
    try:
        with opener(req, timeout=20) as r:
            data = r.read()
    except Exception:  # noqa: BLE001 - a missing thumbnail is not worth failing a sync
        return
    if len(data) > 1000:
        store.covers_dir.mkdir(parents=True, exist_ok=True)
        (store.covers_dir / f"{it['id']}.jpg").write_bytes(data)


def open_www() -> Www:
    return Www(Chrome(), label=TAB_LABEL)


def sync(store: Store, open_page: Callable[[], Any] = open_www, sources: Iterable[str] = ("collection",),
         max_requests: int = MAX_REQUESTS, comments: int = 0, full: bool = False, covers: bool = True,
         log: Callable[[str], None] = print, opener: Callable[..., Any] = urllib.request.urlopen) -> dict:
    """`open_page()` returns a context manager with get / post_form / requests (a `Www` in real use)."""
    budget = Budget(max_requests)
    st = store.state()
    known = {p.stem for p in store.items_dir.glob("*.json")} if store.items_dir.exists() else set()
    report = {"new": 0, "missing": 0, "pending": 0, "requests": 0, "sources": {}}
    t0 = time.monotonic()
    lists = st.setdefault("lists", {})
    with open_page() as www:
        listed: list[tuple[str, str]] = []
        sec_uid = st.get("sec_uid")
        for src in sources:
            if src == "likes" and not sec_uid:
                # the collection answer carries my sec_uid; one page is enough to learn it
                _, info = list_saved(www, Budget(1), known, "collection", False)
                budget.used += 1
                sec_uid = info["sec_uid"]
            rows, info = list_saved(www, budget, known | {v for v, _ in listed}, src, full, sec_uid,
                                    resume=lists.get(src))
            sec_uid = sec_uid or info["sec_uid"]
            lists[src] = {"complete": info["complete"], "tail": info["tail"]}
            report["sources"][src] = {"listed": len(rows), **info}
            listed += [(r["id"], src) for r in rows]
            log(f"{src}: 列出 {len(rows)} 条（{info['pages']} 页{'，已到底' if info['complete'] else ''}）")

        # merge list order: newly listed ids first, then the order we knew before
        order = list(dict.fromkeys([v for v, _ in listed] + (st.get("order") or [])))
        st.update(order=order, sec_uid=sec_uid)
        src_of = {}
        for v, s in listed:
            src_of.setdefault(v, set()).add(s)

        todo = [v for v in order if v not in known and v not in (st.get("missing") or [])]
        missing = set(st.get("missing") or [])
        for i, vid in enumerate(todo):
            it = fetch_item(www, budget, vid, comments)
            if it is None:
                report["pending"] = len(todo) - i
                break
            if it.get("missing"):
                missing.add(vid)
                report["missing"] += 1
                continue
            it.update(first_seen=now_iso(), synced_at=now_iso(), sources=sorted(src_of.get(vid, {"collection"})))
            store.put(it)
            report["new"] += 1
            if covers:
                save_cover(store, it, opener)
            log(f"  [{report['new']}/{len(todo)}] {LEVEL_LABEL[text_level(it)]:<10} {it['title'][:36]}")
        report["requests"] = www.requests
        report["lists_done"] = all(lists[s]["complete"] for s in sources)
    for vid, srcs in src_of.items():  # a video I both liked and saved carries both sources
        old = store.get(vid)
        if old and not set(srcs) <= set(old.get("sources") or []):
            old["sources"] = sorted(set(old.get("sources") or []) | srcs)
            store.put(old)
    st.update(missing=sorted(missing), last_sync=now_iso())
    store.save_state(st)
    report["seconds"] = round(time.monotonic() - t0, 1)
    return report


# ---------------------------------------------------------------------- search --

FIELD_WEIGHTS = (("title", 6.0), ("hashtags", 4.0), ("tags", 3.0), ("author", 3.0), ("summary", 3.0),
                 ("chapters", 2.0), ("smartdoc", 1.0), ("desc", 1.0), ("comments", 0.5))


def fields_of(it: dict) -> dict[str, str]:
    chap = "\n".join(" ".join([c["title"], c["detail"]] + [p["title"] + " " + p["detail"] for p in c["points"]])
                     for c in it.get("chapters") or [])
    return {
        "title": it.get("title") or "", "hashtags": " ".join(it.get("hashtags") or []),
        "tags": " ".join(it.get("tags") or []), "author": (it.get("author") or {}).get("nickname") or "",
        "summary": it.get("summary") or "", "chapters": chap, "smartdoc": it.get("smartdoc") or "",
        "desc": it.get("desc") or "", "comments": "\n".join(c["text"] for c in it.get("comments") or []),
    }


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _snippet(text: str, term: str, width: int = 60) -> str:
    i = text.lower().find(term.lower())
    if i < 0:
        return ""
    a, b = max(0, i - width // 2), min(len(text), i + len(term) + width // 2)
    return ("…" if a else "") + text[a:b].replace("\n", " ") + ("…" if b < len(text) else "")


def search(items: list[dict], query: str, limit: int = 10) -> list[dict]:
    """Substring hits on each term, weighted by field. With no literal hit, a field that holds at
    least half of the query's character bigrams still counts, so 作息时间调整 finds 调整作息时间的方法."""
    terms = [t for t in re.split(r"\s+", query.strip()) if t]
    if not terms:
        return []
    qgrams = _bigrams(query)
    hits = []
    for it in items:
        f = fields_of(it)
        score, where, snippet = 0.0, [], ""
        for name, w in FIELD_WEIGHTS:
            text = f[name].lower()
            n = sum(text.count(t.lower()) for t in terms)
            if n:
                score += w * (1 + min(n, 5) / 5)
                where.append(name)
                snippet = snippet or next((s for t in terms if (s := _snippet(f[name], t))), "")
        if not score and len(qgrams) > 1:
            # no literal hit: accept a field holding at least half of the query's character bigrams
            ratios = [(len(qgrams & _bigrams(f[n])) / len(qgrams), w, n) for n, w in FIELD_WEIGHTS if f[n]]
            ok = [(r * w / 2, n) for r, w, n in ratios if r >= 0.5]
            if ok:
                score, best = max(ok)
                where = [best]
        if score:
            hits.append({"score": round(score, 2), "id": it["id"], "title": it["title"], "author": it["author"]["nickname"],
                         "url": it["url"], "matched": where, "snippet": snippet or (it.get("summary") or "")[:80],
                         "text_level": text_level(it)})
    return sorted(hits, key=lambda h: -h["score"])[:limit]


# ----------------------------------------------------------------------- notes --

def clock(t: float) -> str:
    s = int(round(t))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _yaml(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


def note_md(it: dict) -> str:
    st = it["stats"]
    lines = ["---", f"id: {_yaml(it['id'])}", f"title: {_yaml(it['title'])}", f"author: {_yaml(it['author']['nickname'])}",
             f"url: {it['url']}", f"created: {it['created'] or ''}", f"duration: {it['duration']}",
             f"tags: {_yaml(it['hashtags'] + [t for t in it['tags'] if t not in it['hashtags']])}",
             f"text_level: {text_level(it)}", f"saved_seen: {it.get('first_seen') or ''}", "---", "",
             f"# {it['title']}", "",
             f"{it['author']['nickname']} · {clock(it['duration']) if it['duration'] else '图文'} · "
             f"赞 {st['digg']:,} · 藏 {st['collect']:,} · 评 {st['comment']:,} · [打开原视频]({it['url']})", ""]
    if it["desc"] and it["desc"] != it["title"]:
        lines += [f"> {it['desc']}", ""]
    if it["summary"]:
        lines += ["## 摘要", "", it["summary"], ""]
    if it["chapters"]:
        lines += ["## 章节" + ("（AI 推荐）" if it["chapter_source"] == "recommended" else ""), ""]
        for c in it["chapters"]:
            lines.append(f"- **{clock(c['t'])}** {c['title']}" + (f"：{c['detail']}" if c["detail"] else ""))
            for p in c["points"]:
                lines.append(f"  - {p['title']}")
                lines += [f"    {x.strip()}" for x in p["detail"].splitlines() if x.strip()]
        lines.append("")
    if it["smartdoc"]:
        lines += ["## 智能文稿", "", it["smartdoc"], ""]
    if it["comments"]:
        lines += ["## 高赞评论", ""] + [f"- （{c['digg']:,} 赞）{c['text']}" for c in it["comments"]] + [""]
    lines += ["---", "", "_摘要、章节、智能文稿由抖音的 AI 生成，不是逐字稿；引用前请回原视频核对。_", ""]
    return "\n".join(lines)


def _slug(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|#\s]+', "-", s).strip("-")[:40] or "untitled"


def build(store: Store, log: Callable[[str], None] = print) -> dict:
    items = store.items()
    notes = store.root / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    for old in notes.glob("*.md"):
        old.unlink()
    for it in items:
        (notes / f"{_slug(it['title'])}-{it['id']}.md").write_text(note_md(it), encoding="utf-8")
    page = None
    try:
        import dy_brain_page
    except ModuleNotFoundError as e:  # only a missing page module is optional; its own bugs should surface
        if e.name != "dy_brain_page":
            raise
        dy_brain_page = None
    if dy_brain_page:
        page = store.root / "library.html"
        page.write_text(dy_brain_page.render(items, store.root, store.state()), encoding="utf-8")
    levels = {k: sum(text_level(it) == k for it in items) for k in LEVEL_LABEL}
    log(f"{len(items)} 条 → {notes}" + (f"，{page}" if page else ""))
    log("  " + "，".join(f"{LEVEL_LABEL[k]} {v}" for k, v in levels.items()))
    return {"items": len(items), "levels": levels, "notes": str(notes), "page": str(page) if page else None}


# ------------------------------------------------------------------------- cli --

def show(it: dict) -> str:
    return note_md(it)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="收藏夹第二大脑：把我在抖音收藏的视频变成能检索的笔记（经 huashu-chrome 读网页版）")
    ap.add_argument("--dir", default=str(default_dir()), help="数据目录（默认 out/brain，或 DY_BRAIN_DIR）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="同步收藏（增量），之后自动 build")
    s.add_argument("--likes", action="store_true", help="把「喜欢」也收进来")
    s.add_argument("--max-requests", type=int, default=MAX_REQUESTS, help=f"这次最多发多少请求（默认 {MAX_REQUESTS}，没同步完下次接着来）")
    s.add_argument("--comments", type=int, default=0, help="每条再取前 N 条高赞评论（多一次请求，默认不取）")
    s.add_argument("--full", action="store_true", help="把列表翻到底（默认遇到一整页都已同步过就停）")
    s.add_argument("--no-covers", action="store_true", help="不保存封面缩略图")
    sub.add_parser("build", help="从缓存重新生成笔记和 library.html，不联网")
    q = sub.add_parser("search", help="在收藏里搜")
    q.add_argument("query")
    q.add_argument("-n", type=int, default=10)
    w = sub.add_parser("show", help="看一条收藏的笔记")
    w.add_argument("id")
    args = ap.parse_args(argv)
    store = Store(Path(args.dir))
    try:
        if args.cmd == "sync":
            r = sync(store, open_www, ("collection", "likes") if args.likes else ("collection",), args.max_requests,
                     args.comments, args.full, not args.no_covers)
            print(f"新增 {r['new']} 条，{r['requests']} 次请求，{r['seconds']} 秒"
                  + (f"；还有 {r['pending']} 条没同步，再跑一次 sync 接着来" if r["pending"] else "")
                  + ("" if r["lists_done"] else "；列表还没翻到底，再跑一次 sync 接着翻")
                  + (f"；{r['missing']} 条已失效" if r["missing"] else ""))
            build(store)
        elif args.cmd == "build":
            build(store)
        elif args.cmd == "search":
            for h in search(store.items(), args.query, args.n):
                print(f"{h['score']:>5}  {h['title'][:40]}  — {h['author']}  [{LEVEL_LABEL[h['text_level']]}]")
                print(f"       {h['snippet']}")
                print(f"       {h['url']}")
        elif args.cmd == "show":
            it = store.get(args.id)
            if not it:
                print(f"缓存里没有 {args.id}", file=sys.stderr)
                return 1
            print(show(it))
    except Blocked as e:
        print(f"停下了：{e}", file=sys.stderr)
        return 2
    except BrowserError as e:
        print(f"出错了：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
