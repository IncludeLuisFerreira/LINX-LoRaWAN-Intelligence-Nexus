"""Stub HTTP mínimo do endpoint interno de credencial do control_api.

Usado apenas na stack de integração para que o telemetry_edge do tenant
sincronize uma credencial determinística sem subir o control_api completo.
"""

from __future__ import annotations

import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

APP_ID = os.environ.get("APP_ID", "3a4b5c6d-1e2f-4a5b-8c7d-9e0f1a2b3c4d")
TOKEN = os.environ.get("EXTERNAL_READ_TOKEN", "it-external-read-token")
CREDENTIAL_PATH = f"/internal/v1/applications/{APP_ID}/telemetry-read-credential"
PAYLOAD = json.dumps(
    {
        "enabled": True,
        "token_hash": hashlib.sha256(TOKEN.encode("utf-8")).hexdigest(),
        "token_prefix": "linx_brd",
    }
).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - API do http.server
        if self.path == "/healthz":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == CREDENTIAL_PATH:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
