"""Tiny local web server inside the menu-bar app so the dashboard has a
stable address: http://localhost:4321 (bookmarkable). Serves the Notula
output folder on 127.0.0.1 only — meetings never leave the machine.

SimpleHTTPRequestHandler can't do byte ranges, which breaks audio seeking,
so GET grows a minimal Range implementation."""

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEFAULT_PORT = 4321


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass  # keep /tmp/notula.err clean

    def end_headers(self):
        # pages are regenerated after every meeting — don't let the browser cache
        if self.path.endswith((".html", ".json")) or self.path.endswith("/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_head(self):
        range_header = self.headers.get("Range")
        if not range_header or not range_header.startswith("bytes="):
            return super().send_head()

        path = self.translate_path(self.path)
        f = None
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None
        size = Path(path).stat().st_size
        spec = range_header.split("=", 1)[1].split(",")[0].strip()
        start_s, _, end_s = spec.partition("-")
        try:
            if start_s:
                start = int(start_s)
                end = int(end_s) if end_s else size - 1
            else:  # suffix range: bytes=-N
                start = max(0, size - int(end_s))
                end = size - 1
        except ValueError:
            f.close()
            self.send_error(400, "Bad range")
            return None
        if start >= size:
            f.close()
            self.send_error(416, "Range not satisfiable")
            return None
        end = min(end, size - 1)

        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        f.seek(start)
        # wrap so copyfile stops at the range end
        return _Slice(f, end - start + 1)


class _Slice:
    def __init__(self, f, remaining):
        self.f = f
        self.remaining = remaining

    def read(self, n=-1):
        if self.remaining <= 0:
            return b""
        n = self.remaining if n < 0 else min(n, self.remaining)
        data = self.f.read(n)
        self.remaining -= len(data)
        return data

    def close(self):
        self.f.close()


def start(directory: Path, port: int = DEFAULT_PORT):
    """Serve `directory` on 127.0.0.1:port in a daemon thread.
    Returns the server (or None if the port is taken by another instance)."""
    directory.mkdir(parents=True, exist_ok=True)
    handler = partial(_Handler, directory=str(directory))
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError:
        return None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
