from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import threading
from urllib.parse import unquote
import webbrowser

from PIL import Image, UnidentifiedImageError
from ocr import SheetReader

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 30 * 1024 * 1024
PORT = int(os.environ.get("EXTRATOR_PORT", "8767"))
BIND = os.environ.get("EXTRATOR_BIND", "127.0.0.1")
PUBLIC_ORIGIN = os.environ.get("EXTRATOR_PUBLIC_ORIGIN", "").rstrip("/")
APP_HEADER = "X-Extrator-Fichas"


class App(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(35)

    def send_content(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(APP_HEADER, "web")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_content(200, "application/json; charset=utf-8", b'{"status":"ok"}')
            return
        if self.path != "/":
            self.send_error(404)
            return
        self.send_content(200, "text/html; charset=utf-8", (ROOT / "index.html").read_bytes())

    def do_POST(self):
        if self.path not in ("/ocr", "/ocr?review=code"):
            self.send_error(404)
            return
        origin = PUBLIC_ORIGIN or f"http://127.0.0.1:{self.server.server_port}"
        if self.headers.get("Origin") != origin:
            self.send_error(403)
            return
        if self.headers.get("Content-Type") != "application/octet-stream":
            self.send_error(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        if not 0 < size <= MAX_BYTES:
            self.send_error(413)
            return
        if not self.server.ocr_slots.acquire(blocking=False):
            self.send_content(503, "application/json; charset=utf-8",
                              '{"code":"busy","error":"Extrator ocupado. Tente novamente em instantes."}'.encode())
            return
        try:
            self.read_image(size)
        finally:
            self.server.ocr_slots.release()

    def read_image(self, size):
        try:
            body = self.rfile.read(size)
            if len(body) != size:
                self.send_error(400)
                return
            filename = unquote(self.headers.get("X-Ficha-Name", ""))
            try:
                reader = self.server.get_reader()
            except Exception as error:
                print(f"OCR indisponível: {error}", flush=True)
                self.send_content(503, "application/json; charset=utf-8",
                                  '{"error":"O extrator de texto não iniciou."}'.encode())
                return
            data = reader.read(body, filename, review=self.path == "/ocr?review=code")
            status = 200
        except (UnidentifiedImageError, Image.DecompressionBombError, ValueError, OSError) as error:
            print(f"OCR: {error}", flush=True)
            data = {"error": "Imagem inválida ou ilegível."}
            status = 422
        self.send_content(status, "application/json; charset=utf-8", json.dumps(data).encode())


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, address, handler):
        self.reader = None
        self.reader_lock = threading.Lock()
        self.ocr_slots = threading.BoundedSemaphore(3)
        super().__init__(address, handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_reader(self):
        with self.reader_lock:
            if self.reader is None:
                self.reader = SheetReader()
            return self.reader


def already_running():
    connection = HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        return response.status == 200 and response.getheader(APP_HEADER) == "web"
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def main():
    url = (PUBLIC_ORIGIN or f"http://127.0.0.1:{PORT}") + "/"
    local_mode = BIND == "127.0.0.1" and not PUBLIC_ORIGIN
    try:
        server = LocalServer((BIND, PORT), App)
    except OSError:
        if not local_mode or not already_running():
            raise
        webbrowser.open(url)
        return
    with server:
        print(f"Extrator de fichas disponível em {url}", flush=True)
        if local_mode:
            print("Mantenha esta janela aberta enquanto usar o app.", flush=True)
            threading.Timer(0.5, webbrowser.open, args=(url,)).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
