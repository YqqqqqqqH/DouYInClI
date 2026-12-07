#!/usr/bin/env python3
"""dy_retention: 流失点定位器. Which seconds of my video lost viewers, and what was on screen then.

The creator center draws a retention curve but never says *why*. This tool:

1. Reads the per-second retention curve of one of my works from creator.douyin.com through
   huashu-chrome (my own Chrome, already logged in). Read-only: it opens one background tab,
   makes two GET requests and closes the tab. Nothing is posted.
2. Compares it with the "similar authors" curve the same API returns, segment by segment:
   of the viewers still watching, what share left here, versus the share similar authors lose
   at the same moment. The extra losses, counted in people, are the drop points.
3. Lines the drops up with what was on screen: subtitle cues from an SRT / VTT / JSON file, or
   read straight out of a vibe-knowledge-film project (real time, whatever its time warp).
4. Writes a self-contained HTML report (curve, drop markers, subtitle track, frames) and a
   Markdown summary to out/retention/<item_id>/.

Standard library only. Optional: Playwright for --film, ffmpeg for --video frames.
"""
from __future__ import annotations

import argparse
import base64
import bisect
import datetime as dt
import glob
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[1]
CREATOR = "https://creator.douyin.com"
HOME = CREATOR + "/creator-micro/home"
WORK_LIST = (CREATOR + "/janus/douyin/creator/pc/work_list?status=0&count={count}&max_cursor={cursor}"
             "&scene=star_atlas&device_platform=android&aid=1128")
RETENTION = CREATOR + "/janus/douyin/creator/data/realtime/analysis/data_center?user_id=&item_id={item_id}&analysis_type=1"
TAB_LABEL = "dy_retention"

OPENING = 2.0       # the first seconds are the feed's swipe-away: cover and first frame, not content
MERGE_GAP = 1.5     # a pause shorter than this belongs to the line before it
MIN_VIEWERS = 20    # below this many viewers still watching, a segment is not ranked
TOP = 5


# ---------------------------------------------------------------- browser (huashu-chrome) --

class BrowserError(RuntimeError):
    pass


def _version(pkg_json: Path) -> tuple[int, ...]:
    try:
        v = json.loads(pkg_json.read_text(encoding="utf-8")).get("version", "0")
        return tuple(int(x) for x in re.findall(r"\d+", v)[:3])
    except (OSError, ValueError):
        return (0,)


def find_huashu_cli() -> list[str]:
    """Command prefix for `huashu-chrome`. Runs src/cli.js with node directly: going through
    npx.cmd on Windows mangles the JSON argument's quotes."""
    env = os.environ.get("HUASHU_CHROME_CLI")
    if env:
        return ["node", env] if env.endswith(".js") else [env]
    caches = [Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "npm-cache" / "_npx",
              Path.home() / ".npm" / "_npx"]
    found = []
    for cache in caches:
        for pkg in glob.glob(str(cache / "*" / "node_modules" / "huashu-chrome" / "package.json")):
            cli = Path(pkg).parent / "src" / "cli.js"
            if cli.exists():
                found.append((_version(Path(pkg)), cli))
    node = shutil.which("node")
    if found and node:
        return [node, str(max(found)[1])]
    exe = shutil.which("huashu-chrome")
    if exe:
        return [exe]
    raise BrowserError("找不到 huashu-chrome：先运行 `npx -y huashu-chrome install` 并装好 Chrome 扩展，"
                       "或把 HUASHU_CHROME_CLI 设成 huashu-chrome/src/cli.js 的路径")


Runner = Callable[[str, dict], str]


