#!/usr/bin/env python3
"""
Utilidad de primera ejecución para obtener el refresh token de Gmail.
Ejecutar UNA sola vez: python get_gmail_token.py

Requiere GMAIL_CLIENT_ID y GMAIL_CLIENT_SECRET en .env (o variables de entorno).
"""

import json
import os
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import requests
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID     = os.environ["GMAIL_CLIENT_ID"]
CLIENT_SECRET = os.environ["GMAIL_CLIENT_SECRET"]
REDIRECT_URI  = "http://localhost:8080/callback"
SCOPES        = "https://www.googleapis.com/auth/gmail.compose"

auth_url = (
    "https://accounts.google.com/o/oauth2/v2/auth"
    f"?client_id={CLIENT_ID}"
    f"&redirect_uri={REDIRECT_URI}"
    f"&response_type=code"
    f"&scope={SCOPES}"
    f"&access_type=offline"
    f"&prompt=consent"
)

_auth_code = None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        global _auth_code
        params = parse_qs(urlparse(self.path).query)
        _auth_code = params.get("code", [None])[0]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Autorizado. Puedes cerrar esta ventana.")

    def log_message(self, *args):
        pass


print("Abriendo navegador para autorizar Gmail...")
webbrowser.open(auth_url)

server = HTTPServer(("localhost", 8080), Handler)
server.handle_request()

if not _auth_code:
    print("Error: no se recibió código de autorización.")
    raise SystemExit(1)

resp = requests.post(
    "https://oauth2.googleapis.com/token",
    data={
        "code": _auth_code,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    },
)
resp.raise_for_status()
tokens = resp.json()

print("\n✅ Tokens obtenidos. Añade estas líneas a tu .env:\n")
print(f"GMAIL_REFRESH_TOKEN={tokens['refresh_token']}")
