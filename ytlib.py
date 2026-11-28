#!/usr/bin/env python3
"""ytlib - helper tanpa dependensi (stdlib saja) untuk YouTube Data API v3
dan YouTube Analytics API v2. Dipakai oleh yt_studio.py (CLI) dan yt_mcp.py (MCP)."""
import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

HOME = Path(os.environ.get("YT_STUDIO_HOME", str(Path.home() / ".yt-studio")))
TOKEN_FILE = HOME / "token.json"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
]
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
DATA = "https://www.googleapis.com/youtube/v3"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"


class YTError(Exception):
    pass


# ----------------------------------------------------------------- HTTP / auth
def _http(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise YTError(f"HTTP {e.code}: {body[:700]}") from None
    except urllib.error.URLError as e:
        host = urllib.parse.urlparse(url).netloc
        raise YTError(f"Tidak bisa terhubung ke {host}: {e.reason}. Periksa akses jaringan.") from None


def _post(url, form):
    return _http(url, data=urllib.parse.urlencode(form).encode(),
                 headers={"Content-Type": "application/x-www-form-urlencoded"})


def _client():
    p = Path(os.environ.get("YT_CLIENT_SECRET", str(HOME / "client_secret.json")))
    if not p.exists():
        raise YTError(f"File OAuth client tidak ditemukan: {p}. Ikuti README langkah 1.")
    d = json.loads(p.read_text())
    c = d.get("installed") or d.get("web") or d
    return c["client_id"], c.get("client_secret", "")


def _save_token(t):
    HOME.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(t))
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass


def login(manual=False):
    """OAuth 2.0 + PKCE. manual=True: tempel URL redirect (untuk server/sandbox tanpa browser)."""
    cid, secret = _client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    box, server = {}, None
    if manual:
        port = 8765
    else:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                box.update({k: v[0] for k, v in q.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h3>Berhasil. Tab ini boleh ditutup.</h3>".encode())

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        server.timeout = 5
        port = server.server_port
    redirect = f"http://127.0.0.1:{port}/"
    url = AUTH_URI + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
    })
    print("Buka URL ini di browser dan setujui akses:\n\n" + url + "\n")
    if server:
        try:
            webbrowser.open(url)
        except Exception:
            pass
        deadline = time.time() + 300
        while "code" not in box and "error" not in box and time.time() < deadline:
            server.handle_request()
        server.server_close()
    else:
        print("Setelah menyetujui, browser akan menuju alamat 127.0.0.1 yang gagal dimuat. "
              "Itu normal. Salin URL lengkap dari address bar.")
        pasted = input("Tempel URL tersebut di sini: ").strip()
        box.update({k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query).items()})
    if "error" in box:
        raise YTError(f"Login ditolak: {box['error']}")
    if "code" not in box or box.get("state") != state:
        raise YTError("Login gagal atau kedaluwarsa (kode/state tidak valid).")
    r = _post(TOKEN_URI, {"client_id": cid, "client_secret": secret, "code": box["code"],
                          "code_verifier": verifier, "grant_type": "authorization_code",
                          "redirect_uri": redirect})
    _save_token({"access_token": r["access_token"], "refresh_token": r.get("refresh_token"),
                 "expires_at": time.time() + r.get("expires_in", 3600), "scope": r.get("scope")})
    print(f"Login berhasil. Token disimpan di {TOKEN_FILE}")


def access_token():
    if not TOKEN_FILE.exists():
        raise YTError(os.environ.get("YT_LOGIN_HINT", "Belum login. Jalankan: python3 yt_studio.py login"))
    t = json.loads(TOKEN_FILE.read_text())
    if t.get("expires_at", 0) > time.time() + 60:
        return t["access_token"]
    if not t.get("refresh_token"):
        raise YTError("Tidak ada refresh token. Jalankan login ulang.")
    cid, secret = _client()
    try:
        r = _post(TOKEN_URI, {"client_id": cid, "client_secret": secret,
                              "refresh_token": t["refresh_token"], "grant_type": "refresh_token"})
    except YTError as e:
        raise YTError(f"{e}\nJika 'invalid_grant': jalankan login ulang (app berstatus Testing "
                      "membuat token kedaluwarsa tiap 7 hari).") from None
    t.update(access_token=r["access_token"], expires_at=time.time() + r.get("expires_in", 3600))
    _save_token(t)
    return t["access_token"]


def get(url, **params):
    q = {k: ",".join(v) if isinstance(v, (list, tuple)) else v
         for k, v in params.items() if v is not None}
    return _http(url + "?" + urllib.parse.urlencode(q),
                 headers={"Authorization": "Bearer " + access_token()})


def paged(path, limit=None, **params):
    items, token = [], None
    while True:
        r = get(f"{DATA}/{path}", pageToken=token, **params)
        items += r.get("items", [])
        token = r.get("nextPageToken")
        if not token or (limit and len(items) >= limit):
            break
    return items[:limit] if limit else items


# ------------------------------------------------------------------ Data API
def channel():
    r = get(f"{DATA}/channels", part="snippet,statistics,contentDetails,status,brandingSettings", mine="true")
    if not r.get("items"):
        raise YTError("Akun Google ini tidak punya channel YouTube.")
    return r["items"][0]


def list_videos(limit=None):
    up = channel()["contentDetails"]["relatedPlaylists"]["uploads"]
    pl = paged("playlistItems", limit, part="contentDetails", playlistId=up, maxResults=50)
    ids = [i["contentDetails"]["videoId"] for i in pl]
    out = []
    for i in range(0, len(ids), 50):
        out += get(f"{DATA}/videos", part="snippet,contentDetails,statistics,status", id=ids[i:i + 50]).get("items", [])
    return out


