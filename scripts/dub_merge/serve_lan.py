"""Servidor mínimo no PC: entrega os vídeos de D:\\Series para o Comet do A71 (rede local).

- Só GET/HEAD, só arquivos .mkv/.mp4 dentro de ROOT, com Range (HTTP 206) para avançar/voltar.
- Só aceita o IP do A71 (ALLOW). Qualquer outro recebe 403.

Uso: pythonw serve_lan.py   (porta 8790)
"""
from __future__ import annotations

import os
import re
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.realpath(r"D:\Series")
PORT = 8790
ALLOW = {"192.168.3.44", "127.0.0.1"}
CHUNK = 1 << 20
RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # silencioso
        pass

    def _path(self) -> str | None:
        rel = urllib.parse.unquote(urllib.parse.urlparse(self.path).path).lstrip("/")
        full = os.path.realpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT + os.sep) or not full.lower().endswith((".mkv", ".mp4")):
            return None
        return full if os.path.isfile(full) else None

    def _serve(self, body: bool) -> None:
        if self.client_address[0] not in ALLOW:
            self.send_error(403)
            return
        f = self._path()
        if not f:
            self.send_error(404)
            return
        size = os.path.getsize(f)
        start, end = 0, size - 1
        m = RANGE.match(self.headers.get("Range", "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(size - int(m.group(2)), 0)
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "video/x-matroska" if f.lower().endswith(".mkv") else "video/mp4")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if not body:
            return
        with open(f, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = fh.read(min(CHUNK, left))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def do_GET(self):
        self._serve(True)

    def do_HEAD(self):
        self._serve(False)


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    # No Windows, reuse_address deixa 2 servidores na mesma porta; aqui o 2º deve falhar.
    ThreadingHTTPServer.allow_reuse_address = False
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    print(f"servindo {ROOT} na porta {PORT}", file=sys.stderr)
    srv.serve_forever()
