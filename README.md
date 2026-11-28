# YouTube Studio API di Render

Server kecil (Python murni, tanpa dependensi) yang menyimpan login Google Anda lalu menyediakan data channel YouTube untuk ChatGPT (Actions), Claude (custom connector), dan Gemini (MCP). Read-only.

## 1. Google Cloud (sekali)
1. Aktifkan **YouTube Data API v3** dan **YouTube Analytics API**.
2. OAuth consent screen: tambahkan email Anda sebagai Test user. Agar token tidak kedaluwarsa 7 hari, ubah Publishing status ke **In production** (akan muncul peringatan "app belum diverifikasi", itu normal untuk pemakaian pribadi).
3. Credentials → Create OAuth client ID → tipe **Web application** (bukan Desktop). Unduh JSON-nya.

## 2. Deploy di Render
New → Blueprint → pilih repo ini → isi `CLIENT_SECRET_JSON` dengan **seluruh isi** file JSON tadi → Apply. `APP_API_KEY` dibuat otomatis (lihat di tab Environment).

## 3. Daftarkan redirect URI
Di Google Cloud, pada OAuth client tadi, tambahkan Authorized redirect URI:
`https://NAMA-SERVICE.onrender.com/auth/callback`

## 4. Login sekali
Buka `https://NAMA-SERVICE.onrender.com/auth/login?key=APP_API_KEY`, setujui akses. Halaman akhir menampilkan refresh token: simpan sebagai env var `YT_REFRESH_TOKEN` di Render supaya login bertahan setelah restart.

## 5. Sambungkan
- **ChatGPT**: Custom GPT → Actions → Import from URL `https://NAMA-SERVICE.onrender.com/openapi.json`. Authentication: API Key, Auth Type Bearer, isi `APP_API_KEY`. Instruksi: `gpt-instructions.md` dari kit.
- **Claude (web/desktop)**: Settings → Connectors → Add custom connector, URL `https://NAMA-SERVICE.onrender.com/mcp/APP_API_KEY`. URL ini rahasia, jangan dibagikan.
- **Gemini CLI** (`settings.json`):
  ```json
  { "mcpServers": { "yt-studio": { "httpUrl": "https://NAMA-SERVICE.onrender.com/mcp",
      "headers": { "Authorization": "Bearer APP_API_KEY" } } } }
  ```

## Catatan
- Paket Free Render tidur setelah 15 menit tanpa trafik, request pertama bisa lambat (sekitar 1 menit).
- Siapa pun yang tahu `APP_API_KEY` bisa membaca data channel Anda. Ganti nilainya di Render bila bocor.
- Disk Free bersifat sementara, karena itu `YT_REFRESH_TOKEN` perlu disimpan sebagai env var.
