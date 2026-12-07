"""Now-playing overlay for Streamlabs / OBS: a tiny local web server (127.0.0.1 only).
Add a Browser Source with the URL http://localhost:8765/ - the page (SwapOuts/1_Now Playing Overlay.html, style it there;
it also works as a Local file Browser Source)
checks the song name twice a second and fades it in for 5 s whenever it changes.
/now serves SwapOuts/1_Current Song.txt (written by the UI when a different swap song starts)."""
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

PORT = 8765
PAGE = os.path.join("SwapOuts", "1_Now Playing Overlay.html")   # also usable as a local file
FONT_DIRS = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"),
             os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")]


def start(now_file, log=print, port=PORT):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = unquote(self.path.split("?")[0])
            if path.startswith("/font/"):
                # installed fonts (per-user installs aren't always visible to the browser by name)
                name = os.path.basename(path)
                for d in FONT_DIRS:
                    f = os.path.join(d, name)
                    if name.lower().endswith((".otf", ".ttf")) and os.path.isfile(f):
                        with open(f, "rb") as fh:
                            body = fh.read()
                        self.send_response(200)
                        self.send_header("Content-Type", "font/otf" if name.lower().endswith(".otf") else "font/ttf")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                self.send_error(404)
                return
            if path == "/now":
                try:
                    with open(now_file, encoding="utf-8") as f:
                        body, kind = f.read().encode("utf-8"), "text/plain; charset=utf-8"
                except OSError:
                    body, kind = b"", "text/plain; charset=utf-8"
            else:
                with open(PAGE, "rb") as f:
                    body, kind = f.read(), "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        log(f"now-playing overlay: couldn't use port {port}: {e}")
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"now-playing overlay: http://localhost:{port}/")
    return server