class Chrome:
    """`huashu-chrome call <cmd> <json>`: one command against the user's real Chrome."""

    def __init__(self, cmd: list[str] | None = None, runner: Runner | None = None, timeout: float = 90):
        self.timeout = timeout
        if runner is None:
            self.cmd = cmd or find_huashu_cli()
            runner = self._run
        self.call = runner

    def _run(self, cmd: str, params: dict) -> str:
        try:
            p = subprocess.run([*self.cmd, "call", cmd, json.dumps(params, ensure_ascii=False)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise BrowserError(f"huashu-chrome {cmd} 超时（{self.timeout:g} 秒）") from e
        if p.returncode != 0:
            raise BrowserError((p.stderr or p.stdout).strip() or f"huashu-chrome {cmd} exit {p.returncode}")
        return p.stdout

    def open_tab(self, url: str, label: str = TAB_LABEL) -> int:
        out = self.call("tabs", {"action": "new", "url": url, "label": label})
        m = re.search(r"\[(\d+)\]", out)
        if not m:
            raise BrowserError(f"没拿到标签页 id：{out.strip()[:200]}")
        return int(m.group(1))

    def close_tab(self, tab: int) -> None:
        try:
            self.call("tabs", {"action": "close", "tabId": tab})
        except BrowserError:
            pass

    def get_json(self, url: str, tab: int) -> Any:
        out = self.call("fetch", {"url": url, "tabId": tab, "maxBody": 20_000_000})
        status, _, body = out.partition("\n")
        if not status.strip().isdigit():
            raise BrowserError(f"fetch 的返回认不出来：{out.strip()[:200]}")
        if int(status) != 200:
            raise BrowserError(f"HTTP {status.strip()}：{body.strip()[:200]}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            raise BrowserError(f"返回的不是 JSON（没登录，或响应被截断）：{body.strip()[:200]}") from e


class Creator:
    """Read-only calls to creator.douyin.com, in one background tab that is closed afterwards."""

    def __init__(self, chrome: Chrome, retries: int = 1, sleep: Callable[[float], None] = time.sleep):
        self.chrome, self.retries, self.sleep = chrome, retries, sleep
        self.tab: int | None = None

    def __enter__(self) -> "Creator":
        self.tab = self.chrome.open_tab(HOME)
        return self

    def __exit__(self, *exc) -> None:
        if self.tab is not None:
            self.chrome.close_tab(self.tab)
            self.tab = None

    def get(self, url: str) -> dict:
        for attempt in range(self.retries + 1):
            try:
                d = self.chrome.get_json(url, self.tab)
                break
            except BrowserError:
                if attempt == self.retries:
                    raise
                self.sleep(3)
        code = d.get("status_code") if isinstance(d, dict) else None
        if code not in (0, None):
            raise BrowserError(f"创作者中心返回 status_code={code} {d.get('status_msg') or ''}。"
                               "在 Chrome 里打开 creator.douyin.com 确认已登录后再试")
        return d

    def works(self, limit: int = 200, page_size: int = 20) -> Iterable[dict]:
        cursor, n = 0, 0
        while n < limit:
            d = self.get(WORK_LIST.format(count=page_size, cursor=cursor))
            items = d.get("aweme_list") or []
            for a in items:
                yield a
                n += 1
                if n >= limit:
                    return
            if not d.get("has_more") or not items or d.get("max_cursor") in (None, cursor):
                return
            cursor = d["max_cursor"]

    def retention(self, item_id: str) -> dict:
        return self.get(RETENTION.format(item_id=item_id))


def work_info(a: dict) -> dict:
    st = a.get("statistics") or {}
    dur = a.get("duration") or (a.get("video") or {}).get("duration") or 0
    ts = a.get("create_time")
    created = dt.datetime.fromtimestamp(int(ts)).isoformat(timespec="minutes") if ts else None
    return {
        "id": str(a.get("aweme_id") or a.get("item_id") or ""),
        "title": " ".join((a.get("desc") or a.get("item_title") or "").split()),
        "created": created,
        "duration": dur / 1000,
        "plays": st.get("play_count") or 0,
        "likes": st.get("digg_count") or 0,
        "comments": st.get("comment_count") or 0,
        "shares": st.get("share_count") or 0,
        "collects": st.get("collect_count") or 0,
    }


def clean_title(title: str) -> str:
    """Titles end in a run of #hashtags: drop that run, and the "#" of any tag inside the sentence."""
    head = re.sub(r"(?:\s*#[^\s#]+)+\s*$", "", title or "").replace("#", "")
    return " ".join(head.split()) or title or ""


def item_id_from(arg: str) -> str:
    m = re.search(r"(\d{15,})", arg)
    if not m and arg != "latest":
        raise SystemExit(f"认不出作品 id：{arg}（给作品 id、作品链接，或 latest）")
    return m.group(1) if m else "latest"


# ------------------------------------------------------------------------- the curve --

def parse_clock(key: Any) -> float:
    s = 0.0
    for part in str(key).split(":"):
        s = s * 60 + float(part)
    return s


class Curve:
    def __init__(self, t: list[float], mine: list[float], similar: list[float] | None):
        if len(t) < 2 or len(t) != len(mine) or (similar is not None and len(similar) != len(t)):
            raise ValueError("留存曲线点数不对")
        self.t, self.mine, self.similar = t, mine, similar

    def r(self, x: float) -> float:
        return interp(self.t, self.mine, x)

    def s(self, x: float) -> float | None:
        return interp(self.t, self.similar, x) if self.similar else None

    @property
    def end(self) -> float:
        return self.t[-1]


def interp(xs: list[float], ys: list[float], x: float) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def load_curve(payload: dict) -> Curve:
    tr = payload.get("analysis_trend") or {}
    cur = tr.get("current_item") or []
    if len(cur) < 2:
        raise ValueError("这条作品没有留存数据（太新、播放太少，或者是图文）")
    pts = sorted((parse_clock(p["key"]), float(p["value"])) for p in cur)
    t = [p[0] for p in pts]
    sim = {parse_clock(p["key"]): float(p["value"]) for p in tr.get("similar_author") or []}
    similar = [sim[x] for x in t] if sim and all(x in sim for x in t) else None
    return Curve(t, [p[1] for p in pts], similar)


def load_valleys(payload: dict) -> list[dict]:
    """The platform's own low points: valley_list {"2": [{"start": "2", "end": "4"}]}."""
    out = []
    for items in (payload.get("valley_list") or {}).values():
        for v in items or []:
            try:
                out.append({"a": float(v["start"]), "b": float(v["end"])})
            except (KeyError, TypeError, ValueError):
                pass
    return sorted(out, key=lambda v: v["a"])


# ---------------------------------------------------------------------- the timeline --

def strip_marks(s: str) -> str:
    """Drop the film engine's emphasis markup: {gold} and {!red}."""
    return re.sub(r"\{!?|\}", "", s or "")


_SRT_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")


def _secs(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[dict]:
    """SRT or WebVTT → [{a, b, text}]."""
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("﻿", "").strip()):
        lines = block.split("\n")
        for i, line in enumerate(lines):
            m = _SRT_TIME.search(line)
            if not m:
                continue
            g = m.groups()
            body = " ".join(re.sub(r"<[^>]+>", "", x).strip() for x in lines[i + 1:])
            body = strip_marks(" ".join(body.split()))
            if body:
                cues.append({"a": _secs(*g[:4]), "b": _secs(*g[4:]), "text": body})
            break
    return sorted(cues, key=lambda c: c["a"])


def load_cues_json(data: Any) -> dict:
    """[{a|start, b|end, text|zh}] or {"cues": [...], "chapters": [{t, name}], "end": s}."""
    raw = data.get("cues", []) if isinstance(data, dict) else data
    cues = []
    for c in raw:
        a, b = c.get("a", c.get("start")), c.get("b", c.get("end"))
        text = strip_marks(c.get("text") or c.get("zh") or "").strip()
        if a is not None and b is not None and text:
            cues.append({"a": float(a), "b": float(b), "text": text})
    chapters = data.get("chapters", []) if isinstance(data, dict) else []
    return {"cues": sorted(cues, key=lambda c: c["a"]),
            "chapters": [{"t": float(c["t"]), "name": str(c["name"])} for c in chapters],
            "end": data.get("end") if isinstance(data, dict) else None, "source": "cues"}


# Runs inside the film page. Wraps VKit.subs / VKit.chapterMark to record which line and chapter
# each frame draws, then seeks through REAL time: right whatever time warp the film uses.
FILM_JS = r"""(step) => {
  const K = window.VKit;
  if (!K || !K.subs) throw new Error('页面上没有 VKit.subs：不是 vibe-knowledge-film 的片子？');
  const os = K.subs, oc = K.chapterMark; let sub = [], ch = null;
  K.subs = function (fr, t, list) { for (const s of list) if (t >= s.a && t <= s.b) sub.push(s.zh); return os.apply(this, arguments); };
  if (oc) K.chapterMark = function (fr, t, marks, end = 1e9) {
    let i = -1; for (let j = 0; j < marks.length; j++) if (t >= marks[j].t) i = j;
    if (i >= 0 && t < end) ch = marks[i].zh; return oc.apply(this, arguments); };
  const out = [];
  try { for (let k = 0; k * step <= END + 1e-9; k++) { const r = +(k * step).toFixed(3); sub = []; ch = null; seek(r); out.push([r, sub.join(' / '), ch]); } }
  finally { K.subs = os; if (oc) K.chapterMark = oc; }
  return { end: END, samples: out };
}"""


def timeline_from_samples(samples: list, step: float, end: float) -> dict:
    """[(real_t, text, chapter)] sampled every `step` s → cues and chapter starts."""
    cues, chapters = [], []
    prev_text, prev_ch = "", None
    for r, text, ch in samples:
        text = strip_marks(text or "").strip()
        if text != prev_text:
            if prev_text:
                cues[-1]["b"] = max(0.0, r - step / 2)
            if text:
                cues.append({"a": max(0.0, r - step / 2), "b": end, "text": text})
            prev_text = text
        if ch and ch != prev_ch:
            chapters.append({"t": max(0.0, r - step / 2), "name": ch})
        prev_ch = ch or prev_ch
    return {"cues": cues, "chapters": chapters, "end": end, "source": "film", "step": step}


def vk_engine_dir() -> Path:
    return Path(os.environ.get("VK_ENGINE") or Path.home() / ".claude" / "skills" / "vibe-knowledge-film" / "engine")


def extract_film_timeline(proj: Path, step: float = 0.2) -> dict:
    eng = vk_engine_dir()
    if not (eng / "render.py").exists():
        raise RuntimeError(f"找不到 vibe-knowledge-film 引擎：{eng}（可以用 VK_ENGINE 指过去）")
    if not (proj / "film.js").exists():
        raise RuntimeError(f"{proj} 里没有 film.js")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError("--film 需要 Playwright：pip install playwright") from e
    sys.path.insert(0, str(eng))
    import render  # the film skill's own server and page loader

    srv, url = render.serve(proj)
    try:
        with sync_playwright() as p:
            browser, page = render.open_page(p, url)
            try:
                res = page.evaluate(FILM_JS, step)
            finally:
                browser.close()
    finally:
        srv.shutdown()
    return timeline_from_samples(res["samples"], step, float(res["end"]))


def film_timeline_cached(proj: Path, cache: Path, step: float) -> dict:
    """Reading a 3-minute film takes ~15 s; reuse it until film.js changes."""
    st = (proj / "film.js").stat()
    key = {"film": str(proj.resolve()), "mtime": st.st_mtime, "size": st.st_size, "step": step}
    if cache.exists():
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if old.get("key") == key:
                return old
        except ValueError:
            pass
    tl = extract_film_timeline(proj, step)
    tl["key"] = key
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
    return tl


def build_segments(cues: list[dict], end: float, merge_gap: float = MERGE_GAP) -> list[dict]:
    """Cut [0, end] into subtitle segments. A short pause joins the line before it (people who
    leave there are reacting to that line); a long one is its own "no subtitle" segment."""
    segs: list[dict] = []
    t = 0.0

    def gap_to(x: float) -> None:
        if x - t <= 1e-6:
            return
        if x - t >= merge_gap or not segs:
            segs.append({"a": t, "b": x, "text": "", "kind": "gap"})
        else:
            segs[-1]["b"] = x

    for c in sorted(cues, key=lambda c: c["a"]):
        a, b = max(c["a"], t), min(c["b"], end)
        if b - a <= 1e-6:
            continue
        gap_to(a)
        segs.append({"a": a, "b": b, "text": c["text"], "kind": "cue"})
        t = b
    gap_to(end)
    return segs


def interval_segments(curve: Curve) -> list[dict]:
    return [{"a": a, "b": b, "text": "", "kind": "interval"} for a, b in zip(curve.t, curve.t[1:])]


# ------------------------------------------------------------------------- analysis --

def loss(curve: Curve, plays: int, a: float, b: float) -> dict:
    """Viewers lost in [a, b], against what similar authors lose at the same place."""
    ra, rb = curve.r(a), curve.r(b)
    n = ra * plays
    d: dict[str, Any] = {"a": a, "b": b, "r_a": ra, "r_b": rb, "at_risk": n, "lost": (ra - rb) * plays,
                         "hazard": 1 - rb / ra if ra > 0 else 0.0}
    sa, sb = curve.s(a), curve.s(b)
    if sa is not None and sb is not None:
        hs = 1 - sb / sa if sa > 0 else 0.0
        exp = hs * n
        var = n * hs * (1 - hs)
        d.update(s_a=sa, s_b=sb, hazard_similar=hs, expected=exp, excess=d["lost"] - exp,
                 z=(d["lost"] - exp) / math.sqrt(var) if var > 0 else None)
    return d


def confidence(z: float | None) -> str | None:
    if z is None:
        return None
    return "明显" if z >= 2 else "有可能" if z >= 1 else "可能是噪声"


def trapz(xs: list[float], ys: list[float]) -> float:
    return sum((ys[i] + ys[i - 1]) / 2 * (xs[i] - xs[i - 1]) for i in range(1, len(xs)))


def chapter_at(chapters: list[dict], t: float) -> str | None:
    name = None
    for c in chapters:
        if c["t"] <= t + 1e-9:
            name = c["name"]
    return name


def analyze(curve: Curve, plays: int, segs: list[dict], chapters: list[dict] | None = None,
            min_viewers: float = MIN_VIEWERS, top: int = TOP, opening: float = OPENING) -> dict:
    chapters = chapters or []
    has_sim = curve.similar is not None
    end = curve.end
    opening = min(opening, end)

    cutoff = next((t for t, v in zip(curve.t, curve.mine) if v * plays < min_viewers), None)

    rows = []
    for i, sg in enumerate(segs):
        a, b = max(sg["a"], opening), min(sg["b"], end)
        if b - a <= 1e-6:
            continue
        d = loss(curve, plays, a, b)
        d.update(text=sg["text"], kind=sg["kind"], seg=i, chapter=chapter_at(chapters, (a + b) / 2),
                 prev_text=next((segs[j]["text"] for j in range(i - 1, -1, -1) if segs[j]["text"]), ""),
                 ranked=d["at_risk"] >= min_viewers)
        rows.append(d)

    key = "excess" if has_sim else "lost"
    cands = sorted((d for d in rows if d["ranked"] and d[key] >= 1), key=lambda d: -d[key])
    drops: list[dict] = []
    for d in cands:
        if len(drops) >= top:
            break
        if d["kind"] == "interval" and any(abs(d["a"] - x["a"]) < 4 for x in drops):
            continue  # no subtitles: keep picks at least 4 s apart
        drops.append(d)
    drops.sort(key=lambda d: d["a"])
    for rank, d in enumerate(sorted(drops, key=lambda d: -d[key]), 1):
        d["rank"] = rank
    for d in drops:
        d["confidence"] = confidence(d.get("z"))

    chap_rows = []
    for i, c in enumerate(chapters):
        a = max(c["t"], opening)
        b = min(chapters[i + 1]["t"] if i + 1 < len(chapters) else end, end)
        if b - a > 1e-6:
            chap_rows.append({"name": c["name"], **loss(curve, plays, a, b)})

    points = [x for x in (2, 5, 10, 30, 60) if x <= end]
    return {
        "plays": plays,
        "end": end,
        "has_similar": has_sim,
        "min_viewers": min_viewers,
        "cutoff": cutoff,
        "opening": loss(curve, plays, 0, opening),
        "at": [{"t": x, "mine": curve.r(x), "similar": curve.s(x)} for x in points],
        "completion": {"mine": curve.mine[-1], "similar": curve.similar[-1] if has_sim else None},
        "avg_watch": {"mine": trapz(curve.t, curve.mine),
                      "similar": trapz(curve.t, curve.similar) if has_sim else None},
        "segments": rows,
        "drops": drops,
        "chapters": chap_rows,
    }


# --------------------------------------------------------------------------- frames --

def video_duration(video: Path) -> float | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    p = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                       capture_output=True, text=True)
    try:
        return float(p.stdout.strip())
    except ValueError:
        return None


def grab_frame(video: Path, t: float, width: int = 480) -> bytes | None:
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    p = subprocess.run([exe, "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={width}:-2", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                       capture_output=True, timeout=60)
    return p.stdout if p.returncode == 0 and p.stdout else None


# ------------------------------------------------------------------------- wording --

def clock(t: float) -> str:
    if abs(t - round(t)) < 0.05:
        s = int(round(t))
        return f"{s // 60}:{s % 60:02d}"
    s = round(t, 1)
    m = int(s // 60)
    return f"{m}:{s - m * 60:04.1f}"


def pct(x: float | None, digits: int = 1) -> str:
    return "—" if x is None else f"{x * 100:.{digits}f}%"


def ppl(x: float) -> str:
    return f"{round(x):,}"


def why(d: dict, has_sim: bool) -> str:
    base = f"这段走了 {ppl(d['lost'])} 人（当时还在看的 {ppl(d['at_risk'])} 人里走了 {pct(d['hazard'])}）"
    if not has_sim:
        return base + "。"
    more = d["excess"]
    tail = f"多走 {ppl(more)} 人" if more >= 0.5 else (f"少走 {ppl(-more)} 人" if more <= -0.5 else "差不多")
    return base + f"，同类作者在同一位置大约走 {ppl(d['expected'])} 人，{tail}。"


def tiles(an: dict) -> list[dict]:
    out = []

    def tile(label: str, mine: float | None, sim: float | None, fmt: Callable[[float], str], diff_unit: str) -> None:
        detail = "没有同类对比"
        if sim is not None and mine is not None:
            delta = mine - sim
            if diff_unit == "pt":
                gap = f"{abs(delta) * 100:.1f} 个点"
            else:
                gap = f"{abs(delta):.1f} 秒"
            detail = f"同类 {fmt(sim)} · " + ("持平" if abs(delta) < 1e-3 else ("高 " if delta > 0 else "低 ") + gap)
        out.append({"label": label, "value": fmt(mine), "detail": detail})

    for p in an["at"]:
        if p["t"] in (2, 10, 30) and p["t"] < an["end"] - 1:  # at the very end it is the completion rate
            tile(f"{p['t']} 秒时还在看", p["mine"], p["similar"], pct, "pt")
    tile("看完全片", an["completion"]["mine"], an["completion"]["similar"], lambda x: pct(x, 2), "pt")
    tile("平均看了", an["avg_watch"]["mine"], an["avg_watch"]["similar"], lambda x: f"{x:.1f} 秒", "s")
    return out


def warnings_for(work: dict, curve: Curve, an: dict, timeline: dict | None, video_len: float | None) -> list[str]:
    w = []
    plays = work["plays"]
    if plays and plays < 1000:
        w.append(f"播放只有 {plays:,} 次，1 个观众就是 {100 / plays:.2f}%。后段只剩几个人，起伏多半是噪声，"
                 f"这份报告只给还剩 {an['min_viewers']:g} 人以上的段落排名。")
    if work["duration"] and abs(curve.end - work["duration"]) > max(2.5, (curve.t[1] - curve.t[0]) + 0.5):
        w.append(f"留存曲线到 {clock(curve.end)} 为止，作品时长是 {clock(work['duration'])}。")
    if timeline and timeline.get("end") and work["duration"] and abs(timeline["end"] - work["duration"]) > 0.6:
        w.append(f"字幕时间轴长 {timeline['end']:.2f} 秒，发布的作品长 {work['duration']:.2f} 秒，"
                 "可能不是同一版剪辑，对字幕时请留意。")
    if video_len and work["duration"] and abs(video_len - work["duration"]) > 0.6:
        w.append(f"本地视频长 {video_len:.2f} 秒，发布的作品长 {work['duration']:.2f} 秒，截图可能对不上。")
    if not an["has_similar"]:
        w.append("这条作品没有同类作者曲线，按流失的绝对人数排名（越靠前天然走得越多）。")
    return w


# --------------------------------------------------------------------------- report --

def build_report_data(work: dict, curve: Curve, an: dict, segs: list[dict], timeline: dict | None,
                      valleys: list[dict], warnings: list[str], frames: dict, fetched_at: str) -> dict:
    has_sim = an["has_similar"]
    zoom = None
    if an["cutoff"] is not None and an["cutoff"] < 0.7 * curve.end:
        zoom = min(curve.end, max(20, math.ceil(an["cutoff"] / 10) * 10))
    views = [{"label": "全片", "x1": curve.end}] + ([{"label": f"前 {zoom:g} 秒", "x1": zoom}] if zoom else [])

    def drop_view(d: dict) -> dict:
        return {"rank": d["rank"], "a": d["a"], "b": d["b"], "mid": (d["a"] + d["b"]) / 2,
                "window": f"{clock(d['a'])}–{clock(d['b'])}", "kind": d["kind"], "text": d["text"],
                "prev_text": d["prev_text"], "chapter": d["chapter"], "why": why(d, has_sim),
                "confidence": d["confidence"], "frame": frames.get(f"drop-{d['rank']}")}

    source = None
    if timeline:
        source = {"film": "片子工程（逐帧读出）", "srt": "字幕文件", "cues": "字幕 JSON"}.get(timeline.get("source"), "字幕")
    return {
        "work": {**work, "headline": clean_title(work["title"])},
        "fetched_at": fetched_at,
        "timeline_source": source,
        "warnings": warnings,
        "tiles": tiles(an),
        "curve": {"t": curve.t, "mine": curve.mine, "similar": curve.similar},
        "plays": work["plays"],
        "cutoff": an["cutoff"],
        "min_viewers": an["min_viewers"],
        "views": views,
        "default_view": len(views) - 1,
        "opening": {"b": an["opening"]["b"], "why": why(an["opening"], has_sim), "frames": frames.get("opening") or []},
        "segments": [{"a": s["a"], "b": s["b"], "text": s["text"], "kind": s["kind"]} for s in segs],
        "chapters": (timeline or {}).get("chapters") or [],
        "valleys": valleys,
        "drops": [drop_view(d) for d in sorted(an["drops"], key=lambda d: d["rank"])],
        "seg_rows": [{"window": f"{clock(d['a'])}–{clock(d['b'])}", "text": d["text"], "kind": d["kind"],
                      "chapter": d["chapter"], "r_a": d["r_a"], "at_risk": d["at_risk"], "lost": d["lost"],
                      "expected": d.get("expected"), "excess": d.get("excess"), "ranked": d["ranked"],
                      "rank": d.get("rank")} for d in an["segments"]],
        "chapter_rows": [{"name": c["name"], "window": f"{clock(c['a'])}–{clock(c['b'])}", "r_a": c["r_a"],
                          "r_b": c["r_b"], "lost": c["lost"], "excess": c.get("excess")} for c in an["chapters"]],
        "has_similar": has_sim,
    }


def render_html(data: dict) -> str:
    # no "<" at all inside the <script> block: neither "</script" nor "<!--" can end or bend it
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    title = html.escape((clean_title(data["work"]["title"]) or data["work"]["id"])[:60])
    return REPORT_HTML.replace("__TITLE__", title).replace("__DATA__", blob)


def render_md(data: dict, frame_files: dict) -> str:
    w = data["work"]
    lines = [f"# 流失点 · {clean_title(w['title']) or w['id']}", "",
             " · ".join(x for x in [w["id"], w["created"] and "发布 " + w["created"][:10], "时长 " + clock(round(w["duration"])),
                                   f"播放 {w['plays']:,}", "数据取于 " + data["fetched_at"]] if x), ""]
    for note in data["warnings"]:
        lines += [f"> {note}", ""]
    lines += ["| | 我的 | 说明 |", "|---|---|---|"]
    lines += [f"| {t['label']} | {t['value']} | {t['detail']} |" for t in data["tiles"]]
    lines += ["", "## 开头 2 秒", "", data["opening"]["why"] + "这一段看的是封面、第一帧和第一句话。", ""]
    if frame_files.get("opening"):
        lines += [" ".join(f"![]({f})" for f in frame_files["opening"]), ""]
    lines += ["## 流失最多的地方", ""]
    if not data["drops"]:
        lines += ["没有找到比同类作者明显多走人的段落。", ""]
    for d in data["drops"]:
        line = f"「{d['text']}」" if d["text"] else ("（这段没有字幕）" if d["kind"] == "gap" else "")
        conf = f"（{d['confidence']}）" if d["confidence"] else ""
        lines.append(f"{d['rank']}. **{d['window']}** {line}{conf}".replace("  ", " "))
        lines.append(f"   {d['why']}")
        ctx = [f"上一句「{d['prev_text']}」" if d["prev_text"] and d["kind"] != "cue" else "", d["chapter"] and f"章节：{d['chapter']}"]
        if any(ctx):
            lines.append("   " + " · ".join(x for x in ctx if x))
        for f in frame_files.get(f"drop-{d['rank']}", []):
            lines.append(f"   ![]({f})")
        lines.append("")
    lines += ["---", "", METHOD, ""]
    return "\n".join(lines)


METHOD = ("算法：按字幕把视频切成段（短于 1.5 秒的停顿并进上一句），对每一段算「当时还在看的人里有多少比例走了」，"
          "和抖音给的同类作者曲线在同一位置的比例比，差值乘以当时还在看的人数，就是这一段多走的人。"
          "前 2 秒单独算（那是信息流里的划走，看封面和第一帧）；当时还在看的人少于门槛的段落不排名。"
          "「明显」表示这个差距在二项分布下超过 2 个标准差，「有可能」是 1～2 个。")


# The page draws itself from the JSON blob; every piece of text goes in through textContent.
REPORT_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ · 流失点</title>
<style>
:root{--page:#f5f5f3;--card:#ffffff;--text:#191919;--muted:#666666;--grid:#e7e7e7;--border:#e3e3e0;--s1:#257de0;--s2:#f47230;--band:rgba(25,25,25,.055);--band2:rgba(25,25,25,.11);--track:#d7d7d3;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--page:#111111;--card:#191919;--text:#efefef;--muted:#9c9c9c;--grid:#303030;--border:#2d2d2d;--s1:#338ced;--s2:#e76624;--band:rgba(239,239,239,.06);--band2:rgba(239,239,239,.12);--track:#3b3b3b;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--text);font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1080px;margin:0 auto;padding:36px 24px 72px}
.eyebrow{font-size:13px;color:var(--muted);letter-spacing:.06em}
h1{font-size:26px;line-height:1.35;margin:6px 0 6px;font-weight:650}
h2{font-size:17px;margin:0;font-weight:650}
.sec{margin:36px 0 12px}
.meta{color:var(--muted);font-size:13px}
.note{margin:14px 0 0;padding:10px 14px;border:1px solid var(--border);border-radius:8px;background:var(--card);font-size:13.5px}
.note::before{content:"注意";font-weight:650;margin-right:8px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:24px 0 8px}
.tile{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .k{font-size:13px;color:var(--muted)}
.tile .v{font-size:28px;font-weight:650;line-height:1.25;margin-top:2px;font-variant-numeric:tabular-nums}
.tile .d{font-size:12.5px;color:var(--muted);margin-top:2px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px 18px 10px;margin:16px 0}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px 22px;margin-bottom:6px}
.legend{display:flex;gap:18px;font-size:13px;color:var(--muted)}
.legend span::before{content:"";display:inline-block;width:16px;height:2px;border-radius:1px;vertical-align:middle;margin-right:6px;background:var(--c)}
.views{margin-left:auto;display:inline-flex;border:1px solid var(--border);border-radius:8px;overflow:hidden}
.views button{border:0;background:transparent;color:var(--muted);font:inherit;font-size:13px;padding:5px 12px;cursor:pointer}
.views button[aria-pressed=true]{background:var(--band2);color:var(--text);font-weight:600}
.plot{position:relative;touch-action:pan-y}
.plot svg{display:block;width:100%;overflow:visible}
.plot svg:focus{outline:none}
.plot svg:focus-visible{outline:2px solid var(--s1);outline-offset:4px;border-radius:4px}
.tip{position:absolute;top:0;left:0;pointer-events:none;background:var(--card);border:1px solid var(--border);border-radius:8px;box-shadow:0 6px 20px rgba(0,0,0,.14);padding:8px 11px;font-size:12.5px;width:250px;display:none;z-index:2}
.tip .t{font-weight:650;margin-bottom:4px;font-variant-numeric:tabular-nums}
.tip .row{display:flex;justify-content:space-between;gap:10px;font-variant-numeric:tabular-nums}
.tip .row span:first-child::before{content:"";display:inline-block;width:10px;height:2px;margin-right:6px;vertical-align:middle;background:var(--c)}
.tip .sub{margin-top:6px;padding-top:6px;border-top:1px solid var(--grid)}
.tip .ch{color:var(--muted)}
.hint{font-size:12.5px;color:var(--muted);margin:4px 0 4px}
.drops{display:grid;gap:12px}
.drop{display:grid;grid-template-columns:240px 1fr;gap:18px;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:14px}
.drop img{width:100%;border-radius:6px;display:block}
.strip{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;align-self:start}
.strip figure{margin:0}
.strip figcaption{font-size:11.5px;color:var(--muted);text-align:center;margin-top:2px;font-variant-numeric:tabular-nums}
.drop .noimg{aspect-ratio:16/9;border-radius:6px;background:var(--band)}
.drop .head{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.badge{display:inline-grid;place-items:center;min-width:24px;height:24px;padding:0 6px;border-radius:12px;border:1.5px solid var(--text);color:var(--text);font-size:13px;font-weight:650}
.conf{font-size:12px;border:1px solid var(--border);border-radius:10px;padding:0 8px}
.drop .line{font-size:18px;font-weight:600;margin:6px 0 6px;line-height:1.45}
.drop .why{font-size:14px}
.drop .ctx{font-size:13px;color:var(--muted);margin-top:6px}
@media (max-width:680px){.drop{grid-template-columns:1fr}}
details{margin:10px 0;background:var(--card);border:1px solid var(--border);border-radius:10px;padding:10px 14px}
summary{cursor:pointer;font-size:14px;font-weight:600}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px;margin-top:8px;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--muted);font-weight:600;white-space:nowrap}
td.n,th.n{text-align:right;white-space:nowrap}
tr.dim td{color:var(--muted)}
.foot{color:var(--muted);font-size:12.5px;margin-top:32px;line-height:1.7}
</style>
</head>
<body>
<main>
  <div class="eyebrow">流失点定位器</div>
  <h1 id="title"></h1>
  <div class="meta" id="meta"></div>
  <div id="notes"></div>
  <div class="tiles" id="tiles"></div>
  <section class="card">
    <div class="bar"><h2>观众还剩多少</h2><div class="legend" id="legend"></div><div class="views" id="views" role="group" aria-label="时间范围"></div></div>
    <div class="plot" id="plot">
      <svg id="chart" tabindex="0" role="img" aria-label="留存曲线，左右方向键逐点查看"></svg>
      <svg id="track" aria-hidden="true"></svg>
      <div class="tip" id="tip"></div>
    </div>
    <div class="hint" id="hint"></div>
  </section>
  <div class="sec"><h2>开头 2 秒</h2></div>
  <div class="drops" id="opening"></div>
  <div class="sec"><h2>流失最多的地方</h2></div>
  <div class="drops" id="drops"></div>
  <div class="sec"><h2>明细</h2></div>
  <details id="segd"><summary>逐句明细</summary><div class="tw"><table id="segtable"></table></div></details>
  <details id="chapd"><summary>按章节</summary><div class="tw"><table id="chaptable"></table></div></details>
  <details><summary>原始曲线数据</summary><div class="tw"><table id="rawtable"></table></div></details>
  <p class="foot" id="foot"></p>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
(() => {
const D = JSON.parse(document.getElementById('data').textContent);
const $ = id => document.getElementById(id);
const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, at, parent) => { const e = document.createElementNS(NS, tag); for (const k in at) e.setAttribute(k, at[k]); if (parent) parent.appendChild(e); return e; };
const hd = (tag, cls, text, parent) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; if (parent) parent.appendChild(e); return e; };
const pct = (x, d = 1) => x == null ? '—' : (x * 100).toFixed(d) + '%';
const ppl = x => x == null ? '—' : Math.round(x).toLocaleString();
const clock = t => { if (Math.abs(t - Math.round(t)) < .05) { const s = Math.round(t); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); } const s = Math.round(t * 10) / 10, m = Math.floor(s / 60); return m + ':' + (s - m * 60).toFixed(1).padStart(4, '0'); };
const interp = (xs, ys, x) => { if (x <= xs[0]) return ys[0]; const n = xs.length; if (x >= xs[n - 1]) return ys[n - 1]; let i = 1; while (xs[i] < x) i++; return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1]); };
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const C = D.curve, SIM = !!C.similar, P = D.plays;
const segAt = t => D.segments.find(s => t >= s.a && t < s.b) || null;
const chapAt = t => { let n = null; for (const c of D.chapters) if (c.t <= t) n = c.name; return n; };

// header
$('title').textContent = D.work.headline || D.work.id;
$('meta').textContent = [D.work.id, D.work.created && '发布 ' + D.work.created.slice(0, 10), '时长 ' + clock(Math.round(D.work.duration)),
  '播放 ' + ppl(P), '数据取于 ' + D.fetched_at, D.timeline_source && '字幕来自' + D.timeline_source].filter(Boolean).join(' · ');
for (const w of D.warnings) hd('div', 'note', w, $('notes'));
for (const t of D.tiles) { const e = hd('div', 'tile', null, $('tiles')); hd('div', 'k', t.label, e); hd('div', 'v', t.value, e); hd('div', 'd', t.detail, e); }
const lg = $('legend');
const li = (text, color) => { const s = hd('span', null, text, lg); s.style.setProperty('--c', color); return s; };
const legendItems = [li('我的', 'var(--s1)')]; if (SIM) legendItems.push(li('同类作者', 'var(--s2)'));
$('hint').textContent = (D.cutoff != null ? `阴影后半段：还在看的人不到 ${D.min_viewers} 个，不参与排名。` : '') +
  (D.segments.some(s => s.kind === 'cue') ? '下方灰条是字幕，编号是流失最多的段落。' : '') +
  (D.valleys.length ? '横轴上的短黑线是抖音自己标出的低谷。' : '') + '鼠标移到图上看每个时刻。';

let view = D.default_view;
D.views.forEach((v, i) => { const b = hd('button', null, v.label, $('views')); b.type = 'button'; b.onclick = () => { view = i; draw(); }; });

let state = null;
function draw() {
  [...$('views').children].forEach((b, i) => b.setAttribute('aria-pressed', i === view));
  const svg = $('chart'), trk = $('track'); svg.replaceChildren(); trk.replaceChildren();
  const W = $('plot').clientWidth; if (W < 240) return;
  const H = W < 560 ? 240 : 300, ml = 44, mr = W < 560 ? 76 : 100, mt = 30, mb = 26;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('height', H);
  const x1 = D.views[view].x1, pw = W - ml - mr, ph = H - mt - mb;
  const X = t => ml + t / x1 * pw, Y = v => mt + (1 - v) * ph;
  const ink = css('--text'), muted = css('--muted'), grid = css('--grid'), band = css('--band'), card = css('--card');
  const label = (x, y, text, at = {}) => { const e = sv('text', { x, y, 'font-size': 11, fill: muted, ...at }, svg); e.textContent = text; return e; };
  const clip = sv('clipPath', { id: 'clip' }, sv('defs', {}, svg)); sv('rect', { x: ml, y: mt - 10, width: pw, height: ph + 20 }, clip);
  // bands: the opening swipe-away and the low-sample tail
  const ob = X(Math.min(D.opening.b, x1)) - X(0);
  sv('rect', { x: X(0), y: mt, width: ob, height: ph, fill: band }, svg);
  if (ob > 30) label(X(0) + ob / 2, mt + ph - 8, '划走', { 'text-anchor': 'middle' });
  if (D.cutoff != null && D.cutoff < x1) { const cw = X(x1) - X(D.cutoff);
    sv('rect', { x: X(D.cutoff), y: mt, width: cw, height: ph, fill: band }, svg);
    if (cw > 64) label(X(x1) - 6, mt + 14, '样本太少', { 'text-anchor': 'end' }); }
  // grid, axes
  for (const v of [0, .25, .5, .75, 1]) { sv('line', { x1: ml, x2: ml + pw, y1: Y(v), y2: Y(v), stroke: grid, 'stroke-width': 1 }, svg); label(ml - 8, Y(v) + 4, v * 100 + '%', { 'text-anchor': 'end' }); }
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300].find(s => x1 / s <= Math.max(4, pw / 90)) || 600;
  for (let t = 0; t <= x1 + 1e-6; t += step) label(X(t), H - 6, clock(t), { 'text-anchor': 'middle' });
  // chapters
  let lastX = -1e9;
  for (const c of D.chapters) { if (c.t > x1) continue; const x = X(c.t);
    sv('line', { x1: x, x2: x, y1: mt - 4, y2: mt + ph, stroke: muted, 'stroke-width': 1, 'stroke-dasharray': '2 3', opacity: .55 }, svg);
    if (x - lastX > 34) { label(x + 3, mt - 10, c.name); lastX = x; } }
  // lines
  const g = sv('g', { 'clip-path': 'url(#clip)' }, svg);
  const path = ys => C.t.map((t, i) => (i ? 'L' : 'M') + X(t).toFixed(1) + ',' + Y(ys[i]).toFixed(1)).join('');
  if (SIM) sv('path', { d: path(C.similar), fill: 'none', stroke: css('--s2'), 'stroke-width': 2, 'stroke-linejoin': 'round' }, g);
  sv('path', { d: path(C.mine), fill: 'none', stroke: css('--s1'), 'stroke-width': 2, 'stroke-linejoin': 'round' }, g);
  // platform valleys
  for (const v of D.valleys) if (v.a < x1) sv('line', { x1: X(v.a), x2: X(Math.min(v.b, x1)), y1: mt + ph + 2, y2: mt + ph + 2, stroke: muted, 'stroke-width': 3 }, svg);
  // drop badges
  for (const d of D.drops) { if (d.mid > x1) continue; const cx = X(d.mid), cy = Math.max(mt + 12, Y(interp(C.t, C.mine, d.mid)) - 18);
    sv('circle', { cx, cy, r: 10, fill: card, stroke: ink, 'stroke-width': 1.5 }, svg);
    const n = label(cx, cy + 4, d.rank, { 'text-anchor': 'middle', fill: ink, 'font-weight': 650, 'font-size': 11.5 }); }
  // end labels (text ink; a short colored tick carries identity)
  const ends = [{ y: Y(interp(C.t, C.mine, x1)), text: '我的 ' + pct(interp(C.t, C.mine, x1)), c: css('--s1') }];
  if (SIM) ends.push({ y: Y(interp(C.t, C.similar, x1)), text: '同类 ' + pct(interp(C.t, C.similar, x1)), c: css('--s2') });
  if (ends.length === 2 && Math.abs(ends[0].y - ends[1].y) < 16) { const m = (ends[0].y + ends[1].y) / 2, up = ends[0].y <= ends[1].y ? 0 : 1; ends[up].y = m - 8; ends[1 - up].y = m + 8; }
  for (const e of ends) { sv('line', { x1: ml + pw + 6, x2: ml + pw + 14, y1: e.y, y2: e.y, stroke: e.c, 'stroke-width': 2 }, svg); label(ml + pw + 18, e.y + 4, e.text, { fill: ink }); }
  // crosshair
  const cross = sv('g', { visibility: 'hidden' }, svg);
  const vline = sv('line', { y1: mt, y2: mt + ph, stroke: muted, 'stroke-width': 1 }, cross);
  const dots = [sv('circle', { r: 4.5, fill: css('--s1'), stroke: card, 'stroke-width': 2 }, cross)];
  if (SIM) dots.push(sv('circle', { r: 4.5, fill: css('--s2'), stroke: card, 'stroke-width': 2 }, cross));
  // subtitle track
  const cues = D.segments.filter(s => s.kind === 'cue');
  trk.style.display = cues.length ? '' : 'none';
  const TH = 38; trk.setAttribute('viewBox', `0 0 ${W} ${TH}`); trk.setAttribute('height', TH);
  const tl = sv('text', { x: ml - 8, y: 22, 'font-size': 11, fill: muted, 'text-anchor': 'end' }, trk); tl.textContent = '字幕';
  for (const s of cues) { if (s.a >= x1) continue; const a = X(s.a), b = X(Math.min(s.b, x1));
    sv('rect', { x: a + .5, y: 8, width: Math.max(1, b - a - 1), height: 20, rx: 3, fill: css('--track') }, trk); }
  for (const d of D.drops) { if (d.a >= x1) continue; const a = X(d.a), b = X(Math.min(d.b, x1));
    sv('rect', { x: a + .5, y: 8, width: Math.max(2, b - a - 1), height: 20, rx: 3, fill: 'none', stroke: ink, 'stroke-width': 1.5, 'stroke-dasharray': d.kind === 'cue' ? '' : '3 2' }, trk);
    if (b - a > 16) { const n = sv('text', { x: (a + b) / 2, y: 22, 'font-size': 11, 'font-weight': 650, fill: ink, 'text-anchor': 'middle' }, trk); n.textContent = d.rank; } }
  const keep = state && state.idx;
  state = { X, Y, x1, ml, pw, W, cross, vline, dots, mt, idx: null };
  if (keep != null) show(keep);
}

