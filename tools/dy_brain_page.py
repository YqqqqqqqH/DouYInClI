"""dy_brain_page: the single-file library page that `dy_brain.py build` writes to out/brain/library.html.

render(items, root, state) returns one self-contained HTML document ("我的抖音收藏 · 第二大脑"): a header
with honest coverage numbers, an instant full-text search over everything a record carries, filters,
a card list and a detail panel (deep-linkable as library.html#<id>). It must work opened straight
from disk, so there is no CDN, no web font and no external script; covers are the local thumbnails
in covers/<id>.jpg, referenced by relative path only when the file exists.

Safety: the records are other people's text. They travel as one JSON blob inside
<script type="application/json"> with every "<", ">", "&", U+2028 and U+2029 escaped, and the page
script only ever puts record text into the DOM through textContent / createTextNode (search hits
are wrapped in <mark> nodes built the same way). Links are emitted only for http(s) URLs.
Standard library only.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import re
from pathlib import Path
from typing import Any

import dy_brain

SAFE_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
HTTP_URL = re.compile(r"https?://[^\s\"'<>\\]+", re.I)
SYNC_CMD = "python tools/dy_brain.py sync"


# --------------------------------------------------------------------- payload --

def _s(v: Any) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _strs(v: Any) -> list[str]:
    return [_s(x) for x in v if x] if isinstance(v, list) else []


def _num(v: Any) -> float | int:
    """A finite number or 0: NaN/Infinity would make the JSON blob unparsable."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return 0
    return v


def _http_url(u: Any) -> str:
    u = _s(u).strip()
    return u if HTTP_URL.fullmatch(u) else ""


def _cover(vid: str, root: Path) -> str:
    """Relative src for the local thumbnail, or "" (the page then draws a placeholder)."""
    if not SAFE_ID.fullmatch(vid):
        return ""
    return f"covers/{vid}.jpg" if (root / "covers" / f"{vid}.jpg").is_file() else ""


def page_item(it: dict, root: Path) -> dict:
    """One record trimmed to what the page shows (no sec_uid, cover_url, smartdoc_version...)."""
    vid = _s(it.get("id"))
    author = it.get("author") if isinstance(it.get("author"), dict) else {}
    stats = it.get("stats") if isinstance(it.get("stats"), dict) else {}
    followers = author.get("followers")
    chapters = []
    for c in it.get("chapters") or []:
        if not isinstance(c, dict):
            continue
        chapters.append({"t": _num(c.get("t")), "title": _s(c.get("title")), "detail": _s(c.get("detail")),
                         "points": [{"title": _s(p.get("title")), "detail": _s(p.get("detail"))}
                                    for p in c.get("points") or [] if isinstance(p, dict)]})
    return {
        "id": vid,
        "url": _http_url(it.get("url")),
        "kind": "note" if it.get("kind") == "note" else "video",
        "title": _s(it.get("title")).strip() or _s(it.get("desc")).strip()[:40] or vid,
        "desc": _s(it.get("desc")),
        "hashtags": _strs(it.get("hashtags")),
        "tags": _strs(it.get("tags")),
        "author": {"nickname": _s(author.get("nickname")),
                   "followers": None if followers is None else _num(followers)},
        "created": _s(it.get("created")),
        "duration": _num(it.get("duration")),
        "stats": {k: _num(stats.get(k)) for k in ("digg", "comment", "collect", "share")},
        "summary": _s(it.get("summary")),
        "chapters": chapters,
        "chapter_source": _s(it.get("chapter_source")) if chapters else "",
        "smartdoc": _s(it.get("smartdoc")),
        "comments": [{"text": _s(c.get("text")), "digg": _num(c.get("digg"))}
                     for c in it.get("comments") or [] if isinstance(c, dict) and c.get("text")],
        "sources": _strs(it.get("sources")),
        "level": dy_brain.text_level(it),
        "cover": _cover(vid, root),
    }


def script_json(obj: Any) -> str:
    """JSON that is safe inside <script type="application/json">: no "<" can close the element and
    no raw U+2028/2029 can trip a JS parser. All of these only ever occur inside JSON strings."""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


# ---------------------------------------------------------------------- header --

def _when(s: Any) -> str:
    s = _s(s)
    try:
        return dt.datetime.fromisoformat(s).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return s


def _header(rows: list[dict], state: dict) -> str:
    e = html.escape
    n = len(rows)
    bits = [f"{n} 条收藏"]
    if state.get("last_sync"):
        bits.append(f"上次同步 {_when(state['last_sync'])}")
    missing = len(state.get("missing") or [])
    if missing:
        bits.append(f"另有 {missing} 条已失效（删除或设为私密）")
    out = ['<header class="top"><div class="wrap">',
           '<h1>我的抖音收藏 <span class="h1sub">· 第二大脑</span></h1>',
           f'<p class="sub">{e(" · ".join(bits))}</p>']
    if n:
        counts = {k: sum(r["level"] == k for r in rows) for k in dy_brain.LEVEL_LABEL}
        hints = {"smartdoc": "抖音为少数视频生成的整篇 AI 文稿，另含摘要和章节",
                 "chapters": "抖音 AI 生成的一段摘要和分段章节",
                 "caption": "抖音没有给出 AI 文本，只能搜到标题、话题和简介"}
        segs = "".join(f'<span class="seg lv-{k}" style="flex-grow:{v}"></span>' for k, v in counts.items() if v)
        legend = "".join(
            f'<button type="button" class="lvbtn" data-level="{e(k)}" aria-pressed="false" title="{e(hints[k])}">'
            f'<i class="sw lv-{k}"></i>{e(label)} <b>{counts[k]}</b></button>'
            for k, label in dy_brain.LEVEL_LABEL.items())
        out += ['<div class="cov" role="group" aria-label="每条收藏有多少文本（点一下只看这一档）">',
                f'<div class="covbar" aria-hidden="true">{segs}</div>',
                f'<div class="legend">{legend}</div></div>',
                '<p class="note">摘要、章节和智能文稿都是抖音的 AI 生成的，不是逐字稿；引用前请回原视频核对。</p>']
    out.append("</div></header>")
    return "".join(out)


_TOOLBAR = """<div class="bar" id="bar"><div class="wrap">
<div class="search"><span class="glass" aria-hidden="true"></span>
<input id="q" type="search" autocomplete="off" spellcheck="false" enterkeyhint="search"
 placeholder="搜索标题、话题、作者、摘要、章节、文稿、评论" aria-label="搜索收藏（按 / 键聚焦）">
<kbd class="slash" aria-hidden="true">/</kbd></div>
<div class="filters" role="group" aria-label="筛选和排序">
<select id="f-level" aria-label="文本程度"></select>
<select id="f-tag" aria-label="分类"></select>
<select id="f-author" aria-label="作者"></select>
<select id="f-kind" aria-label="类型"></select>
<select id="f-sort" aria-label="排序"><option value="default">收藏顺序</option><option value="digg">点赞最多</option><option value="duration">时长最长</option></select>
<button id="reset" class="reset" type="button" hidden>清除筛选</button>
<span id="count" class="count" aria-live="polite"></span>
</div></div></div>
<main class="wrap" id="main">
<p id="notice" class="notice" hidden></p>
<ol id="list" class="list"></ol>
<div id="empty" class="empty" hidden></div>
</main>"""

