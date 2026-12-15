#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
One-time LOCAL helper: creates token_shorts.json (OAuth desktop flow) for the
SHORTS_TOKEN_JSON secret (second GCP project ahsin-ikhlaq-shorts, separate
10,000 unit/day quota). Same flow as get_token.py but reads
client_secret_shorts.json, listens on port 8766 and writes token_shorts.json
so the main token.json is never touched.

Run:  python get_token_shorts.py
Then open the printed AUTH_URL in Chrome, sign in with the Google account that
owns the Ahsin-Akhlaq channel, complete 2FA and click Allow.
"""
import json
import urllib.request, urllib.parse
from pathlib import Path

SCOPES = " ".join([
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
])

PORT = 8766


def main():
    src = Path("client_secret_shorts.json")
    if not src.exists():
        raise SystemExit("client_secret_shorts.json not found")
    data = json.loads(src.read_text())
    conf = data.get("installed") or data.get("web") or {}
    client_id = conf["client_id"]
    client_secret = conf["client_secret"]

    params = {
        "client_id": client_id,
        "redirect_uri": f"http://localhost:{PORT}/",
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
    }
    import http.server

    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
    print("AUTH_URL:", auth_url, flush=True)

    code_holder = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.urlparse(self.path).query
            code = urllib.parse.parse_qs(q).get("code", [None])[0]
            code_holder["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>Token received! You can close this tab.</h1>")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("localhost", PORT), Handler)
    server.handle_request()
    code = code_holder.get("code")
    if not code:
        raise SystemExit("No authorization code received.")

    body = urllib.parse.urlencode({
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": f"http://localhost:{PORT}/",
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token", data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req) as r:
        tok = json.loads(r.read())

    out = {
        "token": tok["access_token"],
        "refresh_token": tok.get("refresh_token") or "",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": client_id,
        "client_secret": client_secret,
        "scopes": SCOPES.split(),
        # Past date so google-auth refreshes at upload time.
        "expiry": "2000-01-01T00:00:00Z",
    }
    Path("token_shorts.json").write_text(json.dumps(out, indent=2))
    print("OK - token_shorts.json created. Keep it SECRET.")


if __name__ == "__main__":
    main()