const tip = $('tip');
function idxAt(clientX) {
  const r = $('chart').getBoundingClientRect(), s = state;
  const t = Math.min(s.x1, Math.max(0, (clientX - r.left - s.ml) / s.pw * s.x1));
  let best = 0; for (let i = 1; i < C.t.length; i++) if (Math.abs(C.t[i] - t) < Math.abs(C.t[best] - t)) best = i;
  return best;
}
function show(i) {
  const s = state; if (C.t[i] > s.x1) i = C.t.findLastIndex(t => t <= s.x1);
  s.idx = i; const t = C.t[i], x = s.X(t);
  s.cross.setAttribute('visibility', 'visible'); s.vline.setAttribute('x1', x); s.vline.setAttribute('x2', x);
  s.dots[0].setAttribute('cx', x); s.dots[0].setAttribute('cy', s.Y(C.mine[i]));
  if (SIM) { s.dots[1].setAttribute('cx', x); s.dots[1].setAttribute('cy', s.Y(C.similar[i])); }
  tip.replaceChildren();
  const ch = chapAt(t); const head = hd('div', 't', clock(t), tip); if (ch) hd('span', 'ch', ' · ' + ch, head);
  const row = (name, v, c, extra) => { const r = hd('div', 'row', null, tip); const a = hd('span', null, name, r); a.style.setProperty('--c', c); hd('span', null, pct(v) + (extra || ''), r); };
  row('我的', C.mine[i], 'var(--s1)', `（约 ${ppl(C.mine[i] * P)} 人）`);
  if (SIM) row('同类作者', C.similar[i], 'var(--s2)');
  const sg = segAt(t); if (sg && (sg.kind === 'cue' || D.segments.some(q => q.kind === 'cue'))) hd('div', 'sub', sg.text ? '「' + sg.text + '」' : '（没有字幕）', tip);
  tip.style.display = 'block';
  const left = x + 16 + tip.offsetWidth > s.W ? x - 16 - tip.offsetWidth : x + 16;
  tip.style.transform = `translate(${Math.max(0, left)}px, ${s.mt + 6}px)`;
}
function hide() { if (!state) return; state.cross.setAttribute('visibility', 'hidden'); tip.style.display = 'none'; state.idx = null; }
for (const id of ['chart', 'track']) { const e = $(id); e.addEventListener('pointermove', ev => show(idxAt(ev.clientX))); e.addEventListener('pointerleave', hide); }
$('chart').addEventListener('keydown', ev => { if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return; ev.preventDefault();
  const i = state.idx == null ? 0 : Math.max(0, Math.min(C.t.length - 1, state.idx + (ev.key === 'ArrowRight' ? 1 : -1))); show(i); });