_DETAIL = """<aside id="detail" class="detail" hidden aria-labelledby="dtitle">
<div class="dbar">
<button type="button" class="ibtn" id="dprev" aria-label="上一条（K）" title="上一条（K）">&#8249;</button>
<button type="button" class="ibtn" id="dnext" aria-label="下一条（J）" title="下一条（J）">&#8250;</button>
<span class="dpos" id="dpos"></span>
<button type="button" class="ibtn" id="dclose" aria-label="关闭（Esc）" title="关闭（Esc）">&#215;</button>
</div>
<div class="dbody" id="dbody"></div>
</aside>"""

_EMPTY_LIBRARY = f"""<main class="wrap"><div class="emptylib">
<h2>收藏夹还是空的</h2>
<p>先在 Chrome 里登录 www.douyin.com，然后在仓库根目录运行：</p>
<pre><code>{html.escape(SYNC_CMD)}</code></pre>
<p>同步完会自动重新生成这个页面；以后再跑 sync 只会取新收藏的视频。</p>
</div></main>"""


def render(items: list[dict], root: Path, state: dict) -> str:
    """The whole library page as one HTML string (written by dy_brain.build to root/library.html)."""
    root = Path(root)
    state = state if isinstance(state, dict) else {}
    rows, seen = [], set()
    for it in items or []:
        if not isinstance(it, dict) or not it.get("id") or _s(it["id"]) in seen:
            continue
        seen.add(_s(it["id"]))
        rows.append(page_item(it, root))
    payload = {"items": rows, "levels": dict(dy_brain.LEVEL_LABEL),
               "weights": [[k, w] for k, w in dy_brain.FIELD_WEIGHTS]}
    generated = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    body = (_TOOLBAR if rows else _EMPTY_LIBRARY)
    footer = (f'<footer class="wrap foot">由 <code>python tools/dy_brain.py build</code> 生成于 {generated}'
              ' · 数据只在这台电脑上' + (' · 按 <kbd>/</kbd> 搜索，<kbd>Esc</kbd> 关闭详情，<kbd>J</kbd> <kbd>K</kbd> 上下条'
                                     if rows else '') + '</footer>')
    return "".join([
        _HEAD, '<div class="col" id="col">', _header(rows, state), body, footer, "</div>",
        _DETAIL if rows else "",
        '<noscript><p class="wrap">这个页面需要 JavaScript 才能搜索和浏览。</p></noscript>',
        '<script type="application/json" id="data">', script_json(payload), "</script>",
        "<script>", _JS, "</script></body></html>\n",
    ])


# ------------------------------------------------------------------- template --

_HEAD = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file: data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<title>我的抖音收藏 · 第二大脑</title>
<style>""" + r"""
:root{color-scheme:light dark;--pw:min(620px,48vw);
 --bg:#f6f5f2;--panel:#fff;--sunk:#eeede9;--ink:#1d1e20;--ink2:#3f4348;--mut:#5c6066;--hair:#e3e1dc;--hair2:#cfccc5;
 --acc:#2a55c4;--acc-soft:#e8eefc;--on-acc:#fff;--mark:#ffe08a;--markink:#1d1e20;--barbg:rgba(246,245,242,.92);--panelbar:rgba(255,255,255,.94);
 --doc:#2e9c5c;--chap:#4b74d8;--cap:#bcbab4;
 --doc-bg:#e2f3e8;--doc-ink:#1d6b3e;--chap-bg:#e7eefc;--chap-ink:#2a4ea8;--cap-bg:#efeeea;--cap-ink:#5c6066;
 --ph-l:90%;--ph-s:50%;--ph-il:32%;--shadow:0 1px 2px rgba(20,20,20,.04)}
@media (prefers-color-scheme:dark){:root{
 --bg:#121315;--panel:#1a1c1f;--sunk:#24272b;--ink:#e8e9eb;--ink2:#c6cad0;--mut:#a3a8af;--hair:#2b2e33;--hair2:#3b3f45;
 --acc:#8fb1ff;--acc-soft:#1f2b47;--on-acc:#0d1424;--mark:#6b5a14;--markink:#fff4c8;--barbg:rgba(18,19,21,.92);--panelbar:rgba(26,28,31,.94);
 --doc:#46b878;--chap:#6e93ee;--cap:#5a5e65;
 --doc-bg:#183626;--doc-ink:#8edbb0;--chap-bg:#1d2a48;--chap-ink:#a9c1ff;--cap-bg:#272a2e;--cap-ink:#b3b7bd;
 --ph-l:24%;--ph-s:28%;--ph-il:80%;--shadow:none}}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%;scroll-padding-top:130px}
