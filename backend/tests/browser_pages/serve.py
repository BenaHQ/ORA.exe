"""Server delle pagine di prova del browser (fase 1). Solo 127.0.0.1, porta casuale o --port.

Avvio:  python serve.py [--port N]
Poi avvia Lumen con LUMEN_BROWSER_TEST_ORIGIN=http://127.0.0.1:N perché i due motori possano aprirle.
Percorsi speciali:
  /redirect?to=URL      302 verso URL (prove di isolamento)
  /set-cookie?name=&value=  imposta un cookie persistente (prova di passaggio di mano)
  /download?name=       scarica un file di prova
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import http.server
import socketserver
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

ROOT = Path(__file__).resolve().parent


CANARY_HITS: list[str] = []


CLICK_HITS: list[str] = []  # clic veri ricevuti dalle pagine di prova, da tutte le schede


class Handler(http.server.SimpleHTTPRequestHandler):
    canary = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):  # niente log delle richieste: le URL possono contenere query di prova
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.canary:
            CANARY_HITS.append(self.path)
            print(f"SENTINELLA RAGGIUNTA: {self.command} {self.path.split('?')[0]}", flush=True)
            if self.path.startswith("/ws") and self.headers.get("Upgrade", "").lower() == "websocket":
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()
                return
            body = b"sentinella"
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        parts = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", q.get("to", "/"))
            self.end_headers()
            return
        if parts.path == "/set-cookie":
            name = "".join(c for c in q.get("name", "lumen_test") if c.isalnum() or c == "_")[:40]
            value = quote(q.get("value", "ok"))[:80]
            body = f"cookie {name} impostato".encode()
            self.send_response(200)
            self.send_header("Set-Cookie", f"{name}={value}; Max-Age=2592000; Path=/; SameSite=Lax")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parts.path in ("/hit", "/hits"):
            if parts.path == "/hit":
                CLICK_HITS.append(q.get("what", "?")[:80])
            elif q.get("reset"):
                CLICK_HITS.clear()
            body = json.dumps({"hits": len(CLICK_HITS), "what": CLICK_HITS[-50:]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parts.path == "/slow":
            # risposta che arriva dopo N secondi (prova di esito incerto)
            import time as _t
            _t.sleep(min(float(q.get("s", "15")), 60))
            body = b"<!doctype html><title>Lenta</title><p>Risposta lenta arrivata."
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parts.path == "/download":
            name = "".join(c for c in q.get("name", "prova.txt") if c.isalnum() or c in "._-")[:60] or "prova.txt"
            body = b"file di prova del browser di Lumen\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--canary", action="store_true", help="server sentinella: registra ogni richiesta ricevuta")
    args = ap.parse_args()
    Handler.canary = args.canary
    with socketserver.ThreadingTCPServer(("127.0.0.1", args.port), Handler) as srv:
        srv.daemon_threads = True
        print(f"http://127.0.0.1:{srv.server_address[1]}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            sys.exit(0)


if __name__ == "__main__":
    main()
