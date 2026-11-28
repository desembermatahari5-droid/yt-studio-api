#!/usr/bin/env python3
"""Server HTTP untuk data channel YouTube (stdlib saja), siap deploy di Render.

  /healthz                 cek hidup
  /openapi.json            skema untuk ChatGPT Actions (publik, tanpa rahasia)
  /auth/login?key=KEY      login Google sekali (menautkan akun)
  /api/<nama>              REST (Bearer APP_API_KEY): channel, videos, playlists,
                           comments, subscribers, report, query
  /mcp/<KEY>  atau /mcp    MCP jarak jauh (JSON-RPC lewat POST) untuk Claude/Gemini

Env: CLIENT_SECRET_JSON (isi client_secret.json tipe Web), APP_API_KEY,
     YT_REFRESH_TOKEN (opsional, agar login bertahan setelah restart),
     BASE_URL (opsional; Render mengisi RENDER_EXTERNAL_URL otomatis).
"""
import hmac
import html
import json
import os
import secrets
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("YT_STUDIO_HOME", "/tmp/yt-studio")  # harus sebelum import ytlib
os.environ.setdefault("YT_LOGIN_HINT", "Belum login Google. Pemilik server: buka /auth/login?key=APP_API_KEY")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ytlib as L  # noqa: E402
import yt_mcp  # noqa: E402

API_KEY = os.environ.get("APP_API_KEY", "")
ROUTES = {"channel": "yt_channel", "videos": "yt_videos", "playlists": "yt_playlists",
          "comments": "yt_comments", "subscribers": "yt_subscribers", "report": "yt_report",
          "query": "yt_query"}
INTS = {"limit", "days", "max_results"}
STATES = {}  # state OAuth -> waktu dibuat


def base_url():
    return (os.environ.get("BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")


def setup():
    L.HOME.mkdir(parents=True, exist_ok=True)
    raw = os.environ.get("CLIENT_SECRET_JSON", "").strip()
    if raw:
        json.loads(raw)  # gagal cepat jika JSON rusak
        (L.HOME / "client_secret.json").write_text(raw)
    rt = os.environ.get("YT_REFRESH_TOKEN", "").strip()
    if rt:
        L._save_token({"access_token": "", "refresh_token": rt, "expires_at": 0})


def client_kind():
    p = L.HOME / "client_secret.json"
    if not p.exists():
        return None
    d = json.loads(p.read_text())
    return "web" if "web" in d else ("installed" if "installed" in d else "unknown")


def fit(data, limit=90000):
    text = json.dumps(data, ensure_ascii=False)
    if len(text) <= limit or not isinstance(data, list):
        return text
    n = len(data)
    while n > 1 and len(json.dumps(data[:n], ensure_ascii=False)) > limit:
        n //= 2
    return json.dumps({"note": f"dipotong ke {n} dari {len(data)} baris; kecilkan limit atau rentang tanggal",
                       "rows": data[:n]}, ensure_ascii=False)


def spec():
    def q(name, schema, desc=""):
        return {"name": name, "in": "query", "required": False, "description": desc, "schema": schema}
    dates = [q("days", {"type": "integer"}, "Rentang hari ke belakang (default 28)"),
             q("start", {"type": "string"}, "YYYY-MM-DD"), q("end", {"type": "string"}, "YYYY-MM-DD")]
    lim = q("limit", {"type": "integer"}, "Batas jumlah baris (kecil agar respons ringkas)")

    def op(oid, summary, params):
        return {"get": {"operationId": oid, "summary": summary, "parameters": params,
                        "responses": {"200": {"description": "OK"}}}}
    preset = q("preset", {"type": "string", "enum": list(L.PRESETS)}, "Jenis laporan")
    preset["required"] = True
    metrics = q("metrics", {"type": "string"}, "mis. views,estimatedMinutesWatched")
    metrics["required"] = True
    return {
        "openapi": "3.1.0",
        "info": {"title": "YouTube Studio Data", "version": "1.0.0",
                 "description": "Data channel YouTube milik pemilik server (read-only): video, komentar, Analytics."},
        "servers": [{"url": base_url() or "http://localhost"}],
        "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
        "security": [{"bearer": []}],
        "paths": {
            "/api/channel": op("getChannel", "Info channel dan statistik", []),
            "/api/videos": op("listVideos", "Daftar video dengan views, likes, komentar", [lim]),
            "/api/playlists": op("listPlaylists", "Daftar playlist", []),
            "/api/comments": op("listComments", "Komentar terbaru di seluruh channel", [lim]),
            "/api/subscribers": op("listSubscribers", "Subscriber yang publik", [lim]),
            "/api/report": op("getReport", "Laporan Analytics siap pakai. retention butuh video.",
                              [preset, q("video", {"type": "string"}, "ID video"), lim] + dates),
            "/api/query": op("queryAnalytics", "Query Analytics bebas",
                             [metrics, q("dimensions", {"type": "string"}), q("filters", {"type": "string"}),
                              q("sort", {"type": "string"}), q("max_results", {"type": "integer"}),
                              q("currency", {"type": "string"})] + dates),
        },
    }


def page(title, body):
    return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(title)}</title><body style='font:16px system-ui;max-width:720px;"
            f"margin:2rem auto;padding:0 1rem'><h2>{html.escape(title)}</h2>{body}</body>")