body{margin:0;background:var(--bg);color:var(--ink);font:15.5px/1.65 system-ui,-apple-system,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC","Source Han Sans SC",sans-serif;overflow-wrap:anywhere}
a{color:var(--acc)}
button,input,select{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
code,kbd,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
kbd{font-size:.85em;padding:0 5px;border:1px solid var(--hair2);border-bottom-width:2px;border-radius:5px;background:var(--panel);color:var(--mut)}
mark{background:var(--mark);color:var(--markink);border-radius:3px;padding:0 1px}
.wrap{max-width:820px;margin:0 auto;padding:0 20px}

/* header */
.top{padding:34px 0 14px}
h1{margin:0;font-size:28px;line-height:1.25;letter-spacing:-.01em;font-weight:700}
.h1sub{color:var(--mut);font-weight:500}
.sub{margin:6px 0 0;color:var(--mut);font-size:14px}
.cov{margin-top:18px}
.covbar{display:flex;gap:2px;height:8px;border-radius:99px;overflow:hidden;background:var(--sunk)}
.seg{min-width:6px}
.seg.lv-smartdoc,.sw.lv-smartdoc{background:var(--doc)}
.seg.lv-chapters,.sw.lv-chapters{background:var(--chap)}
.seg.lv-caption,.sw.lv-caption{background:var(--cap)}
.legend{display:flex;flex-wrap:wrap;gap:4px 6px;margin:8px 0 0 -8px}
.lvbtn{display:inline-flex;align-items:center;gap:7px;border:1px solid transparent;background:none;border-radius:8px;padding:3px 8px;font-size:13.5px;color:var(--ink2);cursor:pointer}
.lvbtn:hover{background:var(--sunk)}
.lvbtn[aria-pressed="true"]{border-color:var(--hair2);background:var(--panel)}
.lvbtn b{font-weight:600;color:var(--ink);font-variant-numeric:tabular-nums}
.sw{width:10px;height:10px;border-radius:3px;flex:none}
.note{margin:10px 0 0;font-size:13px;color:var(--mut)}

/* toolbar */
.bar{position:sticky;top:0;z-index:10;background:var(--barbg);-webkit-backdrop-filter:saturate(1.3) blur(10px);backdrop-filter:saturate(1.3) blur(10px);border-bottom:1px solid var(--hair);padding:12px 0 10px}
.search{position:relative}
.search input{width:100%;font-size:16px;padding:10px 44px 10px 40px;border-radius:12px;border:1px solid var(--hair2);background:var(--panel);outline-offset:0}
.search input::placeholder{color:var(--mut);opacity:1}
.search input:focus{border-color:var(--acc)}
.glass{position:absolute;left:15px;top:50%;width:13px;height:13px;margin-top:-8px;border:2px solid var(--mut);border-radius:50%;pointer-events:none}
.glass::after{content:"";position:absolute;width:2px;height:6px;background:var(--mut);right:-3px;bottom:-5px;transform:rotate(-45deg);border-radius:1px}
.slash{position:absolute;right:12px;top:50%;transform:translateY(-50%);pointer-events:none}
.search input:focus~.slash,.search input:not(:placeholder-shown)~.slash{display:none}
@media (hover:none){.slash{display:none}}
.filters{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:10px}
.filters select{appearance:none;-webkit-appearance:none;font-size:14px;max-width:190px;padding:5px 28px 5px 10px;border-radius:9px;border:1px solid var(--hair2);background-color:var(--panel);cursor:pointer;
 background-image:linear-gradient(45deg,transparent 50%,var(--mut) 50%),linear-gradient(135deg,var(--mut) 50%,transparent 50%);
 background-position:calc(100% - 15px) 55%,calc(100% - 10px) 55%;background-size:5px 5px;background-repeat:no-repeat;text-overflow:ellipsis}
.filters select.on{border-color:var(--acc);color:var(--acc);background-color:var(--acc-soft)}
.reset{flex:none;white-space:nowrap;border:0;background:none;color:var(--acc);font-size:14px;cursor:pointer;padding:5px 4px;text-decoration:underline;text-underline-offset:3px}
.count{flex:none;margin-left:auto;font-size:13.5px;color:var(--mut);font-variant-numeric:tabular-nums;white-space:nowrap}

/* list */
main{padding-top:16px;padding-bottom:20px;min-height:40vh}
.notice{margin:0 0 12px;font-size:14px;color:var(--ink2);background:var(--sunk);border-radius:10px;padding:8px 12px}
.list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:10px}
.card{display:flex;gap:14px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--hair);color:inherit;text-decoration:none;box-shadow:var(--shadow);transition:border-color .15s}
.card:hover{border-color:var(--hair2)}
.card[aria-current="true"]{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc) inset}
.thumb{position:relative;flex:none;width:128px;aspect-ratio:4/3;align-self:flex-start;border-radius:10px;overflow:hidden;background:var(--sunk)}
.thumb img,.dcover img{display:block;width:100%;height:100%;object-fit:cover}
.ph{display:grid;place-items:center;width:100%;height:100%;font-size:34px;font-weight:600;line-height:1;
 background:hsl(var(--h,210) var(--ph-s) var(--ph-l));color:hsl(var(--h,210) 35% var(--ph-il))}