$('chart').addEventListener('blur', hide);
new ResizeObserver(() => draw()).observe($('plot'));
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', draw);

// cards
function card(parent, o) {
  const e = hd('div', 'drop', null, parent);
  if (o.strip && o.strip.length) { const f = hd('div', 'strip', null, e);
    for (const s of o.strip) { const fig = hd('figure', null, null, f); const im = hd('img', null, null, fig); im.src = s.src; im.alt = clock(s.t); hd('figcaption', null, clock(s.t), fig); } }
  else if (o.frame) { const im = hd('img', null, null, e); im.src = o.frame; im.alt = o.alt || ''; im.loading = 'lazy'; } else hd('div', 'noimg', null, e);
  const b = hd('div', null, null, e), h = hd('div', 'head', null, b);
  if (o.rank != null) hd('span', 'badge', o.rank, h);
  hd('span', null, o.when, h); if (o.conf) hd('span', 'conf', o.conf, h);
  hd('div', 'line', o.line, b); hd('div', 'why', o.why, b); if (o.ctx) hd('div', 'ctx', o.ctx, b);
}
card($('opening'), { strip: D.opening.frames, when: '0:00–' + clock(D.opening.b), line: '信息流里的去留', why: D.opening.why + '这一段看的是封面、第一帧和第一句话。' });
if (!D.drops.length) hd('p', 'hint', '没有找到比同类作者明显多走人的段落。', $('drops'));
for (const d of D.drops) card($('drops'), { rank: d.rank, frame: d.frame, alt: d.window, when: d.window, conf: d.confidence,
  line: d.text ? '「' + d.text + '」' : (d.kind === 'gap' ? '（这段没有字幕）' : clock(d.a) + ' 前后'), why: d.why,
  ctx: [d.prev_text && d.kind !== 'cue' ? '上一句「' + d.prev_text + '」' : '', d.chapter ? '章节：' + d.chapter : ''].filter(Boolean).join(' · ') });