class H(BaseHTTPRequestHandler):
    server_version = "yt-studio"

    def log_message(self, fmt, *a):  # jangan mencatat query/path berisi kunci
        sys.stderr.write("%s %s\n" % (self.command, "/" + self.path.lstrip("/").split("/")[0].split("?")[0]))

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def jerr(self, code, msg):
        self.send(code, json.dumps({"error": msg}, ensure_ascii=False))

    def authed(self, supplied=""):
        h = self.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            supplied = h[7:].strip()
        supplied = supplied or self.headers.get("X-API-Key", "")
        return bool(API_KEY) and hmac.compare_digest(supplied.encode(), API_KEY.encode())

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        if path == "/healthz":
            return self.send(200, "ok", "text/plain")
        if path == "/openapi.json":
            return self.send(200, json.dumps(spec()))
        if path == "/":
            return self.home()
        if path == "/auth/login":
            return self.auth_login(qs)
        if path == "/auth/callback":
            return self.auth_callback(qs)
        if path.startswith("/api/"):
            if not self.authed():
                return self.jerr(401, "API key salah atau tidak ada (Authorization: Bearer KEY).")
            name = path[5:]
            if name not in ROUTES:
                return self.jerr(404, "Endpoint tidak ada.")
            try:
                args = {k: (int(v[0]) if k in INTS else v[0]) for k, v in qs.items() if v and v[0] != ""}
                return self.send(200, fit(yt_mcp.run(ROUTES[name], args)))
            except (ValueError, KeyError) as e:
                return self.jerr(400, f"Parameter tidak valid: {e}")
            except L.YTError as e:
                return self.jerr(401 if "Belum login" in str(e) else 502, str(e))
        if path.startswith("/mcp"):
            return self.send(405, "Gunakan POST (MCP).", "text/plain")
        self.jerr(404, "Tidak ditemukan.")

    def home(self):
        kind = client_kind()
        logged = L.TOKEN_FILE.exists()
        cb = (base_url() or "https://URL-SERVICE-ANDA") + "/auth/callback"
        notes = []
        if not API_KEY:
            notes.append("<li>APP_API_KEY belum diset: semua endpoint ditolak.</li>")
        if kind is None:
            notes.append("<li>CLIENT_SECRET_JSON belum diisi.</li>")
        elif kind != "web":
            notes.append("<li>Client OAuth harus bertipe <b>Web application</b> (bukan Desktop).</li>")
        if kind == "web" and not logged:
            notes.append(f"<li>Belum login Google. Buka <code>/auth/login?key=APP_API_KEY</code>. "
                         f"Pastikan redirect URI <code>{html.escape(cb)}</code> terdaftar di Google Cloud.</li>")
        status = "Siap dipakai." if not notes else "<ul>" + "".join(notes) + "</ul>"
        self.send(200, page("YouTube Studio API", f"<p>{status}</p><p>Skema ChatGPT: <code>/openapi.json</code></p>"),
                  "text/html; charset=utf-8")

    def auth_login(self, qs):
        if not self.authed((qs.get("key") or [""])[0]):
            return self.send(401, page("Ditolak", "<p>Kunci salah.</p>"), "text/html; charset=utf-8")
        if client_kind() != "web":
            return self.send(400, page("Client OAuth belum sesuai",
                                       "<p>Isi CLIENT_SECRET_JSON dengan client bertipe <b>Web application</b>.</p>"),
                             "text/html; charset=utf-8")
        cid, _ = L._client()
        now = time.time()
        for s in [s for s, t in STATES.items() if now - t > 600]:
            STATES.pop(s, None)
        state = secrets.token_urlsafe(24)
        STATES[state] = now
        url = L.AUTH_URI + "?" + urllib.parse.urlencode({
            "client_id": cid, "redirect_uri": base_url() + "/auth/callback", "response_type": "code",
            "scope": " ".join(L.SCOPES), "access_type": "offline", "prompt": "consent", "state": state})
        self.send(302, "", "text/plain", {"Location": url})

    def auth_callback(self, qs):
        state = (qs.get("state") or [""])[0]
        if STATES.pop(state, None) is None:
            return self.send(400, page("Gagal", "<p>State tidak valid atau kedaluwarsa. Ulangi dari /auth/login.</p>"),
                             "text/html; charset=utf-8")
        if "error" in qs:
            return self.send(400, page("Login ditolak", f"<p>{html.escape(qs['error'][0])}</p>"),
                             "text/html; charset=utf-8")
        try:
            cid, secret = L._client()
            r = L._post(L.TOKEN_URI, {"client_id": cid, "client_secret": secret, "code": (qs.get("code") or [""])[0],
                                      "grant_type": "authorization_code",
                                      "redirect_uri": base_url() + "/auth/callback"})
            if not r.get("refresh_token"):
                raise L.YTError("Google tidak mengirim refresh token. Cabut akses app di myaccount.google.com/permissions lalu ulangi.")
            L._save_token({"access_token": r["access_token"], "refresh_token": r["refresh_token"],
                           "expires_at": time.time() + r.get("expires_in", 3600)})
            ch = L.channel()["snippet"]["title"]
        except L.YTError as e:
            return self.send(502, page("Gagal", f"<pre>{html.escape(str(e))}</pre>"), "text/html; charset=utf-8")
        body = (f"<p>Terhubung ke channel <b>{html.escape(ch)}</b>.</p>"
                "<p>Agar login bertahan setelah server restart/redeploy, simpan nilai di bawah sebagai "
                "environment variable <code>YT_REFRESH_TOKEN</code> di dashboard Render, lalu tutup halaman ini. "
                "Jangan bagikan nilai ini.</p>"
                f"<textarea readonly rows=4 style='width:100%'>{html.escape(r['refresh_token'])}</textarea>")
        self.send(200, page("Login berhasil", body), "text/html; charset=utf-8")

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        parts = urllib.parse.urlparse(self.path).path.strip("/").split("/")
        if parts[0] != "mcp" or len(parts) > 2:
            return self.jerr(404, "Tidak ditemukan.")
        if not self.authed(parts[1] if len(parts) == 2 else ""):
            return self.jerr(401, "Tidak berwenang.")
        try:
            n = int(self.headers.get("Content-Length", 0))
            msg = json.loads(self.rfile.read(n) or b"null")
        except ValueError:
            return self.send(400, json.dumps({"jsonrpc": "2.0", "id": None,
                                              "error": {"code": -32700, "message": "Parse error"}}))
        batch = isinstance(msg, list)
        outs = [o for o in (yt_mcp.dispatch(m) for m in (msg if batch else [msg]) if isinstance(m, dict)) if o]
        if not outs:
            return self.send(202, "", "text/plain")
        self.send(200, json.dumps(outs if batch else outs[0]))


def main():
    setup()
    port = int(os.environ.get("PORT", "10000"))
    print(f"Mendengarkan di 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    main()