.dur{position:absolute;right:6px;bottom:6px;font-size:11.5px;line-height:1.5;font-variant-numeric:tabular-nums;padding:0 6px;border-radius:6px;background:rgba(0,0,0,.66);color:#fff}
.cbody{min-width:0;flex:1;display:flex;flex-direction:column;gap:4px}
.ctitle{margin:0;font-size:16px;line-height:1.45;font-weight:600;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.cmeta{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;font-size:13px;color:var(--mut)}
.cauthor{color:var(--ink2);max-width:14em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cstat{font-variant-numeric:tabular-nums;white-space:nowrap}
.csnip{margin:2px 0 0;font-size:13.5px;line-height:1.6;color:var(--ink2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.csnip.tagsline{color:var(--mut)}
.slabel{display:inline-block;font-size:12px;font-weight:600;color:var(--acc);margin-right:6px}
.badge{display:inline-block;font-size:12px;line-height:1.6;padding:0 7px;border-radius:99px;font-weight:600;white-space:nowrap}
.badge.lv-smartdoc{background:var(--doc-bg);color:var(--doc-ink)}
.badge.lv-chapters{background:var(--chap-bg);color:var(--chap-ink)}
.badge.lv-caption{background:var(--cap-bg);color:var(--cap-ink);font-weight:500}
.empty{text-align:center;padding:48px 16px;color:var(--mut)}
.empty strong{display:block;color:var(--ink);font-size:17px;margin-bottom:6px}
.empty button{margin-top:14px}
.btn{border:1px solid var(--hair2);background:var(--panel);border-radius:10px;padding:7px 14px;cursor:pointer}
.btn:hover{border-color:var(--acc);color:var(--acc)}
.emptylib{margin:24px 0 40px;padding:28px;border-radius:16px;background:var(--panel);border:1px solid var(--hair)}
.emptylib h2{margin:0 0 8px;font-size:20px}
.emptylib p{margin:8px 0;color:var(--ink2)}
.emptylib pre{margin:12px 0;padding:12px 14px;border-radius:10px;background:var(--sunk);overflow-x:auto;font-size:14.5px}
.foot{padding-top:10px;padding-bottom:40px;font-size:12.5px;color:var(--mut)}
.foot code{font-size:.95em}

/* detail */
.detail{position:fixed;top:0;right:0;bottom:0;width:var(--pw);z-index:20;background:var(--panel);border-left:1px solid var(--hair);overflow-y:auto;overscroll-behavior:contain;box-shadow:-10px 0 30px rgba(0,0,0,.07);animation:slidein .18s ease-out}
@keyframes slidein{from{transform:translateX(14px)}}
.dbar{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:6px;padding:10px 16px;background:var(--panelbar);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border-bottom:1px solid var(--hair)}
.dpos{flex:1;font-size:13px;color:var(--mut);font-variant-numeric:tabular-nums;padding-left:4px}
.ibtn{width:36px;height:36px;flex:none;display:grid;place-items:center;border-radius:10px;border:1px solid var(--hair);background:var(--panel);font-size:22px;line-height:1;cursor:pointer;color:var(--ink2)}
.ibtn:hover:not(:disabled){border-color:var(--hair2);color:var(--ink)}
.ibtn:disabled{opacity:.35;cursor:default}
.dbody{padding:20px 24px 48px}
.dhead{display:grid;grid-template-columns:168px 1fr;gap:16px;align-items:start}
.dcover{position:relative;width:100%;aspect-ratio:4/3;border-radius:12px;overflow:hidden;background:var(--sunk)}
.dcover .ph{font-size:52px}
.dtitle{margin:0;font-size:20px;line-height:1.45;font-weight:700;outline:none}
.dtitle:focus-visible{outline:2px solid var(--acc);outline-offset:4px;border-radius:4px}
.dbadges{margin-top:8px;display:flex;flex-wrap:wrap;gap:6px}
.dby{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;margin-top:14px;font-size:14px;color:var(--mut)}
.linkbtn{border:0;background:none;padding:0;color:var(--acc);font-weight:600;cursor:pointer;text-align:left}
.linkbtn:hover{text-decoration:underline;text-underline-offset:3px}
.dstats{display:flex;flex-wrap:wrap;gap:6px 26px;margin-top:14px}
.stat b{display:block;font-size:18px;line-height:1.3;font-variant-numeric:tabular-nums}
.stat span{font-size:12.5px;color:var(--mut)}
.open{display:inline-flex;align-items:center;gap:6px;margin-top:16px;padding:8px 16px;border-radius:10px;background:var(--acc);color:var(--on-acc);font-weight:600;text-decoration:none}
.open:hover{filter:brightness(1.08)}
.sec{margin-top:28px}
.sec>h3{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:0 0 10px;font-size:13px;letter-spacing:.06em;color:var(--mut);font-weight:600}
.ai{font-size:11.5px;letter-spacing:0;padding:0 7px;line-height:1.7;border-radius:99px;background:var(--acc-soft);color:var(--acc);font-weight:600}
.hint{font-size:12.5px;letter-spacing:0;color:var(--mut);font-weight:400}
.prose{margin:0;white-space:pre-line}
.quiet{margin:0;padding:12px 14px;border-radius:10px;background:var(--sunk);color:var(--ink2);font-size:14px}
.tl{list-style:none;margin:0;padding:0}
.tl>li{position:relative;margin-left:6px;padding:0 0 18px 22px;border-left:2px solid var(--hair)}
.tl>li:last-child{border-left-color:transparent;padding-bottom:0}
.tl>li::before{content:"";position:absolute;left:-7px;top:6px;width:12px;height:12px;border-radius:50%;background:var(--panel);border:2px solid var(--chap)}
.tlh{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 10px}
.ts{font:600 12.5px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--acc);background:var(--acc-soft);padding:0 7px;border-radius:6px;font-variant-numeric:tabular-nums}
.tlt{font-weight:600}
.tld{margin:4px 0 0;color:var(--ink2)}
.pts{margin:8px 0 0;padding-left:18px;list-style:disc}
.pts li{margin:6px 0}
.pts li::marker{color:var(--mut)}
.pts p{margin:2px 0 0;color:var(--ink2);font-size:14.5px;white-space:pre-line}
.md{line-height:1.8}
.md h4,.md h5{margin:22px 0 6px;line-height:1.45}
.md>:first-child{margin-top:0}
.md .mh1{font-size:18px}.md .mh2{font-size:17px}.md .mh3{font-size:16px}.md .mh4{font-size:15px;color:var(--ink2)}
.md p{margin:0 0 10px}
.md ul,.md ol{margin:4px 0 12px;padding-left:22px}
.md li{margin:3px 0}
.md li>ul,.md li>ol{margin:2px 0 4px}
.md code{font-size:.88em;background:var(--sunk);padding:1px 5px;border-radius:5px}
.md blockquote{margin:0 0 10px;padding:2px 12px;border-left:3px solid var(--hair2);color:var(--ink2)}
.md hr{border:0;border-top:1px solid var(--hair);margin:16px 0}
.cmts{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.cmts li{background:var(--sunk);border-radius:10px;padding:8px 12px;white-space:pre-line}
.cd{display:block;font-size:12px;color:var(--mut);white-space:normal}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{border:1px solid var(--hair2);background:transparent;border-radius:99px;padding:2px 11px;font-size:13.5px;cursor:pointer;color:var(--ink2)}
.chip.tag{background:var(--sunk);border-color:transparent}
.chip:hover{border-color:var(--acc);color:var(--acc)}
.dfoot{margin-top:30px;padding-top:14px;border-top:1px solid var(--hair);font-size:12.5px;color:var(--mut)}

/* wide: the detail is a side panel and the list makes room for it */
@media (min-width:960px){
 body.detail-open .col{margin-right:var(--pw)}
 body.detail-open .thumb{width:108px}
}
/* narrow: the detail covers the page */
@media (max-width:959px){
 .detail{left:0;width:auto;border-left:0;box-shadow:none}
 body.detail-open{overflow:hidden}
}
@media (max-width:620px){
 .wrap{padding:0 14px}
 .top{padding-top:22px}
 h1{font-size:23px}
 .filters{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;margin:10px -14px 0;padding:2px 14px}
 .filters::-webkit-scrollbar{display:none}
 .filters select{flex:none;max-width:150px}
 .count{order:-1;margin-left:0}
 .card{gap:12px;padding:10px}
 .thumb{width:96px}
 .ctitle{font-size:15px}
 .dbody{padding:16px 16px 40px}
 .dhead{grid-template-columns:112px 1fr;gap:12px}
 .dtitle{font-size:18px}
 .dcover .ph{font-size:38px}
}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
"""

_JS = r"""
(() => {
'use strict';
const DATA = JSON.parse(document.getElementById('data').textContent);
const ITEMS = DATA.items || [];
if (!ITEMS.length) return;
const LEVELS = DATA.levels || {};
const WEIGHTS = DATA.weights || [];
const KEYS = WEIGHTS.map(w => w[0]);
const SHORT = {smartdoc: '智能文稿', chapters: 'AI 摘要', caption: '仅标题简介'};
const FIELD = {title: '标题', hashtags: '话题', tags: '分类', author: '作者', summary: '摘要',
  chapters: '章节', smartdoc: '智能文稿', desc: '简介', comments: '评论'};
const $ = id => document.getElementById(id);
const BY_ID = new Map(ITEMS.map(it => [it.id, it]));

// ---- DOM helpers: record text only ever goes in through textContent / text nodes
function h(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null && text !== '') el.textContent = String(text);
  return el;
}
function escRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
function termsRe(terms) {
  const t = [...new Set(terms)].filter(Boolean).sort((a, b) => b.length - a.length);
  return t.length ? new RegExp(t.map(escRe).join('|'), 'gi') : null;
}
function found(re, s) { re.lastIndex = 0; return re.test(s); }
// Append `text` to `el`, wrapping every match of `re` in a <mark> node.
function put(el, text, re) {
  text = String(text == null ? '' : text);
  if (!re) { el.appendChild(document.createTextNode(text)); return el; }
  re.lastIndex = 0;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (!m[0]) { re.lastIndex++; continue; }
    if (m.index > last) el.appendChild(document.createTextNode(text.slice(last, m.index)));
    el.appendChild(h('mark', '', m[0]));
    last = m.index + m[0].length;
  }
  if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
  return el;
}
function safeUrl(u) { return typeof u === 'string' && /^https?:\/\/[^\s"'<>\\]+$/i.test(u); }

// ---- formatting
const pad = n => String(n).padStart(2, '0');
function clock(t) {
  const s = Math.round(Number(t) || 0), hh = Math.floor(s / 3600), mm = Math.floor(s % 3600 / 60);
  return hh ? `${hh}:${pad(mm)}:${pad(s % 60)}` : `${mm}:${pad(s % 60)}`;
}
function compact(n) {
  n = Number(n) || 0;
  const f = (v, unit) => (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + unit;
  if (n >= 1e8) return f(n / 1e8, '亿');
  if (n >= 1e4) return f(n / 1e4, '万');
  return String(n);
}
function lengthOf(it) { return it.kind === 'note' ? '图文' : (it.duration ? clock(it.duration) : ''); }
function hue(s) { let x = 7; for (const ch of String(s)) x = (x * 31 + ch.codePointAt(0)) >>> 0; return x % 360; }
function firstChar(s) { const m = String(s).match(/[\p{L}\p{N}]/u); return m ? m[0] : '·'; }

// ---- search index (fields and weights mirror dy_brain.fields_of / FIELD_WEIGHTS)
function plainMd(s) { return s.replace(/^\s{0,3}#{1,6}\s+/gm, '').replace(/\*\*|__|`/g, ''); }
// "#" + U+2060 WORD JOINER, so a line never breaks between the "#" and a Chinese hashtag
const hashtagLine = tags => tags.map(t => '#\u2060' + t).join(' ');
const IDX = ITEMS.map((it, order) => {
  const chap = it.chapters.map(c => [c.title, c.detail].concat(c.points.map(p => p.title + ' ' + p.detail))
    .filter(s => s && s.trim()).join(' '));
  const f = {
    title: it.title, hashtags: hashtagLine(it.hashtags), tags: it.tags.join(' '),
    author: it.author.nickname, summary: it.summary, chapters: chap.join('\n'), smartdoc: plainMd(it.smartdoc),
    desc: it.desc, comments: it.comments.map(c => c.text).join('\n'),
  };
  const low = {};
  for (const k of KEYS) low[k] = (f[k] || '').toLowerCase();
  return {it, order, f, low, chap, grams: null};
});
function parseQuery(q) {
  return q.trim().split(/\s+/).map(t => t.replace(/^#+/, '').toLowerCase()).filter(Boolean);
}
function occurrences(hay, t) {
  let n = 0, i = hay.indexOf(t);
  while (i >= 0 && n < 5) { n++; i = hay.indexOf(t, i + t.length); }
  return n;
}
// Every term must occur somewhere; score like dy_brain.search: weight x (1 + min(hits, 5) / 5) per field.
function literal(x, terms) {
  for (const t of terms) if (!KEYS.some(k => x.low[k].includes(t))) return null;
  let score = 0; const where = [];
  for (const [k, w] of WEIGHTS) {
    let n = 0;
    for (const t of terms) n += occurrences(x.low[k], t);
    if (n) { score += w * (1 + Math.min(n, 5) / 5); where.push(k); }
  }
  return {score, where, re: null};
}
function bigrams(s) {
  s = s.toLowerCase().replace(/\s+/g, '');
  const out = new Set();
  for (let i = 0; i < s.length - 1; i++) out.add(s.slice(i, i + 2));
  if (!out.size && s) out.add(s);
  return out;
}
// No literal hit anywhere: like dy_brain.search, accept a field that holds half of the query's bigrams.
function fuzzy(x, qg) {
  if (!x.grams) { x.grams = {}; for (const k of KEYS) x.grams[k] = bigrams(x.f[k] || ''); }
  let best = null;
  for (const [k, w] of WEIGHTS) {
    if (!x.f[k]) continue;
    const shared = [...qg].filter(g => x.grams[k].has(g));
    const r = shared.length / qg.size;
    if (r >= 0.5 && (!best || r * w / 2 > best.score)) best = {score: r * w / 2, where: [k], re: termsRe(shared)};
  }
  return best;
}
function cut(text, re, before = 24, width = 96) {
  re.lastIndex = 0;
  const m = re.exec(text);
  let a = Math.max(0, (m ? m.index : 0) - before), b = Math.min(text.length, a + width);
  if (b - a < width) a = Math.max(0, b - width);
  if (a > 0 && /[\uDC00-\uDFFF]/.test(text[a])) a--;
  if (b < text.length && /[\uD800-\uDBFF]/.test(text[b - 1])) b++;
  return (a ? '…' : '') + text.slice(a, b).replace(/\s+/g, ' ').trim() + (b < text.length ? '…' : '');
}
// The snippet comes from the best matching field the card does not already show.
function snippetOf(x, where, re) {
  for (const k of where) {
    if (k === 'title' || k === 'author') continue;
    if (k === 'chapters') {
      for (let i = 0; i < x.chap.length; i++) {
        if (found(re, x.chap[i])) return {label: '章节 ' + clock(x.it.chapters[i].t), text: cut(x.chap[i], re)};
      }
    }
    if (x.f[k] && found(re, x.f[k])) return {label: FIELD[k], text: cut(x.f[k], re)};
  }
  return null;
}

// ---- controls
const search = $('q'), list = $('list'), countEl = $('count'), notice = $('notice'), empty = $('empty');
const sel = {level: $('f-level'), tag: $('f-tag'), author: $('f-author'), kind: $('f-kind'), sort: $('f-sort')};
const state = {q: '', level: '', tag: '', author: '', kind: '', sort: 'default'};
function tally(values) {
  const m = new Map();
  for (const v of values) if (v) m.set(v, (m.get(v) || 0) + 1);
  return [...m].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
}
function fill(select, allLabel, pairs) {
  select.replaceChildren(new Option(allLabel, ''));
  for (const [value, label] of pairs) select.append(new Option(label, value));
}
const levelCount = new Map(tally(ITEMS.map(it => it.level)));
fill(sel.level, '全部文本', Object.keys(LEVELS).filter(k => levelCount.get(k))
  .map(k => [k, `${LEVELS[k]}（${levelCount.get(k)}）`]));
const tagCounts = tally(ITEMS.flatMap(it => [...new Set(it.tags)]));
fill(sel.tag, '全部分类', tagCounts.filter(([, n]) => n >= 2).slice(0, 16).map(([t, n]) => [t, `${t}（${n}）`]));
const authorCounts = new Map(tally(ITEMS.map(it => it.author.nickname)));
fill(sel.author, '全部作者', [...authorCounts].filter(([, n]) => n >= 2).map(([a, n]) => [a, `${a}（${n}）`]));
const kindCount = new Map(tally(ITEMS.map(it => it.kind)));
fill(sel.kind, '视频和图文', [['video', `视频（${kindCount.get('video') || 0}）`], ['note', `图文（${kindCount.get('note') || 0}）`]]);
if (sel.author.options.length < 2) sel.author.hidden = true;
if (sel.tag.options.length < 2) sel.tag.hidden = true;
const levelButtons = [...document.querySelectorAll('.lvbtn')];

function ensureOption(select, value) {
  if (![...select.options].some(o => o.value === value)) select.append(new Option(value, value));
}
function setFilter(name, value) {
  if (name === 'tag' || name === 'author') ensureOption(sel[name], value);
  state[name] = value; sel[name].value = value; apply();
}
function setQuery(q) { search.value = q; state.q = q; apply(); }
function resetAll() {
  for (const k of ['level', 'tag', 'author', 'kind']) { state[k] = ''; sel[k].value = ''; }
  state.sort = 'default'; sel.sort.value = 'default';
  setQuery('');
}

for (const [name, select] of Object.entries(sel)) {
  select.addEventListener('change', () => { state[name] = select.value; apply(); });
}
for (const b of levelButtons) {
  b.addEventListener('click', () => setFilter('level', state.level === b.dataset.level ? '' : b.dataset.level));
}
$('reset').addEventListener('click', resetAll);
let composing = false;
search.addEventListener('compositionstart', () => { composing = true; });
search.addEventListener('compositionend', () => { composing = false; state.q = search.value; apply(); });
search.addEventListener('input', () => {
  if (composing) return;   // wait for the IME to commit, don't search for pinyin letters
  if (search.value !== state.q) { state.q = search.value; apply(); }
});
search.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !composing) { const first = list.querySelector('a.card'); if (first) first.focus(); }
});

// ---- cards (built once per record, refilled on every search)
const CARDS = new Map();
function thumb(it, cls) {
  const box = h('div', cls);
  const placeholder = () => {
    const p = h('span', 'ph', firstChar(it.title));
    p.style.setProperty('--h', String(hue(it.id + it.title)));
    p.setAttribute('aria-hidden', 'true');
    return p;
  };
  if (it.cover && /^covers\/[\w-]+\.jpg$/.test(it.cover)) {
    const img = h('img');
    img.alt = ''; img.loading = 'lazy'; img.decoding = 'async'; img.src = it.cover;
    img.addEventListener('error', () => { img.replaceWith(placeholder()); }, {once: true});
    box.append(img);
  } else box.append(placeholder());
  const len = lengthOf(it);
  if (len) box.append(h('span', 'dur', len));
  return box;
}
function badge(level, long) {
  const b = h('span', 'badge lv-' + (LEVELS[level] ? level : 'caption'), long ? LEVELS[level] : SHORT[level]);
  b.title = LEVELS[level] || '';
  return b;
}
function card(x) {
  let c = CARDS.get(x.it.id);
  if (c) return c;
  const it = x.it, li = h('li'), a = h('a', 'card');
  a.href = '#' + encodeURIComponent(it.id);
  const body = h('div', 'cbody'), title = h('h2', 'ctitle'), meta = h('div', 'cmeta');
  const author = h('span', 'cauthor'), snip = h('p', 'csnip');
  meta.append(author, h('span', 'cstat', compact(it.stats.digg) + ' 赞'),
    h('span', 'cstat', compact(it.stats.collect) + ' 收藏'), badge(it.level));
  body.append(title, meta, snip);
  a.append(thumb(it, 'thumb'), body);
  a.addEventListener('click', e => {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (current) { e.preventDefault(); location.replace('#' + encodeURIComponent(it.id)); }   // switch, don't stack history
    else cameFromList = true;
  });
  li.append(a);
  c = {li, a, title, author, snip, x};
  CARDS.set(it.id, c);
  return c;
}
function refill(c, m, re) {
  const it = c.x.it;
  c.title.replaceChildren(); put(c.title, it.title, re);
  c.author.replaceChildren(); put(c.author, it.author.nickname || '未知作者', re);
  c.snip.replaceChildren(); c.snip.className = 'csnip';
  const s = m && re ? snippetOf(c.x, m.where, re) : null;
  if (s) { c.snip.append(h('span', 'slabel', s.label)); put(c.snip, s.text, re); }
  else if (it.summary) put(c.snip, it.summary, re);
  else if (it.chapters.length) {
    c.snip.append(h('span', 'slabel', '章节'));
    put(c.snip, it.chapters.map(ch => ch.title).filter(Boolean).join(' · '), re);
  } else if (it.hashtags.length) { c.snip.classList.add('tagsline'); put(c.snip, hashtagLine(it.hashtags), re); }
  c.snip.hidden = !c.snip.firstChild;
  c.a.setAttribute('aria-current', current && current.id === it.id ? 'true' : 'false');
}

// ---- filtering, ranking, rendering
let rows = [], queryRe = null;
function apply() {
  const terms = parseQuery(state.q);
  const pool = IDX.filter(x => (!state.level || x.it.level === state.level) && (!state.tag || x.it.tags.includes(state.tag))
    && (!state.author || x.it.author.nickname === state.author) && (!state.kind || x.it.kind === state.kind));
  let fuzzyHit = false;
  queryRe = termsRe(terms);
  if (terms.length) {
    rows = pool.map(x => ({x, m: literal(x, terms)})).filter(r => r.m);
    const qg = bigrams(state.q.replace(/#/g, ''));
    if (!rows.length && qg.size > 1) {
      rows = pool.map(x => ({x, m: fuzzy(x, qg)})).filter(r => r.m);
      fuzzyHit = rows.length > 0;
    }
  } else rows = pool.map(x => ({x, m: null}));
  const byOrder = (a, b) => a.x.order - b.x.order;
  const sorts = {
    default: terms.length ? (a, b) => b.m.score - a.m.score || byOrder(a, b) : byOrder,
    digg: (a, b) => b.x.it.stats.digg - a.x.it.stats.digg || byOrder(a, b),
    duration: (a, b) => b.x.it.duration - a.x.it.duration || byOrder(a, b),
  };
  rows.sort(sorts[state.sort] || sorts.default);
  sel.sort.options[0].textContent = terms.length ? '相关度' : '收藏顺序';

  const frag = document.createDocumentFragment();
  for (const r of rows) { const c = card(r.x); refill(c, r.m, r.m && r.m.re ? r.m.re : queryRe); frag.append(c.li); }
  list.replaceChildren(frag);

  countEl.textContent = `${rows.length} / ${ITEMS.length}`;
  const filtered = ['level', 'tag', 'author', 'kind'].filter(k => state[k]);
  for (const k of ['level', 'tag', 'author', 'kind']) sel[k].classList.toggle('on', !!state[k]);
  for (const b of levelButtons) b.setAttribute('aria-pressed', String(state.level === b.dataset.level));
  $('reset').hidden = !(filtered.length || state.q.trim() || state.sort !== 'default');
  notice.hidden = !fuzzyHit;
  if (fuzzyHit) notice.textContent = `没有收藏完整包含「${state.q.trim()}」，下面是用字相近的结果。`;
  empty.hidden = rows.length > 0;
  if (!rows.length) {
    const msg = h('strong', '', terms.length ? `没有找到「${state.q.trim()}」` : '没有符合条件的收藏');
    const tip = h('div', '', filtered.length ? '当前还开着筛选，清掉筛选再搜一次试试。'
      : '试试更短的词，或换个说法；只有标题和简介的视频只能搜到标题、话题和简介里的字。');
    const btn = h('button', 'btn', '清除搜索和筛选'); btn.type = 'button'; btn.addEventListener('click', resetAll);
    empty.replaceChildren(msg, tip, btn);
  }
  if (current) { const y = panel.scrollTop; showDetail(current, true); panel.scrollTop = y; }
}

// ---- a tiny, safe Markdown renderer for 智能文稿: headings, paragraphs, - / 1. lists, **bold**, `code`
function inline(el, text, re) {
  for (const part of text.split(/(\*\*[^*\n]+?\*\*|__[^_\n]+?__|`[^`\n]+`)/)) {
    if (!part) continue;
    if (/^(\*\*|__)[\s\S]+\1$/.test(part) && part.length > 4) el.append(put(h('strong'), part.slice(2, -2), re));
    else if (/^`[\s\S]+`$/.test(part)) el.append(put(h('code'), part.slice(1, -1), re));
    else put(el, part, re);
  }
  return el;
}
function markdown(src, re) {
  const root = h('div', 'md');
  let para = null, stack = [];   // stack: open lists {el, parent, indent, ordered, last}
  for (const raw of String(src).replace(/\r\n?/g, '\n').split('\n')) {
    const line = raw.replace(/\s+$/, '');
    let m;
    if (!line.trim()) { para = null; stack = []; continue; }
    if ((m = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/))) {
      para = null; stack = [];
      const level = m[1].length;
      root.append(inline(h(level <= 2 ? 'h4' : 'h5', 'mh' + Math.min(level, 4)), m[2].replace(/\s+#+$/, ''), re));
      continue;
    }
    if (/^\s{0,3}([-*_])(\s*\1){2,}$/.test(line)) { para = null; stack = []; root.append(h('hr')); continue; }
    if ((m = line.match(/^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/))) {
      para = null;
      const indent = m[1].replace(/\t/g, '    ').length, ordered = /\d/.test(m[2]);
      while (stack.length && indent < stack[stack.length - 1].indent) stack.pop();
      let top = stack[stack.length - 1];
      if (top && indent === top.indent && top.ordered !== ordered) { stack.pop(); top = {parent: top.parent, sibling: true}; }
      if (!top || top.sibling || indent > top.indent) {
        const parent = top && top.sibling ? top.parent : (top && top.last) || root;
        const el = h(ordered ? 'ol' : 'ul');
        const start = parseInt(m[2], 10);
        if (ordered && start > 1) el.start = start;
        parent.append(el);
        top = {el, parent, indent, ordered, last: null};
        stack.push(top);
      }
      top.last = inline(h('li'), m[3], re);
      top.el.append(top.last);
      continue;
    }
    if ((m = line.match(/^\s{0,3}>\s?(.*)$/))) {
      para = null; stack = [];
      root.append(inline(h('blockquote'), m[1], re));
      continue;
    }
    if (stack.length && /^\s/.test(line)) {   // indented continuation of a list item
      const li = stack[stack.length - 1].last;
      li.append(h('br')); inline(li, line.trim(), re);
      continue;
    }
    stack = [];
    if (para) para.append(h('br')); else { para = h('p'); root.append(para); }
    inline(para, line.trim(), re);
  }
  return root;
}

// ---- detail panel
const panel = $('detail'), dbody = $('dbody'), dprev = $('dprev'), dnext = $('dnext'), dpos = $('dpos');
const narrow = matchMedia('(max-width: 959px)');
let current = null, cameFromList = false;

function section(title, extra) {
  const s = h('section', 'sec'), t = h('h3', '', title);
  if (extra) t.append(...extra);
  s.append(t);
  return s;
}
function aiTag(text) { return h('span', 'ai', text || 'AI 生成'); }
function descWorthShowing(it) {
  const strip = s => s.replace(/#[^\s#]+/g, '').replace(/[\s\u3000]+/g, '');
  const d = strip(it.desc);
  return d && d !== strip(it.title);
}
function buildDetail(it, re) {
  const f = document.createDocumentFragment();
  const head = h('div', 'dhead'), side = h('div');
  const title = h('h2', 'dtitle'); title.id = 'dtitle'; title.tabIndex = -1; put(title, it.title, re);
  const badges = h('div', 'dbadges'); badges.append(badge(it.level, true));
  side.append(title, badges);
  head.append(thumb(it, 'dcover'), side);
  f.append(head);

  const by = h('div', 'dby');
  const name = it.author.nickname;
  if (name) {
    const a = h('button', 'linkbtn'); a.type = 'button'; put(a, name, re);
    a.title = (authorCounts.get(name) || 0) >= 2 ? '只看这位作者' : '搜索这位作者';
    a.addEventListener('click', () => { (authorCounts.get(name) || 0) >= 2 ? setFilter('author', name) : setQuery(name); afterChip(); });
    by.append(a);
  }
  if (it.author.followers != null) by.append(h('span', '', compact(it.author.followers) + ' 粉丝'));
  if (it.created) by.append(h('span', '', '发布于 ' + it.created.slice(0, 10)));
  const len = lengthOf(it);
  if (len) by.append(h('span', '', it.kind === 'note' ? '图文' : '时长 ' + len));
  f.append(by);

  const st = h('div', 'dstats');
  for (const [k, label] of [['digg', '点赞'], ['collect', '收藏'], ['comment', '评论'], ['share', '分享']]) {
    const s = h('div', 'stat'); s.append(h('b', '', compact(it.stats[k])), h('span', '', label)); st.append(s);
  }
  f.append(st);
  if (safeUrl(it.url)) {
    const a = h('a', 'open', it.kind === 'note' ? '打开原图文 ↗' : '打开原视频 ↗');
    a.href = it.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    f.append(a);
  }

  if (descWorthShowing(it)) { const s = section('简介'); s.append(put(h('p', 'prose'), it.desc, re)); f.append(s); }
  if (it.summary) { const s = section('摘要', [aiTag()]); s.append(put(h('p', 'prose'), it.summary, re)); f.append(s); }
  if (it.chapters.length) {
    const rec = it.chapter_source === 'recommended';
    const s = section('章节', rec ? [aiTag('AI 推荐'), h('span', 'hint', '作者没有分章节，这是抖音推荐的分段')] : [aiTag()]);
    const ol = h('ol', 'tl');
    for (const c of it.chapters) {
      const li = h('li'), top = h('div', 'tlh');
      top.append(h('span', 'ts', clock(c.t)), put(h('span', 'tlt'), c.title || '（无标题）', re));
      li.append(top);
      if (c.detail) li.append(put(h('p', 'tld'), c.detail, re));
      if (c.points.length) {
        const ul = h('ul', 'pts');
        for (const p of c.points) {
          const pli = h('li');
          if (p.title) pli.append(put(h('strong'), p.title, re));
          if (p.detail) pli.append(put(h('p'), p.detail.replace(/[；;]\s*(?=\d{1,2}[.、])/g, '；\n'), re));
          ul.append(pli);
        }
        li.append(ul);
      }
      ol.append(li);
    }
    s.append(ol); f.append(s);
  }
  if (it.smartdoc) { const s = section('智能文稿', [aiTag()]); s.append(markdown(it.smartdoc, re)); f.append(s); }
  if (it.level === 'caption') {
    const s = section('内容');
    s.append(h('p', 'quiet', `抖音没有为这条${it.kind === 'note' ? '图文' : '视频'}生成 AI 摘要或章节，这里只有标题、话题和简介。想知道讲了什么，得回原${it.kind === 'note' ? '图文' : '视频'}看。`));
    f.append(s);
  }
  if (it.comments.length) {
    const s = section('高赞评论'), ul = h('ul', 'cmts');
    for (const c of it.comments) { const li = h('li'); put(li, c.text, re); li.append(h('span', 'cd', compact(c.digg) + ' 赞')); ul.append(li); }
    s.append(ul); f.append(s);
  }
  if (it.hashtags.length || it.tags.length) {
    const s = section('话题和分类'), chips = h('div', 'chips');
    for (const t of it.hashtags) {
      const b = h('button', 'chip', '#' + t); b.type = 'button'; b.title = '搜索这个话题';
      b.addEventListener('click', () => { setQuery(t); afterChip(); });
      chips.append(b);
    }
    for (const t of it.tags) {
      const b = h('button', 'chip tag', t); b.type = 'button'; b.title = '只看这个分类';
      b.addEventListener('click', () => { setFilter('tag', t); afterChip(); });
      chips.append(b);
    }
    s.append(chips); f.append(s);
  }
  const foot = h('div', 'dfoot');
  const src = it.sources.map(s => ({collection: '收藏', likes: '喜欢'}[s] || s)).join('、');
  foot.textContent = (it.level !== 'caption' ? '摘要、章节和智能文稿由抖音的 AI 生成，不是逐字稿；引用前请回原视频核对。' : '')
    + (src ? ` 来自我的${src}。` : '');
  if (foot.textContent.trim()) f.append(foot);
  return f;
}
function afterChip() { if (narrow.matches) closeDetail(); }

function updateNav() {
  const i = current ? rows.findIndex(r => r.x.it.id === current.id) : -1;
  dprev.disabled = i <= 0;
  dnext.disabled = i < 0 || i >= rows.length - 1;
  dpos.textContent = i >= 0 ? `${i + 1} / ${rows.length}` : '不在当前列表里';
}
// On narrow screens the panel covers the page: keep Tab from wandering into the hidden list.
function setInert() { const col = $('col'); if ('inert' in col) col.inert = !!current && narrow.matches; }
function showDetail(it, refresh) {
  const prev = current;
  if (!it) {
    if (!prev) return;
    current = null;
    panel.hidden = true;
    document.body.classList.remove('detail-open');
    setInert();
    const c = CARDS.get(prev.id);
    if (c) {
      c.a.setAttribute('aria-current', 'false');
      if (!document.activeElement || document.activeElement === document.body || panel.contains(document.activeElement)) c.a.focus();
    }
    return;
  }
  current = it;
  const hadFocus = panel.contains(document.activeElement) && document.activeElement !== $('dclose');
  dbody.replaceChildren(buildDetail(it, queryRe));
  panel.hidden = false;
  document.body.classList.add('detail-open');
  setInert();
  for (const c of CARDS.values()) c.a.setAttribute('aria-current', c.x.it.id === it.id ? 'true' : 'false');
  updateNav();
  if (refresh) {   // re-highlighted for a new query: the clicked chip is gone, so keep focus in the panel
    if (hadFocus && !panel.contains(document.activeElement)) $('dtitle').focus({preventScroll: true});
    return;
  }
  panel.scrollTop = 0;
  if (document.activeElement !== search) $('dtitle').focus({preventScroll: true});
  const c = CARDS.get(it.id);
  if (c && c.li.isConnected && !narrow.matches) c.a.scrollIntoView({block: 'nearest'});
}
function closeDetail() {
  if (!location.hash) { showDetail(null); return; }
  if (cameFromList) { cameFromList = false; history.back(); return; }   // back to the list entry; hashchange closes
  try { history.replaceState(null, '', location.pathname + location.search); } catch (_) { location.hash = ''; }
  showDetail(null);
}
function go(delta) {
  if (!current) return;
  const i = rows.findIndex(r => r.x.it.id === current.id), next = rows[i + delta];
  if (i >= 0 && next) location.replace('#' + encodeURIComponent(next.x.it.id));
}
function route() {
  let id = '';
  try { id = decodeURIComponent(location.hash.slice(1)); } catch (_) { id = ''; }
  const it = id ? BY_ID.get(id) : null;
  if (!it) cameFromList = false;
  if (!it || !current || current.id !== it.id) showDetail(it || null);
}
dprev.addEventListener('click', () => go(-1));
dnext.addEventListener('click', () => go(1));
$('dclose').addEventListener('click', closeDetail);
window.addEventListener('hashchange', route);
narrow.addEventListener('change', setInert);

document.addEventListener('keydown', e => {
  const t = e.target, typing = t && t.closest && t.closest('input, textarea, select, [contenteditable]');
  const plain = !e.ctrlKey && !e.metaKey && !e.altKey;
  if (e.key === '/' && !typing && plain) { e.preventDefault(); search.focus(); search.select(); return; }
  if (e.key === 'Escape') {
    if (current) { e.preventDefault(); closeDetail(); }
    else if (t === search && search.value) { e.preventDefault(); setQuery(''); }
    return;
  }
  if (current && !typing && plain && (e.key === 'j' || e.key === 'k')) { e.preventDefault(); go(e.key === 'j' ? 1 : -1); }
});

apply();
route();
})();
"""
