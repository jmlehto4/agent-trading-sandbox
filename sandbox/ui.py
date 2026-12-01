"""Read-only web viewer for a run directory. It only reads events.jsonl, so it cannot change a run.

It is the operator's view: real prices, dates, every position and message. Agents must never get the link.
"""
import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CHUNK = 2 * 1024 * 1024  # far larger than any one log line
PAGE = Path(__file__).with_name("ui.html")


def read_lines(path, offset):
    """Complete lines starting at byte `offset`, and the offset that follows them."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            chunk = f.read(CHUNK)
    except FileNotFoundError:
        return [], offset
    end = chunk.rfind(b"\n") + 1  # a half-written line waits for the next request
    return chunk[:end].decode("utf-8", "replace").split("\n")[:-1], offset + end


def start(run_dir, port=0):
    """Serve the viewer from a background thread. The returned server has `.url`."""
    events = Path(run_dir) / "events.jsonl"
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            own = self.server.server_address[1]
            given = query.get("token", [""])[0]
            # The Host check stops another website from reaching this server through a renamed address.
            if (self.headers.get("Host") not in (f"127.0.0.1:{own}", f"localhost:{own}")
                    or not hmac.compare_digest(given.encode(), token.encode())):
                return self.reply(403, "text/plain", b"forbidden")
            if url.path == "/":
                nonce = secrets.token_urlsafe(16)
                page = PAGE.read_text(encoding="utf-8").replace("__NONCE__", nonce)
                return self.reply(200, "text/html; charset=utf-8", page.encode(),
                                  f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                                  "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                                  "frame-ancestors 'none'")
            if url.path == "/events":
                offset = query.get("offset", ["0"])[0]
                if not (offset.isascii() and offset.isdigit() and len(offset) < 16):
                    return self.reply(400, "text/plain", b"bad offset")
                lines, end = read_lines(events, int(offset))
                body = json.dumps({"lines": lines, "offset": end}).encode()
                return self.reply(200, "application/json", body)
            return self.reply(404, "text/plain", b"not found")

        def reply(self, status, kind, body, policy="default-src 'none'"):
            self.send_response(status)
            for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))),
                                ("Content-Security-Policy", policy), ("X-Content-Type-Options", "nosniff"),
                                ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass  # request lines contain the token

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
