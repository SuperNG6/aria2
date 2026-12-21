"""Private test service. No Internet access or published ports."""
import gzip
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sqlite3
import ssl

payload = b"aria2-static-ok"
Path("/tmp/check").write_bytes(payload)
with sqlite3.connect("/tmp/cookies.sqlite") as db:
    db.execute("CREATE TABLE moz_cookies(host, path, isSecure, expiry, name, value, lastAccessed)")
    db.execute("INSERT INTO moz_cookies VALUES ('fixture.test','/',1,2000000000,'test','ok',1)")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/gzip":
            if ("test=ok" not in self.headers.get("Cookie", "") or
                    "gzip" not in self.headers.get("Accept-Encoding", "")):
                self.send_error(403)
                return
            data = gzip.compress(payload)
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
        else:
            data = payload
            self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = HTTPServer(("", 8443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/tmp/fixture.crt", "/tmp/fixture.key")
server.socket = context.wrap_socket(server.socket, server_side=True)
Path("/tmp/ready").touch()
server.serve_forever()
