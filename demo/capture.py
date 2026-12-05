#!/usr/bin/env python3
"""Drive the real dy_mcp server over demo/sample_cli.py and record the JSON-RPC session.

Writes demo/session.json: the exact initialize / tools/list / tools/call exchanges that
docs/mcp-demo.html embeds. Re-run after changing the sample data or the server.

    python demo/capture.py
"""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))

import dy_digest  # noqa: E402
import dy_mcp  # noqa: E402

SAMPLE = [sys.executable, str(HERE / "sample_cli.py")]

# (section, user-facing prompt shown in the demo chat, request message)
SCRIPT = [
    ("handshake", "Claude Code 启动时的握手", {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code", "version": "2.x"}}}),
    ("tools", "有哪些工具？", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ("list", "我最近的作品数据怎么样？",
     {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
      "params": {"name": "list_my_videos", "arguments": {"limit": 5}}}),
    ("search", "我哪期讲过 RAG？最后推荐了什么库？",
     {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
      "params": {"name": "search_my_transcripts", "arguments": {"query": "RAG"}}}),
    ("transcript", "把我讲 MCP 那条的完整文稿给我",
     {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
      "params": {"name": "get_my_transcript", "arguments": {"video_id": "7701000000000000004"}}}),
    ("favorites", "我收藏了哪些别人的作品？",
     {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
      "params": {"name": "list_favorites", "arguments": {"limit": 3}}}),
    ("no_text", "我那条「建站工具箱」有文稿吗？",
     {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
      "params": {"name": "get_my_transcript", "arguments": {"video_id": "7701000000000000005"}}}),
]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        cli = dy_digest.DouyinCli(SAMPLE, sleep=0)
        server = dy_mcp.DyMcpServer(cli, Path(tmp) / "state")
        out = []
        for section, prompt, req in SCRIPT:
            resp = server.handle(req)
            payload, is_error, text = None, False, None
            res = (resp or {}).get("result", {})
            if "content" in res:
                text = res["content"][0]["text"]
                is_error = bool(res.get("isError"))
                if not is_error:
                    payload = json.loads(text)
            out.append({"section": section, "prompt": prompt, "request": req,
                        "response": resp, "payload": payload, "isError": is_error, "text": text})
    (HERE / "session.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {HERE / 'session.json'} ({len(out)} exchanges)")


if __name__ == "__main__":
    main()
