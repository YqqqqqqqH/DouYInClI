#!/usr/bin/env python3
"""dy_chrome: the user's own logged-in Chrome, driven through huashu-chrome. Shared by the dy_* tools.

huashu-chrome (https://github.com/alchaincyf/huashu-chrome) is a bridge + Chrome extension that runs
commands in the user's real browser with their real logins. Every call here goes through its CLI,
`huashu-chrome call <cmd> <json>`, so this module needs no browser driver of its own.

- `Chrome`: one CLI call per command (tabs, fetch, eval), with a pluggable runner for tests.
- `Creator`: read-only GETs to creator.douyin.com (no request signing needed there).
- `Www`: same-origin XHR from inside a www.douyin.com page, so the page's own signer adds
  a_bogus; we never compute or forge signatures.

Each session opens ONE labelled background tab and closes it when done.
Standard library only.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Iterable

CREATOR = "https://creator.douyin.com"
HOME = CREATOR + "/creator-micro/home"
WORK_LIST = (CREATOR + "/janus/douyin/creator/pc/work_list?status=0&count={count}&max_cursor={cursor}"
             "&scene=star_atlas&device_platform=android&aid=1128")
WWW = "https://www.douyin.com"
TAB_LABEL = "dy_tools"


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

    def eval(self, expr: str, tab: int, max_length: int = 8_000_000) -> Any:
        """Run JS in the page. The CLI prints the value as JSON (a string comes back JSON-encoded).
        The extension cuts results at `maxLength` chars (default 20000), so we raise it; the MCP
        tool schema doesn't expose it, but the CLI passes params through."""
        out = self.call("eval", {"expr": expr, "tabId": tab, "maxLength": max_length})
        if out.rstrip().endswith("（已截断）"):
            raise BrowserError(f"eval 的结果超过 {max_length} 字符被截断了：在页面里先挑出要的字段再返回")
        try:
            return json.loads(out)
        except json.JSONDecodeError as e:
            raise BrowserError(f"eval 的返回不是 JSON：{out.strip()[:200]}") from e


class Creator:
    """Read-only calls to creator.douyin.com, in one background tab that is closed afterwards."""

    label = TAB_LABEL

    def __init__(self, chrome: Chrome, retries: int = 1, sleep: Callable[[float], None] = time.sleep,
                 label: str | None = None):
        self.chrome, self.retries, self.sleep = chrome, retries, sleep
        self.label = label or self.label
        self.tab: int | None = None

    def __enter__(self) -> "Creator":
        self.tab = self.chrome.open_tab(HOME, self.label)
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


class Blocked(BrowserError):
    """A captcha / verify wall: a person has to clear it in that tab. Never retried automatically."""


# Same-origin XHR with a relative path: the page's own signer adds a_bogus and friends.
XHR_JS = r"""(async () => {
  const path = __PATH__, body = __BODY__, pick = __PICK__;
  return await new Promise(res => {
    const q = new XMLHttpRequest();
    q.open(body === null ? 'GET' : 'POST', path); q.withCredentials = true; q.timeout = 20000;
    if (body !== null) q.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded');
    q.onload = () => { let j = null; try { j = JSON.parse(q.responseText); } catch (e) {}
      if (j === null || typeof j !== 'object') return res({ status: q.status, raw: q.responseText.slice(0, 200) });
      const verify = (j.search_nil_info || {}).search_nil_type === 'verify_check' || !!j.verify_check;
      res({ status: q.status, verify, json: pick && !verify ? pick(j) : j }); };
    q.onerror = q.ontimeout = () => res({ status: 0, raw: 'network/timeout' });
    q.send(body);
  });
})()"""


class Www:
    """Read-only XHR from inside one logged-in www.douyin.com tab.

    A background tab initializes slowly (/user/self takes ~30 s to render). Until the page's
    security plugin is ready, answers come back empty or as "Blocked by ArgusSecurityPlugin Uifid
    Not Found"; that is "not ready", not a captcha, so we first wait for the page's own list to
    render, then retry empty answers with growing pauses. A verify wall raises Blocked at once."""

    READY = '[data-e2e="scroll-list"] li'
    BACKOFF = (3, 5, 8, 12)

    def __init__(self, chrome: Chrome, url: str = WWW + "/user/self", label: str = TAB_LABEL,
                 pause: float = 1.3, warmup: int = 4, sleep: Callable[[float], None] = time.sleep,
                 ready: str | None = READY, ready_timeout_ms: int = 45000):
        self.chrome, self.url, self.label, self.pause, self.warmup, self.sleep = chrome, url, label, pause, warmup, sleep
        self.ready, self.ready_timeout_ms = ready, ready_timeout_ms
        self.tab: int | None = None
        self._last = 0.0
        self.requests = 0

    def __enter__(self) -> "Www":
        self.tab = self.chrome.open_tab(self.url, self.label)
        if self.ready:
            try:
                self.chrome.call("wait", {"for": "selector", "value": self.ready, "timeout": self.ready_timeout_ms,
                                          "tabId": self.tab})
            except BrowserError:
                pass  # not fatal: the retries below still cover a slow page
        return self

    def __exit__(self, *exc) -> None:
        if self.tab is not None:
            self.chrome.close_tab(self.tab)
            self.tab = None

    def get(self, path: str, pick: str | None = None) -> dict:
        """GET a relative path. `pick` is JS source of a function `j => {...}` run on the parsed
        answer inside the page, so megabyte-sized lists come back as just the fields we use."""
        return self._xhr(path, None, pick)

    def post_form(self, path: str, form: dict, pick: str | None = None) -> dict:
        """A read that the site happens to send as a form POST (e.g. the collection list)."""
        return self._xhr(path, urllib.parse.urlencode(form), pick)

    def _xhr(self, path: str, body: str | None, pick: str | None) -> dict:
        if not path.startswith("/"):
            raise ValueError(f"只发同源相对路径：{path}")
        expr = (XHR_JS.replace("__PATH__", json.dumps(path)).replace("__BODY__", json.dumps(body))
                .replace("__PICK__", f"({pick})" if pick else "null"))
        for attempt in range(self.warmup + 1):
            gap = self.pause - (time.monotonic() - self._last)
            if gap > 0:
                self.sleep(gap)
            r = self.chrome.eval(expr, self.tab)
            self._last = time.monotonic()
            self.requests += 1
            if isinstance(r, dict) and r.get("verify"):
                raise Blocked("抖音要求验证：请在 Chrome 里打开 www.douyin.com 手动过一下验证，再重跑")
            if isinstance(r, dict) and isinstance(r.get("json"), (dict, list)):
                return r["json"]
            raw = (r or {}).get("raw", "") if isinstance(r, dict) else str(r)
            if raw.strip() and "verify" in raw.lower():
                raise Blocked("抖音要求验证：请在 Chrome 里手动过一下验证，再重跑")
            if attempt < self.warmup:
                self.sleep(self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)])  # page not ready yet
        raise Blocked(f"连续 {self.warmup + 1} 次拿到空响应（没登录、页面没初始化，或被风控）：{raw[:120]}")
