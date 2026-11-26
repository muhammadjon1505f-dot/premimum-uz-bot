"""Premimumuzbot (BotCloner) — Render.com va 24/7 Hosting uchun Yengil HTTP Health-Check Serveri."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/health", "/healthz", "/ping"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            response = {
                "status": "online",
                "service": "Premimumuzbot (BotCloner)",
                "uptime": "24/7 active",
                "endpoints": {
                    "health": "/healthz",
                    "status": "/"
                }
            }
            self.wfile.write(json.dumps(response, ensure_ascii=False, indent=2).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        # Jim rejimda ishlash
        pass


def run_health_server(port: int = 10000):
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


def start_health_server_in_background(port: int = 10000):
    thread = threading.Thread(target=run_health_server, args=(port,), daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    p = int(os.environ.get("PORT", 10000))
    print(f"Starting Premimumuzbot Health Check Server on port {p}...")
    run_health_server(p)