// tables
function table(el, head, rows, cls) {
  const tr = hd('tr', null, null, hd('thead', null, null, el)); head.forEach((h, i) => hd('th', cls[i], h, tr));
  const tb = hd('tbody', null, null, el); for (const r of rows) { const row = hd('tr', r.dim ? 'dim' : null, null, tb); r.cells.forEach((c, i) => hd('td', cls[i], c, row)); }
}
const N = 'n';
table($('segtable'), ['#', '时间', '字幕', '章节', '开始时还在看', '走了', SIM ? '同类预期' : '', SIM ? '多走' : ''],
  D.seg_rows.map(r => ({ dim: !r.ranked, cells: [r.rank || '', r.window, r.text || (r.kind === 'gap' ? '（无字幕）' : ''), r.chapter || '',
    pct(r.r_a) + '（' + ppl(r.at_risk) + ' 人）', ppl(r.lost), SIM ? ppl(r.expected) : '', SIM ? (r.excess >= 0 ? '+' : '') + ppl(r.excess) : ''] })),
  [N, '', '', '', N, N, N, N]);
if (!D.chapter_rows.length) $('chapd').style.display = 'none';
else table($('chaptable'), ['章节', '时间', '开始', '结束', '走了', SIM ? '多走' : ''],
  D.chapter_rows.map(r => ({ cells: [r.name, r.window, pct(r.r_a), pct(r.r_b), ppl(r.lost), SIM ? (r.excess >= 0 ? '+' : '') + ppl(r.excess) : ''] })), ['', '', N, N, N, N]);
