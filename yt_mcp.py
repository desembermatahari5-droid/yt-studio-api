#!/usr/bin/env python3
"""Server MCP (stdio) minimal tanpa dependensi untuk data channel YouTube.
Dipakai oleh Claude Desktop/Code, Gemini CLI, dan klien MCP lain. Login dulu dengan:
  python3 yt_studio.py login"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ytlib as L  # noqa: E402

DATES = {"days": {"type": "integer", "description": "Rentang hari ke belakang (default 28)"},
         "start": {"type": "string", "description": "YYYY-MM-DD (menimpa days)"},
         "end": {"type": "string", "description": "YYYY-MM-DD"}}


def tool(name, desc, props=None, required=None):
    return {"name": name, "description": desc,
            "inputSchema": {"type": "object", "properties": props or {}, "required": required or []}}


TOOLS = [
    tool("yt_channel", "Info channel: judul, statistik, branding, playlist uploads."),
    tool("yt_videos", "Daftar video channel (termasuk private/unlisted) dengan views, likes, komentar.",
         {"limit": {"type": "integer"}}),
    tool("yt_playlists", "Daftar playlist channel."),
    tool("yt_comments", "Komentar terbaru di seluruh channel.", {"limit": {"type": "integer"}}),
    tool("yt_subscribers", "Subscriber yang membuat langganannya publik.", {"limit": {"type": "integer"}}),
    tool("yt_report", "Laporan YouTube Analytics siap pakai. Preset: " + ", ".join(L.PRESETS),
         {"preset": {"type": "string", "enum": list(L.PRESETS)},
          "video": {"type": "string", "description": "ID video (wajib untuk retention)"},
          "limit": {"type": "integer"}, **DATES}, ["preset"]),
    tool("yt_query", "Query YouTube Analytics bebas (metrics/dimensions/filters/sort resmi API).",
         {"metrics": {"type": "string"}, "dimensions": {"type": "string"}, "filters": {"type": "string"},
          "sort": {"type": "string"}, "max_results": {"type": "integer"}, "currency": {"type": "string"},
          **DATES}, ["metrics"]),
]


def run(name, a):
    import datetime as dt
    if name == "yt_channel":
        return L.channel()
    if name == "yt_videos":
        return [L.video_row(v) for v in L.list_videos(a.get("limit"))]
    if name == "yt_playlists":
        return L.playlists()
    if name == "yt_comments":
        return L.comments(a.get("limit", 100))
    if name == "yt_subscribers":
        return L.subscribers(a.get("limit", 100))
    if name == "yt_report":
        return L.preset_report(a["preset"], a.get("days", 28), a.get("start"), a.get("end"),
                               a.get("video"), a.get("limit"))
    if name == "yt_query":
        start = a.get("start") or (dt.date.today() - dt.timedelta(days=a.get("days", 28))).isoformat()
        return L.add_titles(L.report(a["metrics"], a.get("dimensions"), start, a.get("end"),
                                     a.get("filters"), a.get("sort"), a.get("max_results"), a.get("currency")))
    raise L.YTError(f"Tool tidak dikenal: {name}")


def handle(msg):
    method, params = msg.get("method", ""), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "yt-studio", "version": "1.0.0"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        try:
            text = json.dumps(run(params["name"], params.get("arguments") or {}), ensure_ascii=False)
            if len(text) > 60000:
                text = text[:60000] + "\n...[dipotong; kecilkan limit atau rentang tanggal]"
            return {"content": [{"type": "text", "text": text}]}
        except Exception as e:
            return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
    if method == "ping":
        return {}
    raise KeyError(method)


def dispatch(msg):
    """Proses satu pesan JSON-RPC. Mengembalikan dict balasan, atau None untuk notifikasi."""
    if "id" not in msg:
        return None
    try:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
    except KeyError:
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "Method not found"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = dispatch(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
