"""Sample app: a page, a health check, and a deliberately slow endpoint."""
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VERSION = open("version.txt").read().strip()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/health":
            return self.reply("ok")
        if url.path == "/slow":
            time.sleep(min(float(parse_qs(url.query).get("s", ["3"])[0]), 25))
            return self.reply(f"slow response from version {VERSION}")
        greeting = os.environ.get("GREETING", "Hello from Slipway")
        self.reply(f"{greeting} - version {VERSION}")

    def reply(self, text, status=200):
        body = (text + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


# Python's default of 5 waiting connections overflows under load, and each overflow costs a client 1s.
ThreadingHTTPServer.request_queue_size = 128
server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler)
server.daemon_threads = False  # let in-flight requests finish after SIGTERM
signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
print(f"version {VERSION} listening on {server.server_port}")
server.serve_forever()
server.server_close()