def video_row(v):
    s, st, c = v.get("snippet", {}), v.get("statistics", {}), v.get("contentDetails", {})
    return {"id": v["id"], "title": s.get("title"), "published": s.get("publishedAt"),
            "privacy": v.get("status", {}).get("privacyStatus"), "duration": c.get("duration"),
            "views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
            "comments": int(st.get("commentCount", 0)), "tags": s.get("tags", [])}


def playlists(limit=None):
    out = []
    for p in paged("playlists", limit, part="snippet,contentDetails,status", mine="true", maxResults=50):
        out.append({"id": p["id"], "title": p["snippet"]["title"],
                    "items": p["contentDetails"]["itemCount"], "privacy": p["status"]["privacyStatus"]})
    return out


def comments(limit=100):
    cid = channel()["id"]
    out = []
    for t in paged("commentThreads", limit, part="snippet", allThreadsRelatedToChannelId=cid,
                   maxResults=100, order="time", textFormat="plainText"):
        c = t["snippet"]["topLevelComment"]["snippet"]
        out.append({"video": t["snippet"].get("videoId"), "author": c.get("authorDisplayName"),
                    "text": c.get("textDisplay"), "likes": c.get("likeCount"),
                    "published": c.get("publishedAt"), "replies": t["snippet"].get("totalReplyCount")})
    return out


def subscribers(limit=100):
    return [{"title": s["subscriberSnippet"].get("title"), "channelId": s["subscriberSnippet"].get("channelId"),
             "since": s["snippet"].get("publishedAt")}
            for s in paged("subscriptions", limit, part="snippet,subscriberSnippet",
                           mySubscribers="true", maxResults=50)]


# --------------------------------------------------------------- Analytics API
PRESETS = {
    "overview": dict(metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained,subscribersLost"),
    "daily": dict(metrics="views,estimatedMinutesWatched,subscribersGained,subscribersLost", dimensions="day", sort="day"),
    "top-videos": dict(metrics="views,estimatedMinutesWatched,averageViewDuration,likes,comments,shares,subscribersGained", dimensions="video", sort="-views", max_results=50),
    "traffic": dict(metrics="views,estimatedMinutesWatched", dimensions="insightTrafficSourceType", sort="-views"),
    "search-terms": dict(metrics="views,estimatedMinutesWatched", dimensions="insightTrafficSourceDetail", filters="insightTrafficSourceType==YT_SEARCH", sort="-views", max_results=25),
    "geography": dict(metrics="views,estimatedMinutesWatched,subscribersGained", dimensions="country", sort="-views", max_results=50),
    "devices": dict(metrics="views,estimatedMinutesWatched", dimensions="deviceType", sort="-views"),
    "os": dict(metrics="views,estimatedMinutesWatched", dimensions="operatingSystem", sort="-views"),
    "demographics": dict(metrics="viewerPercentage", dimensions="ageGroup,gender", sort="ageGroup,gender"),
    "content-type": dict(metrics="views,estimatedMinutesWatched,subscribersGained", dimensions="creatorContentType", sort="-views"),
    "playback-location": dict(metrics="views,estimatedMinutesWatched", dimensions="insightPlaybackLocationType", sort="-views"),
    "sharing": dict(metrics="shares", dimensions="sharingService", sort="-shares"),
    "revenue": dict(metrics="estimatedRevenue,estimatedAdRevenue,grossRevenue,cpm,monetizedPlaybacks", dimensions="day", sort="day"),
    "retention": dict(metrics="audienceWatchRatio,relativeRetentionPerformance", dimensions="elapsedVideoTimeRatio", sort="elapsedVideoTimeRatio", needs_video=True),
}


def report(metrics, dimensions=None, start=None, end=None, filters=None, sort=None,
           max_results=None, currency=None):
    today = dt.date.today()
    r = get(ANALYTICS, ids="channel==MINE",
            startDate=start or (today - dt.timedelta(days=28)).isoformat(),
            endDate=end or today.isoformat(), metrics=metrics, dimensions=dimensions,
            filters=filters, sort=sort, maxResults=max_results, currency=currency)
    cols = [c["name"] for c in r.get("columnHeaders", [])]
    return [dict(zip(cols, row)) for row in r.get("rows", [])]


def add_titles(rows):
    if not rows or "video" not in rows[0]:
        return rows
    ids = [r["video"] for r in rows]
    names = {}
    for i in range(0, len(ids), 50):
        for v in get(f"{DATA}/videos", part="snippet", id=ids[i:i + 50]).get("items", []):
            names[v["id"]] = v["snippet"]["title"]
    for r in rows:
        r["title"] = names.get(r["video"])
    return rows


def preset_report(name, days=28, start=None, end=None, video=None, limit=None):
    if name not in PRESETS:
        raise YTError(f"Preset tidak dikenal: {name}. Pilihan: {', '.join(PRESETS)}")
    p = dict(PRESETS[name])
    if p.pop("needs_video", False) and not video:
        raise YTError(f"Preset '{name}' butuh ID video (--video).")
    filters = p.pop("filters", None)
    if video:
        filters = ";".join(x for x in (f"video=={video}", filters) if x)
    if not start:
        start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    rows = report(metrics=p["metrics"], dimensions=p.get("dimensions"), start=start, end=end,
                  filters=filters, sort=p.get("sort"), max_results=limit or p.get("max_results"))
    return add_titles(rows)