table($('rawtable'), ['时间', '我的', SIM ? '同类作者' : '', '约剩人数'],
  C.t.map((t, i) => ({ cells: [clock(t), pct(C.mine[i], 2), SIM ? pct(C.similar[i], 2) : '', ppl(C.mine[i] * P)] })), ['', N, N, N]);
$('foot').textContent = __METHOD__;
})();
</script>
</body>
</html>
"""
REPORT_HTML = REPORT_HTML.replace("__METHOD__", json.dumps(METHOD, ensure_ascii=False))


# ------------------------------------------------------------------------------ run --

def load_timeline(args: argparse.Namespace, out: Path) -> dict | None:
    if args.film:
        return film_timeline_cached(Path(args.film), out / "timeline.json", args.step)
    if args.srt:
        cues = parse_srt(Path(args.srt).read_text(encoding="utf-8-sig"))
        return {"cues": cues, "chapters": [], "end": None, "source": "srt"}
    if args.cues:
        return load_cues_json(json.loads(Path(args.cues).read_text(encoding="utf-8")))
    return None


def fetch(creator: Creator, item: str) -> tuple[dict, dict]:
    want = None
    for a in creator.works(limit=400):
        info = work_info(a)
        if (item == "latest" and info["duration"] > 0) or info["id"] == item:
            want = info
            break
    if want is None:
        raise SystemExit(f"在我的作品里没找到 {item}")
    payload = creator.retention(want["id"])
    keep = {k: payload.get(k) for k in ("analysis_trend", "valley_list")}
    return want, keep


def run(args: argparse.Namespace, chrome_factory: Callable[[], Chrome] = Chrome) -> Path:
    item = item_id_from(args.item)
    base = Path(args.out)
    if args.offline:
        out = base / item
        work = json.loads((out / "work.json").read_text(encoding="utf-8"))
        payload = json.loads((out / "retention.json").read_text(encoding="utf-8"))
        fetched_at = work.pop("fetched_at", "")
    else:
        with Creator(chrome_factory()) as cr:
            work, payload = fetch(cr, item)
        fetched_at = dt.datetime.now().isoformat(timespec="minutes")
        out = base / work["id"]
        out.mkdir(parents=True, exist_ok=True)
        (out / "work.json").write_text(json.dumps({**work, "fetched_at": fetched_at}, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "retention.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    curve = load_curve(payload)
    timeline = load_timeline(args, out)
    segs = build_segments(timeline["cues"], curve.end) if timeline and timeline["cues"] else interval_segments(curve)
    an = analyze(curve, work["plays"], segs, (timeline or {}).get("chapters"), args.min_viewers, args.top)

    video = Path(args.video) if args.video else (Path(args.film) / "renders" / "final.mp4" if args.film else None)
    video = video if video and video.exists() else None
    video_len = video_duration(video) if video else None
    frames, frame_files = {}, {}
    if video:
        (out / "frames").mkdir(exist_ok=True)
        def shot(name: str, t: float, width: int = 480) -> str | None:
            jpg = grab_frame(video, t, width)
            if not jpg:
                return None
            (out / "frames" / f"{name}.jpg").write_bytes(jpg)
            frame_files.setdefault(name.split("@")[0], []).append(f"frames/{name}.jpg")
            return "data:image/jpeg;base64," + base64.b64encode(jpg).decode()

        # the swipe-away is decided on the first frames: show what was on screen at 0, 1 and ~2 s
        op = an["opening"]["b"]
        frames["opening"] = [{"t": t, "src": src} for t in (0.0, op / 2, op - 0.1)
                             if (src := shot(f"opening@{t:.1f}", t, 320))]
        for d in an["drops"]:
            src = shot(f"drop-{d['rank']}", (d["a"] + d["b"]) / 2)
            if src:
                frames[f"drop-{d['rank']}"] = src

    warnings = warnings_for(work, curve, an, timeline, video_len)
    if timeline is not None and not timeline["cues"]:
        warnings.append("没读到任何字幕，按曲线自身的时间点排名。")
    data = build_report_data(work, curve, an, segs, timeline, load_valleys(payload), warnings, frames, fetched_at)
    (out / "analysis.json").write_text(json.dumps({k: v for k, v in an.items()}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "report.html").write_text(render_html(data), encoding="utf-8")
    (out / "summary.md").write_text(render_md(data, frame_files), encoding="utf-8")
    return out


def cmd_works(args: argparse.Namespace, chrome_factory: Callable[[], Chrome] = Chrome) -> None:
    with Creator(chrome_factory()) as cr:
        rows = [work_info(a) for a in cr.works(limit=args.limit)]
    print(f"{'作品 id':<20} {'发布':<10} {'时长':>6} {'播放':>8}  标题")
    for w in rows:
        dur = clock(round(w["duration"])) if w["duration"] else "图文"
        print(f"{w['id']:<20} {(w['created'] or '')[:10]:<10} {dur:>6} {w['plays']:>8,}  {clean_title(w['title'])[:40]}")


def cmd_cues(args: argparse.Namespace) -> None:
    tl = extract_film_timeline(Path(args.film), args.step)
    text = json.dumps(tl, ensure_ascii=False, indent=1)
    if args.o:
        Path(args.o).write_text(text, encoding="utf-8")
        print(f"{len(tl['cues'])} 句字幕，{len(tl['chapters'])} 个章节，全长 {tl['end']:.2f} 秒 → {args.o}")
    else:
        print(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="流失点定位器：留存曲线 × 字幕，找出观众在哪一句走的（数据来自创作者中心，经 huashu-chrome 读取）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("works", help="列出我的作品（id、时长、播放），挑一条来分析")
    w.add_argument("--limit", type=int, default=30)

    r = sub.add_parser("run", help="拉一条作品的留存曲线，对上字幕，生成报告")
    r.add_argument("item", help="作品 id、作品链接，或 latest（最新一条视频）")
    src = r.add_mutually_exclusive_group()
    src.add_argument("--film", help="vibe-knowledge-film 工程目录：逐帧读出真实时间的字幕和章节")
    src.add_argument("--srt", help="字幕文件（.srt / .vtt）")
    src.add_argument("--cues", help="字幕 JSON：[{a, b, text}] 或 cues 子命令的输出")
    r.add_argument("--video", help="本地成片，用来截每个流失点的画面（--film 默认用 renders/final.mp4）")
    r.add_argument("--out", default=str(ROOT / "out" / "retention"), help="输出目录（默认 out/retention/<作品 id>/）")
    r.add_argument("--offline", action="store_true", help="不连浏览器，用上次保存的数据重新出报告")
    r.add_argument("--min-viewers", type=float, default=MIN_VIEWERS, help=f"还在看的人少于这个数就不排名（默认 {MIN_VIEWERS}）")
    r.add_argument("--top", type=int, default=TOP, help=f"列出几个流失点（默认 {TOP}）")
    r.add_argument("--step", type=float, default=0.2, help="--film 采样间隔，秒（默认 0.2）")

    c = sub.add_parser("cues", help="只把片子工程的字幕时间轴导出成 JSON")
    c.add_argument("--film", required=True)
    c.add_argument("--step", type=float, default=0.2)
    c.add_argument("-o", help="写到这个文件；不给就打印")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "works":
            cmd_works(args)
        elif args.cmd == "cues":
            cmd_cues(args)
        else:
            out = run(args)
            print(out / "report.html")
            print(out / "summary.md")
    except (BrowserError, RuntimeError, ValueError, FileNotFoundError) as e:
        print(f"出错了：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
